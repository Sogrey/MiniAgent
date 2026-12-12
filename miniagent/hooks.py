"""Hooks：在 Agent 生命周期关键点执行用户自定义命令。

这是"验证回路"从提示词约定变成机制的一步：在 PostToolUse 挂一条
`pytest -q <changed-file>`，模型改完文件就会被强制跑测试并看到失败信息。

配置（.mini-agent/settings.json，workspace 根）：

{
  "hooks": [
    {
      "event": "PostToolUse",        // PreToolUse | PostToolUse | Stop | UserPromptSubmit | SessionStart
      "matcher": "edit_file",        // 可选：工具名或 glob（* 全部），仅工具类事件有意义
      "command": "pytest -q {path}"  // 命令模板
    }
  ]
}

模板变量（命令里 {xxx} 会被替换，取不到的替换为空串）：
  {tool}     工具名
  {path}     工具操作的主路径（read/write/edit 的 path，shell 的第一个词）
  {command}  run_shell 的命令原文
  {session}  会话 ID
  {cwd}      工作区路径

退出码语义（对齐 Claude Code）：
  0   放行，stdout/stderr 只进 transcript 留痕
  1   放行，stderr 回灌给模型（提示类钩子：lint 警告、TODO 提醒）
  2   拦截（PreToolUse 时该调用不执行；Stop 时模型不能停，带着原因继续修；原因回灌）
  其他 等同 1，另外在终端黄字提示钩子异常，但不打断主循环

默认钩子（零配置验证回路，config.default_hooks 控制，默认 auto）：
  工作区有 tests/test_*.py 且未配置用户钩子时，自动注入 Stop 钩子
  在模型宣布完成前跑全量测试（pytest 可用则 pytest，否则 unittest），
  失败转 exit 2 拦截停止、回灌失败摘要迫使模型继续修；
  有 ruff 配置且可执行时，注入 PostToolUse 钩子在每次改写 .py 后即时 lint。
  auto = 用户配置了任何钩子就不注入；on = 强制追加；off = 关闭。

安全边界：钩子超时 30s；崩溃按 1 处理；off 或无特征时零开销。
"""
from __future__ import annotations

import fnmatch
import importlib.util
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

EVENTS = ("PreToolUse", "PostToolUse", "Stop", "UserPromptSubmit", "SessionStart")
HOOK_TIMEOUT = 30  # 秒
TOOL_EVENTS = ("PreToolUse", "PostToolUse")

SETTINGS_FILE = ".mini-agent/settings.json"


@dataclass(frozen=True)
class Hook:
    event: str
    command: str
    matcher: str = "*"
    source: str = "user"  # user = settings.json；default = 自动注入


@dataclass
class HookOutcome:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False
    crashed: bool = False

    @property
    def block(self) -> bool:
        """退出码 2 = 拦截。"""
        return self.exit_code == 2

    @property
    def feedback(self) -> str:
        """回灌给模型的文本（退出码 1/2 时 stderr，崩溃/超时时提示语）。"""
        if self.crashed:
            return f"[hook] 钩子执行失败（已忽略）: {self.stderr.strip()[:300]}"
        if self.timed_out:
            return f"[hook] 钩子超时（{HOOK_TIMEOUT}s，已按放行处理）"
        return self.stderr.strip()[:2_000]

    @property
    def emit_feedback(self) -> bool:
        return self.exit_code in (1, 2) or self.crashed or self.timed_out


def load_hooks(workspace: Path, plugin_hooks: "list[Hook] | None" = None) -> list[Hook]:
    """读 .mini-agent/settings.json 的 hooks 字段；plugin_hooks（插件注入）追加在后。"""
    hooks = _load_hooks_file(workspace) + list(plugin_hooks or [])
    return hooks


def _load_hooks_file(workspace: Path) -> list[Hook]:
    path = workspace / SETTINGS_FILE
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []
    hooks: list[Hook] = []
    for item in data.get("hooks", []) if isinstance(data, dict) else []:
        if not isinstance(item, dict):
            continue
        event = str(item.get("event", "")).strip()
        command = str(item.get("command", "")).strip()
        if event not in EVENTS or not command:
            continue
        hooks.append(Hook(event=event, command=command, matcher=str(item.get("matcher", "*"))))
    return hooks


def matches(hook: Hook, event: str, tool: str | None = None) -> bool:
    if hook.event != event:
        return False
    if event not in TOOL_EVENTS or tool is None:
        return True
    return fnmatch.fnmatch(tool, hook.matcher)


def detect_type_check_hooks(workspace: Path) -> list[Hook]:
    """类型检查默认钩子（v0.6.0，沿 ruff 先例的特征探测）。

    探测顺序：mypy（配置文件 + 可用）→ pyright（pyrightconfig.json + 命令）。
    都不满足返回空列表，零开销。

    - mypy 配置识别：mypy.ini / .mypy.ini / setup.cfg 含 [mypy] 段 /
      pyproject.toml 含 [tool.mypy]
    - 挂载点双份：PostToolUse 改 .py 后即时查被改文件（提示级，exit 1 回灌，
      与 ruff 同待遇）；Stop 全量门禁（类型错误必须修才能停，|| exit 2）
    - 30s 钩子超时按提示放行（exit 1），不会误拦大项目——既有兜底语义
    """
    hooks: list[Hook] = []

    def _mypy_cmd() -> str:
        # -m 优先（与测试钩子同一解释器）；老环境 PATH 上裸 mypy 也接受
        if importlib.util.find_spec("mypy") is not None:
            import sys

            return f'"{sys.executable}" -m mypy'
        bin_path = shutil.which("mypy")
        return f'"{bin_path}"' if bin_path else ""

    has_mypy_cfg = any((workspace / name).is_file() for name in ("mypy.ini", ".mypy.ini"))
    if not has_mypy_cfg:
        setup_cfg = workspace / "setup.cfg"
        if setup_cfg.is_file():
            has_mypy_cfg = "[mypy]" in setup_cfg.read_text(encoding="utf-8", errors="replace")
    if not has_mypy_cfg:
        pyproject = workspace / "pyproject.toml"
        if pyproject.is_file():
            has_mypy_cfg = "[tool.mypy]" in pyproject.read_text(encoding="utf-8", errors="replace")

    if has_mypy_cfg:
        cmd = _mypy_cmd()
        if cmd:
            for tool_name in ("edit_file", "write_file"):
                hooks.append(Hook(
                    event="PostToolUse", matcher=tool_name,
                    # 1>&2：mypy 诊断走 stdout，而回灌只取 stderr，不重定向拦了也不报
                    command=f'{cmd} --follow-imports=silent --no-error-summary --hide-error-context "{{path}}" 1>&2',
                    source="default",
                ))
            hooks.append(Hook(
                event="Stop",
                command=f"{cmd} . 1>&2 || exit 2",
                source="default",
            ))

    if not hooks and (workspace / "pyrightconfig.json").is_file():
        pyright_bin = shutil.which("pyright")
        if pyright_bin:
            for tool_name in ("edit_file", "write_file"):
                hooks.append(Hook(
                    event="PostToolUse", matcher=tool_name,
                    command=f'"{pyright_bin}" "{{path}}" 1>&2',
                    source="default",
                ))
            hooks.append(Hook(
                event="Stop",
                command=f'"{pyright_bin}" 1>&2 || exit 2',
                source="default",
            ))
    return hooks


def detect_default_hooks(workspace: Path) -> list[Hook]:
    """按项目特征拼默认钩子（零配置验证回路）。无特征返回空列表。

    - tests/ 下有 test_*.py：Stop 跑全量测试，失败转拦截（模型修完才允许停）
      pytest 可导入走 pytest，否则标准库 unittest（零依赖保底）
    - ruff 配置存在且命令可用：PostToolUse 在改写 .py 后即时 lint（exit 1 回灌）
    - 类型检查（v0.6.0）：mypy/pyright，PostToolUse 即时查 + Stop 门禁
      （见 detect_type_check_hooks）
    """
    import sys

    hooks: list[Hook] = []
    py = f'"{sys.executable}" -m'  # 子进程用当前解释器：避免 PATH 上的 python 与本进程环境不一致
    tests_dir = workspace / "tests"
    if tests_dir.is_dir() and any(tests_dir.glob("test_*.py")):
        if importlib.util.find_spec("pytest") is not None:
            runner = "pytest -q"
        else:
            runner = "unittest discover -s tests -q"
        # 测试失败（非零退出）时转 exit 2：Stop 拦截 + 回灌失败摘要，模型被迫继续修
        hooks.append(Hook(event="Stop", command=f"{py} {runner} || exit 2", source="default"))

    has_ruff_cfg = (workspace / "ruff.toml").is_file() or (workspace / ".ruff.toml").is_file()
    if not has_ruff_cfg:
        pyproject = workspace / "pyproject.toml"
        if pyproject.is_file():
            has_ruff_cfg = "[tool.ruff" in pyproject.read_text(encoding="utf-8", errors="replace")
    ruff_bin = shutil.which("ruff") if has_ruff_cfg else None
    if ruff_bin:
        for tool_name in ("edit_file", "write_file"):
            hooks.append(Hook(
                event="PostToolUse", matcher=tool_name,
                command=f'"{ruff_bin}" check --quiet "{{path}}"', source="default",
            ))
    return hooks + detect_type_check_hooks(workspace)


def build_command(template: str, tool: str = "", args: dict | None = None,
                  session_id: str = "", cwd: str = "") -> str:
    """把命令模板里的 {xxx} 替换为上下文值；未知占位符清空。"""
    args = args or {}
    path = str(args.get("path") or "")
    shell_cmd = str(args.get("command") or "")
    first_word = shell_cmd.split()[0] if shell_cmd else ""
    values = {
        "tool": tool,
        "path": path or first_word,
        "command": shell_cmd,
        "session": session_id,
        "cwd": cwd,
    }
    out = template
    for key, value in values.items():
        out = out.replace("{" + key + "}", value)
    # 未识别的 {xxx} 清空，避免把花括号漏进命令行
    return re.sub(r"\{[a-zA-Z_]+\}", "", out)


def run_hook(hook: Hook, cwd: Path, tool: str = "", args: dict | None = None,
             session_id: str = "") -> HookOutcome:
    """执行一条钩子命令。崩溃/超时都不抛异常——钩子永远不能打断主循环。"""
    command = build_command(hook.command, tool, args, session_id, str(cwd))
    # 输出按 UTF-8 解码，同时让子进程也用 UTF-8 写管道
    # （Windows 下 Python 子进程默认随 ANSI 代码页写 cp936，中文会解成乱码）
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    try:
        proc = subprocess.run(
            command,
            shell=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=HOOK_TIMEOUT,
            cwd=str(cwd),
            env=env,
        )
        return HookOutcome(
            exit_code=proc.returncode,
            stdout=(proc.stdout or "")[:4_000],
            stderr=(proc.stderr or "")[:4_000],
        )
    except subprocess.TimeoutExpired:
        return HookOutcome(1, "", f"钩子超时 {HOOK_TIMEOUT}s", timed_out=True)
    except Exception as exc:  # noqa: BLE001 - 钩子崩溃必须被吞掉
        return HookOutcome(1, "", f"{type(exc).__name__}: {exc}", crashed=True)


class HookRunner:
    """按事件聚合钩子，给 loop 一个统一入口。无配置且无特征时零开销（不读文件）。

    default_hooks：auto = 用户配置任何钩子则不注入默认；on = 强制追加；off = 关闭。
    """

    def __init__(self, workspace: Path, default_hooks: str = "auto",
                 plugin_hooks: "list[Hook] | None" = None) -> None:
        self.workspace = workspace.resolve()
        # 用户钩子（settings.json）+ 插件钩子，右侧优先；默认钩子只在「用户与插件都没配」时注入
        self.hooks: list[Hook] = load_hooks(workspace, plugin_hooks)
        mode = str(default_hooks or "auto").lower()
        if mode in ("auto", "on"):
            if mode == "on" or not self.hooks:
                self.hooks = detect_default_hooks(workspace) + self.hooks

    @property
    def enabled(self) -> bool:
        return bool(self.hooks)

    def fire(self, event: str, tool: str = "", args: dict | None = None,
             session_id: str = "") -> list[tuple[Hook, HookOutcome]]:
        """执行所有匹配该事件的钩子，返回 (hook, outcome) 列表。"""
        args = {k: str(v) for k, v in (args or {}).items()}
        results = []
        for hook in self.hooks:
            if not matches(hook, event, tool):
                continue
            outcome = run_hook(hook, self.workspace, tool=tool, args=args,
                               session_id=session_id)
            results.append((hook, outcome))
        return results

    def summary(self) -> str:
        parts = [f"{h.event}{'(' + h.matcher + ')' if h.event in TOOL_EVENTS else ''}: {h.command}"
                 + (" （默认）" if h.source == "default" else "") for h in self.hooks]
        return ", ".join(parts)
