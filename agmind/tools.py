"""工具层：Agent 与本地环境之间的唯一接口（ACI）。

设计要点（与 Anthropic 的工具提示工程建议一致）：
- 路径统一用绝对路径或相对工作区路径，避免模型在 cd 之后迷失；
- 每个工具只做一件事，错误信息要能指导下一步动作；
- 输出必须可截断：长文件、长日志都要有分页/上限；
- 写操作前先做快照，保证可回滚。
"""
from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

MAX_READ_LINES = 600
MAX_LINE_CHARS = 2_000
SKIP_DIRS = {".git", "node_modules", ".agent", "__pycache__", ".venv", "dist", "build", ".next", ".agmind"}
# 展示用 diff 的行数上限：超限保头截断并标注总行数（write_file 覆盖大文件时够看清改动主题）
DIFF_MAX_LINES = 40
# 覆盖前读旧内容算 diff 的大小护栏：超过就不算（大文件整读没意义，检查点备份不受影响）
DIFF_READ_CAP_BYTES = 512 * 1024


def _unified_diff(before: str, after: str, path: str, max_lines: int = DIFF_MAX_LINES) -> str:
    """统一 diff 文本（仅展示用，进 meta 不进工具正文——进模型上下文的 content 不变）。

    new 文件（before 为空）自然产出全 + 行；超限保头截断，标注总行数。
    """
    lines = list(difflib.unified_diff(
        before.splitlines(), after.splitlines(),
        fromfile=f"a/{path}", tofile=f"b/{path}", lineterm="",
    ))
    if len(lines) > max_lines:
        lines = lines[:max_lines] + [f"…（diff 共 {len(lines)} 行，已截断）"]
    return "\n".join(lines)


@dataclass
class ToolResult:
    ok: bool
    content: str
    meta: dict = field(default_factory=dict)


@dataclass
class ToolContext:
    workspace: Path
    session: Any  # Session，避免循环导入
    config: Any
    # 由 AgentLoop 注入：派子代理探索，返回 ToolResult。未注入时 task 工具不可用
    spawn_subagent: Any | None = None
    # 由 AgentLoop 注入：已加载的技能列表（渐进披露，skill_read 用）
    skills: Any | None = None
    # 由 AgentLoop 注入：worktree 合并/丢弃（可写子代理配套，未注入时工具不可用）
    merge_worktree_fn: Any | None = None
    # 由 AgentLoop 注入：MCP 管理器（mcp__<server>__<tool> 动态分发）
    mcp: Any | None = None
    # 抓取去重备忘（子代理注入）：url -> (ok, note)；整页抓取（无 offset/条件头）才记
    webfetch_memo: dict | None = None


class ToolError(Exception):
    pass


# --------------------------------------------------------------------------
# 文件读写
# --------------------------------------------------------------------------


def _numbered(text: str, start: int) -> str:
    lines = text.splitlines()
    width = len(str(start + len(lines)))
    return "\n".join(f"{str(start + i).rjust(width)}| {ln[:MAX_LINE_CHARS]}" for i, ln in enumerate(lines))


def read_file(ctx: ToolContext, path: str, start_line: int = 1, end_line: int | None = None) -> ToolResult:
    target = ctx.session.policy.resolve(path)
    if not target.is_file():
        raise ToolError(f"文件不存在: {target}")
    if target.stat().st_size > 5 * 1024 * 1024:
        raise ToolError(f"文件过大（>{5}MB），请用 grep 定位后分段读取: {target}")
    try:
        raw = target.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ToolError(f"非 UTF-8 文本，拒绝按文本读取: {target}") from exc

    all_lines = raw.splitlines()
    total = len(all_lines)
    start = max(1, int(start_line))
    end = min(total, int(end_line)) if end_line else total
    if start > total:
        raise ToolError(f"start_line={start} 超过文件总行数 {total}")
    if end - start + 1 > MAX_READ_LINES:
        end = start + MAX_READ_LINES - 1
        suffix = f"\n…（已截断到 {MAX_READ_LINES} 行，继续读取请传 start_line={end + 1}）"
    else:
        suffix = ""

    ctx.session.mark_read(target)
    body = _numbered("\n".join(all_lines[start - 1 : end]), start)
    header = f"# {target}  共 {total} 行，显示 {start}-{end}"
    return ToolResult(True, f"{header}\n{body}{suffix}", {"path": str(target), "total_lines": total})


def _verify_text_file(target: Path) -> str:
    """写后快检：py 文件用内置 compile 做语法检查。空串 = 通过。

    零子进程零开销，能在写文件瞬间抓住语法错误（不用等到下一条 REPL 启动/测试）。失败
    文本以 [verify] 开头，拼进工具结果让模型立刻看到并修复。
    """
    if target.suffix == ".py":
        try:
            compile(target.read_text(encoding="utf-8"), str(target), "exec")
        except SyntaxError as exc:
            return f"[verify] 语法检查失败: {exc.msg}（第 {exc.lineno} 行），请立即修复"
        except (OSError, UnicodeDecodeError) as exc:
            return f"[verify] 无法完成语法检查: {exc}"
        return ""

    if target.suffix == ".json":
        try:
            json.loads(target.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            return f"[verify] JSON 解析失败: {exc}，请立即修复"
        return ""

    if target.suffix == ".toml":
        # 标准库 tomllib（3.11+）：解析失败即配置语法错误
        try:
            import tomllib
            with target.open("rb") as fh:
                tomllib.load(fh)
        except ImportError:
            return ""  # 3.10 无 tomllib，跳过（不误报）
        except Exception as exc:
            return f"[verify] TOML 解析失败: {exc}，请立即修复"
        return ""

    return ""


def write_file(ctx: ToolContext, path: str, content: str) -> ToolResult:
    target = ctx.session.policy.resolve(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    existed = target.exists()
    # 展示用 diff：覆盖且有旧内容时算差异（大文件有护栏）；新建文件全 + 行
    previous = ""
    if existed and target.stat().st_size <= DIFF_READ_CAP_BYTES:
        try:
            previous = target.read_text(encoding="utf-8", errors="replace")
        except OSError:
            previous = ""
    # 覆盖与新建都记检查点：新建记 existed=False（无备份），/undo 与 /rewind code 可据此删除文件
    ctx.session.checkpoint(target)
    target.write_text(content, encoding="utf-8", newline="\n")
    ctx.session.mark_read(target)
    action = "覆盖" if existed else "新建"
    body = f"已{action} {target}（{len(content.splitlines())} 行，{len(content)} 字符）"
    verify = _verify_text_file(target)
    if verify:
        body += "\n" + verify
    return ToolResult(
        True,
        body,
        {"path": str(target), "created": not existed, "verify_ok": not verify,
         "diff": _unified_diff(previous, content, path)},
    )


def edit_file(
    ctx: ToolContext,
    path: str,
    old_string: str,
    new_string: str,
    replace_all: bool = False,
) -> ToolResult:
    target = ctx.session.policy.resolve(path)
    if not target.is_file():
        raise ToolError(f"文件不存在: {target}")
    if not ctx.session.was_read(target):
        raise ToolError("编辑前必须先读取该文件（read_file），以避免基于过时内容修改")
    if old_string == new_string:
        raise ToolError("old_string 与 new_string 相同，无需修改")

    original = target.read_text(encoding="utf-8")
    count = original.count(old_string)
    if count == 0:
        raise ToolError("未找到 old_string。请先 read_file 核对原文（注意缩进与换行必须完全一致）")
    if count > 1 and not replace_all:
        raise ToolError(
            f"old_string 出现 {count} 次，不唯一。请提供更长的上下文片段，或设置 replace_all=true"
        )

    ctx.session.checkpoint(target)
    updated = original.replace(old_string, new_string) if replace_all else original.replace(old_string, new_string, 1)
    target.write_text(updated, encoding="utf-8", newline="\n")
    verify = _verify_text_file(target)

    old_lines = old_string.count("\n") + 1
    new_lines = new_string.count("\n") + 1
    body = (
        f"已修改 {target}：替换 {count if replace_all else 1} 处，"
        f"行数 {old_lines} → {new_lines}"
    )
    if verify:
        body += "\n" + verify
    return ToolResult(
        True,
        body,
        {"path": str(target), "replacements": count if replace_all else 1, "verify_ok": not verify,
         "diff": _unified_diff(original, updated, path)},
    )


def list_files(ctx: ToolContext, pattern: str = "**/*", path: str = ".", limit: int = 200) -> ToolResult:
    base = ctx.session.policy.resolve(path)
    if not base.is_dir():
        raise ToolError(f"目录不存在: {base}")
    limit = max(1, min(int(limit), 500))
    results: list[tuple[float, Path]] = []
    for item in base.glob(pattern):
        if any(part in SKIP_DIRS for part in item.parts):
            continue
        if item.is_file():
            try:
                results.append((item.stat().st_mtime, item))
            except OSError:
                continue
    results.sort(key=lambda x: x[0], reverse=True)
    shown = results[:limit]
    lines = []
    for _, item in shown:
        rel = item.relative_to(ctx.workspace).as_posix() if item.is_relative_to(ctx.workspace) else item.as_posix()
        lines.append(f"{rel}  ({item.stat().st_size} B)")
    head = f"# 匹配 {len(results)} 个文件，显示 {len(shown)} 个（按修改时间倒序）"
    return ToolResult(True, head + "\n" + "\n".join(lines), {"count": len(results)})


def grep(
    ctx: ToolContext,
    pattern: str,
    path: str = ".",
    glob: str | None = None,
    max_results: int = 80,
) -> ToolResult:
    base = ctx.session.policy.resolve(path)
    max_results = max(1, min(int(max_results), 300))
    rg = shutil.which("rg")
    if rg:
        cmd = [rg, "--line-number", "--no-heading", "--color", "never", "--smart-case", pattern, str(base)]
        if glob:
            cmd[1:1] = ["--glob", glob]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if proc.returncode == 2:
            raise ToolError(f"正则无效: {(proc.stderr or '').strip()[:400]}")
        lines = [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]
        truncated = len(lines) > max_results
        lines = lines[:max_results]
        head = f"# grep {pattern!r} 命中 {len(lines)}{'+' if truncated else ''} 条"
        return ToolResult(True, head + "\n" + "\n".join(lines), {"truncated": truncated})

    # 无 ripgrep 时的降级实现
    try:
        rx = re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        raise ToolError(f"正则无效: {exc}") from exc
    hits: list[str] = []
    for item in base.rglob(glob or "*"):
        if not item.is_file() or any(part in SKIP_DIRS for part in item.parts):
            continue
        if item.stat().st_size > 1_000_000:
            continue
        try:
            for no, line in enumerate(item.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                if rx.search(line):
                    hits.append(f"{item}:{no}:{line.strip()[:300]}")
                    if len(hits) >= max_results:
                        break
        except OSError:
            continue
        if len(hits) >= max_results:
            break
    return ToolResult(True, f"# grep {pattern!r} 命中 {len(hits)} 条\n" + "\n".join(hits))


# --------------------------------------------------------------------------
# Shell
# --------------------------------------------------------------------------


def _decode(data: bytes) -> str:
    for enc in ("utf-8", "gb18030"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            capture_output=True,
            check=False,
        )
    else:
        try:
            import signal

            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:  # noqa: BLE001
            proc.kill()


def run_shell(ctx: ToolContext, command: str, timeout: int = 120) -> ToolResult:
    timeout = max(5, min(int(timeout), 900))
    shell = ctx.config.effective_shell
    if shell == "powershell":
        argv = [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; " + command,
        ]
    else:
        argv = ["/bin/bash", "-lc", command]

    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")

    started = time.time()
    proc = subprocess.Popen(
        argv,
        cwd=str(ctx.workspace),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        **({"start_new_session": True} if os.name != "nt" else {"creationflags": 0x00000200}),
    )
    try:
        out, err = proc.communicate(timeout=timeout)
        timed_out = False
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        out, err = proc.communicate()
        timed_out = True

    stdout = _decode(out or b"")
    stderr = _decode(err or b"")
    duration = time.time() - started
    combined = stdout
    if stderr.strip():
        combined += ("\n" if combined else "") + "[stderr]\n" + stderr
    if timed_out:
        combined += f"\n[timeout] 命令超过 {timeout}s，已终止"

    if len(combined) > 30_000:
        combined = combined[:18_000] + "\n…\n[output truncated]\n…\n" + combined[-6_000:]

    return ToolResult(
        ok=(proc.returncode == 0 and not timed_out),
        content=f"$ {command}\nexit={proc.returncode}  {duration:.1f}s\n{combined}",
        meta={"exit_code": proc.returncode, "duration": round(duration, 2), "timeout": timed_out},
    )


# --------------------------------------------------------------------------
# 任务清单（把计划外化成文件，避免长上下文里忘记目标）
# --------------------------------------------------------------------------


def todo_write(ctx: ToolContext, items: list[dict]) -> ToolResult:
    valid = {"pending", "in_progress", "completed"}
    normalized = []
    for item in items:
        status = str(item.get("status", "pending"))
        if status not in valid:
            raise ToolError(f"非法状态 {status}，只允许 {sorted(valid)}")
        normalized.append({"content": str(item.get("content", "")).strip(), "status": status})
    if not normalized:
        raise ToolError("items 不能为空")

    path = ctx.session.dir / "todo.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(normalized, ensure_ascii=False, indent=2), encoding="utf-8")

    marks = {"pending": "[ ]", "in_progress": "[~]", "completed": "[x]"}
    rendered = "\n".join(f"{marks[i['status']]} {i['content']}" for i in normalized)
    done = sum(1 for i in normalized if i["status"] == "completed")
    return ToolResult(True, f"任务清单已更新（{done}/{len(normalized)} 完成）\n{rendered}")


def todo_read(ctx: ToolContext) -> ToolResult:
    path = ctx.session.dir / "todo.json"
    if not path.is_file():
        return ToolResult(True, "（暂无任务清单）")
    items = json.loads(path.read_text(encoding="utf-8"))
    marks = {"pending": "[ ]", "in_progress": "[~]", "completed": "[x]"}
    return ToolResult(True, "\n".join(f"{marks[i['status']]} {i['content']}" for i in items))


# --------------------------------------------------------------------------
# 注册表：JSON Schema 直接作为工具定义发给模型
# --------------------------------------------------------------------------

_REGISTRY: dict[str, dict] = {}


def tool(name: str, description: str, parameters: dict, gated: bool = False) -> Callable:
    """gated=True 的工具依赖配置开关：config 关掉则不下发 schema（模型视角未注册）。"""

    def decorator(fn: Callable) -> Callable:
        _REGISTRY[name] = {
            "name": name, "description": description, "parameters": parameters,
            "fn": fn, "gated": gated,
        }
        return fn

    return decorator


tool(
    "read_file",
    "读取工作区内的文本文件，返回带行号的内容。分页读取用 start_line/end_line；"
    "编辑文件前必须先调用本工具。不要用 shell 的 cat/type 代替。",
    {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "文件路径，建议用相对工作区的路径，如 src/main.ts"},
            "start_line": {"type": "integer", "description": "起始行，默认 1"},
            "end_line": {"type": "integer", "description": "结束行（含），默认到文件末尾"},
        },
        "required": ["path"],
    },
)(read_file)

tool(
    "write_file",
    "创建或整体覆盖一个文本文件。已有文件会被覆盖（自动做快照，可用 /undo 恢复）。"
    "局部修改请优先用 edit_file。",
    {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "文件路径"},
            "content": {"type": "string", "description": "完整文件内容，不要包含行号"},
        },
        "required": ["path", "content"],
    },
)(write_file)

tool(
    "edit_file",
    "精确字符串替换：把文件中的 old_string 替换为 new_string。"
    "old_string 必须在文件中唯一出现（或用更长的上下文片段定位），且编辑前必须先 read_file。",
    {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "文件路径"},
            "old_string": {"type": "string", "description": "被替换的原文，必须与文件内容逐字符一致"},
            "new_string": {"type": "string", "description": "替换后的内容"},
            "replace_all": {"type": "boolean", "description": "是否替换全部匹配，默认 false"},
        },
        "required": ["path", "old_string", "new_string"],
    },
)(edit_file)

tool(
    "list_files",
    "按 glob 模式列出文件（按修改时间倒序），用于了解目录结构。会自动跳过 .git/node_modules 等目录。",
    {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "glob 模式，如 **/*.ts 或 src/**/*.vue，默认 **/*"},
            "path": {"type": "string", "description": "起始目录，默认工作区根目录"},
            "limit": {"type": "integer", "description": "最多返回条数，默认 200"},
        },
        "required": [],
    },
)(list_files)

tool(
    "grep",
    "在文件内容中按正则搜索（优先使用 ripgrep），返回 路径:行号:内容。用于定位符号、报错、配置。",
    {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "正则表达式，如 class\\s+UserService"},
            "path": {"type": "string", "description": "搜索目录，默认工作区根目录"},
            "glob": {"type": "string", "description": "限定文件类型，如 *.ts"},
            "max_results": {"type": "integer", "description": "最多返回条数，默认 80"},
        },
        "required": ["pattern"],
    },
)(grep)

tool(
    "run_shell",
    "在工作区执行一条终端命令并返回输出与退出码。适合跑测试、类型检查、lint、git 查看。"
    "命令应短小、可重复执行；长时间服务请用短超时并后台启动。",
    {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "要执行的命令，如 pnpm tsc --noEmit"},
            "timeout": {"type": "integer", "description": "超时秒数，默认 120，最大 900"},
        },
        "required": ["command"],
    },
)(run_shell)

tool(
    "todo_write",
    "创建或更新当前任务清单。多步骤任务的第一件事应该是用它列出计划，每完成一步就更新状态。",
    {
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "description": "任务列表，按执行顺序",
                "items": {
                    "type": "object",
                    "properties": {
                        "content": {"type": "string"},
                        "status": {
                            "type": "string",
                            "enum": ["pending", "in_progress", "completed"],
                        },
                    },
                    "required": ["content", "status"],
                },
            }
        },
        "required": ["items"],
    },
)(todo_write)

tool("todo_read", "读取当前任务清单。", {"type": "object", "properties": {}, "required": []})(todo_read)


# --------------------------------------------------------------------------
# 跨对话记忆（.agmind/memory/，见 memory.py 的三级记忆说明）
# --------------------------------------------------------------------------


def memory_append(ctx: ToolContext, text: str) -> ToolResult:
    from . import memory

    return ToolResult(True, memory.append_to_memory(ctx.workspace, text))


def memory_read(ctx: ToolContext) -> ToolResult:
    from . import memory

    return ToolResult(True, memory.read_memory(ctx.workspace))


tool(
    "memory_append",
    "向长期记忆追加一条要点（跨对话可见，下次新对话自动加载）。"
    "适合记录：项目关键决策、踩过的坑、用户的编码偏好、重要文件位置。"
    "以下内容不要记：临时状态（TODO、刚读的文件）、闲聊寒暄、"
    "从代码里一眼能看出的事实、敏感信息（密钥/密码/内网地址）。"
    "只追加不覆盖；一条只写一件事，带日期会自动补。",
    {
        "type": "object",
        "properties": {
            "text": {"type": "string", "description": "要记住的要点，一到两句话，例如：构建必须用 pnpm，npm 会缺依赖"},
        },
        "required": ["text"],
    },
)(memory_append)

tool(
    "memory_read",
    "读取长期记忆（.agmind/memory/MEMORY.md 全文）。想不起之前约定时先查这里。",
    {"type": "object", "properties": {}, "required": []},
)(memory_read)


# --------------------------------------------------------------------------
# WebFetch：读一个 URL 的文本（urllib，零依赖）
# --------------------------------------------------------------------------

_WEBFETCH_TIMEOUT = 30
_WEBFETCH_MAX_BYTES = 400_000  # 约 400KB 原文上限，渲染后再按字符截断

_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1", "0.0.0.0", "169.254.169.254")


def _make_safe_opener():
    """重定向（换源）时二次校验目标主机：公开站点 302 到本地地址一律拒绝。

    urllib 默认跟随重定向、不校验新目标——SSRF 防护必须闭环。
    用工厂函数返回 opener，避免模块级 import urllib（保持导入轻量）。
    """
    import urllib.error
    import urllib.request
    from urllib.parse import urlparse

    class SafeRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            host = urlparse(newurl).hostname or ""
            if host in _LOCAL_HOSTS or host.startswith("169.254."):
                raise urllib.error.HTTPError(
                    newurl, code, f"重定向到本地/链路本地地址被拒绝（{host}）", headers, fp
                )
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    return urllib.request.build_opener(SafeRedirect)


def _is_cloudflare_challenge(exc) -> bool:
    """HTTPError 是否为 Cloudflare 人机挑战：cf-mitigated 头或挑战页 body 特征。"""
    headers = getattr(exc, "headers", None)
    if headers is not None and str(headers.get("cf-mitigated", "")).lower() == "challenge":
        return True
    try:
        snippet = exc.read(4096).decode("utf-8", errors="replace")
    except Exception:  # noqa: BLE001 - 诊断路径，读不到 body 就放弃特征判断
        return False
    lowered = snippet.lower()
    return "cf-challenge" in lowered or "just a moment" in lowered or "attention required" in lowered


def web_fetch(ctx: ToolContext, url: str, offset: int = 0, if_modified_since: str = "") -> ToolResult:
    """GET 一个 http(s) URL，返回文本。HTML 只做最小剥壳（标签→空格），

    不做完整 HTML→Markdown（那是二期 Skills 的事）；目标是"能读文档与 API 响应"。
    本地地址（127.0.0.1/localhost）与 https/http 之外协议直接拒绝。
    offset>0 用 Range 续传大文件；if_modified_since 走条件请求拿 304 复用。
    """
    import urllib.error
    import urllib.request
    from urllib.parse import urlparse

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ToolError(f"只支持 http/https，收到 {parsed.scheme!r}")
    host = parsed.hostname or ""
    if host in _LOCAL_HOSTS:
        raise ToolError("拒绝访问本地/链路本地地址")
    if offset < 0:
        raise ToolError(f"offset 不能为负：{offset}")

    # 子代理抓取去重（真机 2026-12-15：404 死磕 + 同 URL 反复抓，烧轮数又烧 token）。
    # 只管整页抓取：offset 续传与条件请求是不同语义，不拦截。
    memo = getattr(ctx, "webfetch_memo", None)
    full_fetch = not offset and not if_modified_since
    if memo is not None and full_fetch and url in memo:
        prev_ok, note = memo[url]
        if not prev_ok:
            raise ToolError(
                f"该 URL 本会话已抓取且失败（{note}）。别再抓同一个地址——"
                "换搜索结果里的其他链接、换关键词，或改用官方文档的站内搜索。"
            )
        return ToolResult(
            True,
            f"# {url}\n# 本会话已抓取过该 URL（此前成功），完整内容见上文对应的工具结果。"
            "\n# 避免重复抓取浪费轮数；确需刷新内容可传 if_modified_since。",
        )

    headers = {"User-Agent": "agmind/0.3", "Accept": "text/*,application/json,*/*"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    if if_modified_since:
        headers["If-Modified-Since"] = if_modified_since
    req = urllib.request.Request(url, headers=headers)

    opener = _make_safe_opener()
    try:
        with opener.open(req, timeout=_WEBFETCH_TIMEOUT) as resp:
            content_type = resp.headers.get("Content-Type", "")
            last_modified = resp.headers.get("Last-Modified", "")
            etag = resp.headers.get("ETag", "")
            content_range = resp.headers.get("Content-Range", "")
            final_url = resp.geturl() if hasattr(resp, "geturl") else url
            status = getattr(resp, "status", 200) or 200
            raw = resp.read(_WEBFETCH_MAX_BYTES + 1)
            truncated = len(raw) > _WEBFETCH_MAX_BYTES
            raw = raw[:_WEBFETCH_MAX_BYTES]
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            since = if_modified_since or "上次抓取时"
            return ToolResult(True, f"# {url}\n# 304 Not Modified：内容自 {since} 未变更，沿用上次抓取内容。\n")
        if memo is not None and full_fetch:
            memo[url] = (False, f"HTTP {exc.code} {exc.reason}")
        if _is_cloudflare_challenge(exc):
            raise ToolError(
                f"目标站点被 Cloudflare 人机挑战拦截（HTTP {exc.code}，cf-mitigated: challenge）。"
                "无法获取正文；建议稍后重试、改用镜像/缓存来源，或让用户在浏览器确认后提供内容。"
            ) from exc
        raise ToolError(f"HTTP {exc.code} {exc.reason}（{url}）") from exc
    except urllib.error.URLError as exc:
        if memo is not None and full_fetch:
            memo[url] = (False, f"网络错误 {exc.reason}")
        raise ToolError(f"网络错误：{exc.reason}（{url}）") from exc

    if memo is not None and full_fetch:
        memo[url] = (True, "")

    text = _decode(raw)
    if "html" in content_type.lower() or text.lstrip()[:1] == "<":
        text = _html_to_text(text)

    from . import context as ctx_mod

    body = ctx_mod.truncate_text(text, 8_000, label="网页内容")
    head = [f"# {url}"]
    if final_url and final_url != url:
        head.append(f"# 源地址已重定向：{final_url}")
    meta = f"# type={content_type or 'unknown'}"
    if last_modified:
        meta += f" | last-modified={last_modified}"
    if etag:
        meta += f" | etag={etag}"
    total = 0
    if content_range:
        # bytes <start>-<end>/<total>
        m = re.match(r"bytes (\d+)-(\d+)/(\d+|\*)", content_range)
        if m:
            start, end = int(m.group(1)), int(m.group(2))
            total = int(m.group(3)) if m.group(3).isdigit() else 0
            meta += f" | 字节段 {start}-{end} / 共 {total or '?'}"
            offset = start  # 以服务器实际起点为准
            next_offset = end + 1
        else:
            next_offset = offset + len(raw)
    elif offset and status == 200:
        meta += " | 服务器不支持 Range，已从头读取"
        next_offset = len(raw)
    else:
        next_offset = offset + len(raw)
    head.append(meta)
    if truncated:
        head.append(f"# 已截断，可用 offset={next_offset} 续传")
    elif total and next_offset < total:
        head.append(f"# 已读至 {next_offset - 1}，可用 offset={next_offset} 续传")
    return ToolResult(True, "\n".join(head) + "\n\n" + body)


_HTML_STRIP = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.DOTALL | re.IGNORECASE)
_HTML_TAGS = re.compile(r"<[^>]+>")
_HTML_WS = re.compile(r"[ \t]*\n[ \t\n]*")


def _html_to_text(html: str) -> str:
    text = _HTML_STRIP.sub(" ", html)
    text = text.replace("</p>", "\n").replace("<br>", "\n").replace("<br/>", "\n").replace("<br />", "\n")
    text = text.replace("</div>", "\n").replace("</li>", "\n").replace("</h1>", "\n").replace("</h2>", "\n").replace("</h3>", "\n")
    text = _HTML_TAGS.sub(" ", text)
    text = text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"')
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


tool(
    "web_fetch",
    "抓取一个 http/https URL 并返回文本内容（HTML 会做基础剥壳）。"
    "适合读文档页、API JSON 响应、raw 文件。超时 30s，单次内容截断到 8000 字符。"
    "大文件分段读：结果头提示「可用 offset=N 续传」时，用 offset 参数从断点继续（Range）。"
    "条件请求：把上次结果头里的 last-modified 原样传入 if_modified_since，未变更时返回 304 提示、省流量。"
    "遇到 HTTP 403/503 会给出可读诊断（含 Cloudflare 人机挑战识别）；重定向换源会自动跟随并标注最终地址。"
    "不要用它读本地文件（用 read_file）。",
    {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "完整 URL，如 https://example.com/docs"},
            "offset": {"type": "integer", "description": "字节偏移（默认 0）；续传时用结果头提示的 offset 值", "minimum": 0},
            "if_modified_since": {
                "type": "string",
                "description": "上次结果头里的 last-modified 值（HTTP 日期格式），传了就发条件请求，304 时返回未变更提示",
            },
        },
        "required": ["url"],
    },
)(web_fetch)


def web_search(ctx: ToolContext, query: str, max_results: int = 0) -> ToolResult:
    """搜索网页并返回结果列表（标题 + URL + 摘要）。默认走 Bing（无 key），
    引擎可经 config.websearch 配置（bing / searxng / custom）。端点来自用户配置，
    模型只传 query——拿到 URL 后用 web_fetch 深读。
    """
    from . import websearch as _ws

    q = str(query or "").strip()
    if not q:
        raise ToolError("query 不能为空")
    n = int(max_results or 0)
    if n < 0 or n > 20:
        raise ToolError(f"max_results 取值 0-20（0 = 用配置默认），收到 {n}")
    cfg = getattr(ctx.config, "websearch", None)
    try:
        return ToolResult(True, _ws.search(cfg, q, n or None))
    except ValueError as exc:  # 配置错（含引擎字段缺失/未知引擎），可读文案
        raise ToolError(str(exc)) from exc
    except RuntimeError as exc:  # 网络/引擎错误
        raise ToolError(str(exc)) from exc


tool(
    "web_search",
    "搜索网页，返回 N 条结果（标题、URL、摘要）。适合回答需要外部/最新信息的问题；"
    "拿到 URL 后用 web_fetch 深读正文。默认引擎 Bing 不需要任何 key；"
    "搜索端点与引擎由用户在 config.json 的 websearch 块配置（searxng 自建实例 / "
    "custom 私有端点），本工具不消耗第三方密钥。结果只有摘要，判断以原文为准。",
    {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "搜索关键词，建议具体（技术词 + 场景）"},
            "max_results": {"type": "integer", "description": "返回条数 1-20，默认用配置（5）", "minimum": 0, "maximum": 20},
        },
        "required": ["query"],
    },
    gated=True,
)(web_search)


def task(
    ctx: ToolContext,
    description: str = "",
    agent_type: str = "explore",
    prompt: str = "",
    parallel: list | None = None,
) -> ToolResult:
    """派子代理，主上下文只收结论。由 AgentLoop 注入 spawn_subagent。

    prompt 是 description 的兼容别名：真机观察部分模型习惯传 prompt，硬拒会让它
    连试几轮浪费预算（2026-12-15 xing4.1 实测），这里合并容错。
    parallel 非空时：每次任务各建一份 git worktree 副本，派可写子代理并行执行
    （需要 git 工作区，非 git 降级串行只读）；description/agent_type 忽略。
    """
    text = (description or prompt or "").strip()
    if parallel is not None:
        if not isinstance(parallel, list) or not parallel:
            raise ToolError("parallel 必须是非空数组，每项 {description: 自包含任务描述}")
        if ctx.spawn_subagent is None:
            return ToolResult(False, "[error] 子代理不可用（未启用或当前为子代理会话）")
        return ctx.spawn_subagent(description=text, agent_type="explore", parallel=parallel)
    if not text:
        raise ToolError("description 不能为空（要自包含：查什么/审什么、按什么标准、输出格式）")
    if ctx.spawn_subagent is None:
        return ToolResult(False, "[error] 子代理不可用（未启用或当前为子代理会话）")
    return ctx.spawn_subagent(description=text, agent_type=agent_type)


tool(
    "task",
    "派一个子代理，主上下文只收它的结论（任务不进入主对话上下文）。四种类型："
    "explore（只读探索归纳：结论需逐个读超过 6 个文件时用，如全目录归类、按特征筛查、跨文件定位）；"
    "review（交叉审查：复核你本会话刚改的文件，自动附上改动清单，"
    "返回 APPROVE 或 REQUEST_CHANGES + P0/P1/P2 问题列表；重要改动提交前用）；"
    "research（联网调研：查外部资料/官方文档/版本兼容性，子代理自带 web_search + web_fetch）；"
    "write（可写子代理：在独立 git worktree 副本里完成一项开发任务，能改文件跑测试，"
    "完成后返回总结 + diff，需再用 merge_worktree 合并回主工作区）。"
    "parallel（并行多任务）：传 parallel 数组而非这两个参数——每项一条自包含任务描述，"
    "每个任务各得一份 worktree 副本并行执行，适合改不同模块的独立任务；"
    "需要 git 工作区（非 git 降级串行只读）；任务间不要有文件依赖。"
    "只读 1-2 个文件、或只需 grep 定位时自己做。子代理看不到你的对话历史，"
    "任务描述要自包含：改哪个目录/查什么范围、验收标准、输出格式。",
    {
        "type": "object",
        "properties": {
            "description": {
                "type": "string",
                "description": "自包含的任务描述：要改什么/查什么/审什么要求，验收标准与输出格式",
            },
            "agent_type": {
                "type": "string",
                "enum": ["explore", "review", "research", "write"],
                "description": "explore = 只读探索；review = 审查我本会话刚改的文件；"
                "research = 联网查资料；write = 在隔离副本里改代码（需 git 工作区）",
            },
            "prompt": {
                "type": "string",
                "description": "description 的兼容别名（二选一即可，内容要求同 description）",
            },
            "parallel": {
                "type": "array",
                "description": "并行任务列表（与 description/agent_type 互斥，传了这个则忽略那两个）："
                "每项 {description: 自包含任务描述}，每任务一份 git worktree 副本并行执行，"
                "最多 4 项（config.subagent_parallel_max_jobs）",
                "items": {
                    "type": "object",
                    "properties": {
                        "description": {"type": "string", "description": "自包含任务描述"},
                    },
                    "required": ["description"],
                },
            },
        },
        "required": ["description"],
    },
)(task)


def merge_worktree(ctx: ToolContext, id: str, action: str = "apply") -> ToolResult:
    """把可写子代理在 worktree 副本里的改动合并进主工作区（由 AgentLoop 注入实现）。"""
    if ctx.merge_worktree_fn is None:
        return ToolResult(False, "[error] 合并工具当前不可用（子代理未启用或当前为子代理会话）")
    return ctx.merge_worktree_fn(id=id, action=action)


tool(
    "merge_worktree",
    "把可写子代理在隔离副本里的改动合并进主工作区，或丢弃该副本。"
    "id 来自 task 返回的副本编号（wt1、wt2…）。apply 会逐文件检查点（/undo 可回滚合并），"
    "与主工作区基线后改动冲突的文件不自动合并、会列出由你处理；"
    "discard 直接删副本不应用任何改动。合并完成后副本自动清理；有冲突时副本保留供继续处理。"
    "只对已登记的副本生效，合并动作需用户确认。",
    {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "副本编号，如 wt1（见 task 返回的合并指引）"},
            "action": {
                "type": "string",
                "enum": ["apply", "discard"],
                "description": "apply = 合并进主工作区；discard = 丢弃副本（默认 apply）",
            },
        },
        "required": ["id"],
    },
)(merge_worktree)


def skill_read(ctx: ToolContext, name: str) -> ToolResult:
    """拉取技能方法论正文（渐进披露：系统提示只给了名字和一句话描述）。

    两种来源同一个入口：本地 SKILL.md，或 MCP 服务器的 prompts
    （名字带 <server>/<提示词> 前缀，由 AgentLoop 注入的 mcp 管理器分流）。
    """
    from . import skills as sk

    loaded = ctx.skills or []
    skill = sk.find_skill(loaded, name)
    if skill is not None:
        body = skill.body
        if not body:
            raise ToolError(f"技能文件读不到或为空: {skill.path}")
        return ToolResult(
            True,
            f"# 技能 {skill.name}\n\n{body}",
            {"skill": skill.name},
        )
    # 本地技能没有 → 服务器提示词（名字形如 server/prompt）
    if ctx.mcp is not None and "/" in name:
        ok, text = ctx.mcp.get_prompt(name)
        if ok:
            return ToolResult(True, f"# 服务器提示词 {name}\n\n{text}", {"skill": name})
        raise ToolError(text or f"提示词不存在: {name}")
    available = "、".join(s.name for s in loaded) or "（无技能，目录 .agmind/skills/ 为空）"
    if ctx.mcp is not None:
        specs = ctx.mcp.all_prompt_specs()
        if specs:
            available += "；服务器提示词：" + "、".join(s["name"] for s in specs)
    raise ToolError(f"技能不存在: {name}。可用技能：{available}")


tool(
    "skill_read",
    "按名字拉取一个技能的完整方法论（部署手册、发布流程、代码规范等）。"
    "系统提示里已列出可用技能与一句话描述；任务匹配某个技能的描述时，"
    "动手前先读它并按步骤执行。",
    {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "技能名（见系统提示的可用技能列表）"},
        },
        "required": ["name"],
    },
)(skill_read)


def _tool_available(entry: dict, config) -> bool:
    """gated 工具的可用性检查；config 为 None（无会话上下文的调用方）视为可用。"""
    if not entry.get("gated") or config is None:
        return True
    from . import websearch as _ws

    return _ws.is_enabled(config)


def schemas(names_filter: set[str] | None = None, config=None) -> list[dict]:
    """工具 JSON Schema。names_filter 不为空时只返回白名单内工具（子代理用）；
    gated 工具在 config 显式关闭时不下发（模型视角未注册）。"""
    return [
        {"type": "function", "function": {"name": v["name"], "description": v["description"], "parameters": v["parameters"]}}
        for v in _REGISTRY.values()
        if (names_filter is None or v["name"] in names_filter) and _tool_available(v, config)
    ]


def execute(ctx: ToolContext, name: str, args: dict) -> ToolResult:
    # MCP 动态工具：不在内置注册表，分发给注入的管理器
    if name.startswith("mcp__"):
        if ctx.mcp is None:
            return ToolResult(False, f"[error] MCP 未连接（当前会话不接入外部服务器）")
        ok, text = ctx.mcp.call(name, args)
        return ToolResult(ok, text)
    entry = _REGISTRY.get(name)
    if not entry:
        return ToolResult(False, f"[error] 未知工具: {name}")
    if not _tool_available(entry, ctx.config):
        return ToolResult(False, "[error] web_search 未启用（config.websearch.enabled=false）")
    try:
        return entry["fn"](ctx, **args)
    except TypeError as exc:
        return ToolResult(False, f"[error] 参数不匹配: {exc}")
    except ToolError as exc:
        return ToolResult(False, f"[error] {exc}")
    except Exception as exc:  # noqa: BLE001 - 工具层必须兜底，不能让异常打断整个循环
        return ToolResult(False, f"[error] {type(exc).__name__}: {exc}")


def names() -> list[str]:
    return list(_REGISTRY)
