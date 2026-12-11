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
  2   拦截（PreToolUse 时该调用不执行；原因回灌给模型）
  其他 等同 1，另外在终端黄字提示钩子异常，但不打断主循环

安全边界：钩子超时 30s；崩溃按 1 处理；无 hooks 配置时零开销。
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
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


def load_hooks(workspace: Path) -> list[Hook]:
    """读 .mini-agent/settings.json 的 hooks 字段。没有配置返回空列表。"""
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
    """按事件聚合钩子，给 loop 一个统一入口。无配置时零开销（不读文件）。"""

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace.resolve()
        self.hooks: list[Hook] = load_hooks(workspace)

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
        return ", ".join(f"{h.event}{'(' + h.matcher + ')' if h.event in TOOL_EVENTS else ''}: {h.command}" for h in self.hooks)
