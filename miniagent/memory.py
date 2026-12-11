"""跨对话记忆：MEMORY.md（模型追加的长期要点）+ 每日会话日志（自动摘录）。

三级记忆，各管一段：
1. 上下文内压缩（context.compact）——单轮会话内的短期记忆，窗口内自愈；
2. 会话快照（session.messages + --resume）——会话级中期记忆，可恢复可回滚；
3. 本模块——跨对话长期记忆：换对话、重启进程后仍然可用。

目录约定（workspace 根，git 应忽略）：
  .mini-agent/
    memory/MEMORY.md               长期要点：模型经 memory_append 追加，人工可编辑
    memory/sessions/YYYY-MM-DD.md  每日会话自动日志：会话结束时确定性摘录（不调模型）
    tmp/                           agent 工作临时目录（系统提示告知模型可用）

日志摘录复用 context 的单行摘要（谁调用了什么、结果如何），保证零依赖、开销恒定。
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from . import context

ROOT_NAME = ".mini-agent"
MEMORY_LIMIT = 8_000  # MEMORY.md 注入上限（字符）
LOG_LIMIT = 4_000  # 单次注入的历史日志上限


def root(workspace: Path) -> Path:
    return workspace / ROOT_NAME


def memory_file(workspace: Path) -> Path:
    return root(workspace) / "memory" / "MEMORY.md"


def log_dir(workspace: Path) -> Path:
    return root(workspace) / "memory" / "sessions"


def tmp_dir(workspace: Path) -> Path:
    return root(workspace) / "tmp"


def ensure_dirs(workspace: Path) -> None:
    for path in (memory_file(workspace).parent, log_dir(workspace), tmp_dir(workspace)):
        path.mkdir(parents=True, exist_ok=True)


# ---------- 注入（新对话启动时） ----------

def load_prompt_section(workspace: Path) -> str:
    """拼一段可注入系统提示的记忆：MEMORY.md 全量 + 今日日志尾部。"""
    ensure_dirs(workspace)
    parts: list[str] = []

    memory = memory_file(workspace)
    if memory.is_file():
        text = memory.read_text(encoding="utf-8", errors="replace").strip()
        if text:
            if len(text) > MEMORY_LIMIT:
                text = text[-MEMORY_LIMIT:] + "\n…（更早的记忆已截断）"
            parts.append("# 长期记忆（来自 .mini-agent/memory/MEMORY.md，模型与人工共同维护）\n" + text)

    tail = _recent_log_tail(workspace)
    if tail:
        parts.append(
            "# 近期会话记录（自动摘录，来自 .mini-agent/memory/sessions/）\n" + tail
        )
    return "\n\n".join(parts)


def _recent_log_tail(workspace: Path) -> str:
    """取最近 2 天日志文件中最新的会话块。"""
    files = sorted(log_dir(workspace).glob("*.md"))[-2:]
    blocks: list[str] = []
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace").strip()
        if text:
            blocks.append(f"## {path.stem}\n" + text.split("## ", 1)[-1])
    if not blocks:
        return ""
    tail = "\n\n".join(blocks)
    if len(tail) > LOG_LIMIT:
        tail = tail[-LOG_LIMIT:] + "\n…（更早的记录已截断）"
    return tail


# ---------- 长期记忆（模型工具 memory_append 调用） ----------

def append_to_memory(workspace: Path, text: str) -> str:
    """追加一条长期记忆。只追加不覆盖，防止模型重写搞坏整份记忆。"""
    text = text.strip()
    if not text:
        return "[error] 记忆内容为空"
    ensure_dirs(workspace)
    path = memory_file(workspace)
    stamp = datetime.now().strftime("%Y-%m-%d")
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"- ({stamp}) {text}\n")
    return f"已记入长期记忆: {text[:80]}"


def read_memory(workspace: Path) -> str:
    path = memory_file(workspace)
    if not path.is_file():
        return "（长期记忆为空。用 memory_append 记入第一条。）"
    return path.read_text(encoding="utf-8", errors="replace")


# ---------- 会话日志（cli 在会话结束时调用，确定性、不调模型） ----------

def log_session_end(workspace: Path, session_id: str, messages: list[dict], usage: dict) -> str:
    """把一次会话摘录成日志块，追加到当天的 sessions/YYYY-MM-DD.md。"""
    ensure_dirs(workspace)
    today = datetime.now()
    path = log_dir(workspace) / f"{today:%Y-%m-%d}.md"

    user_texts = [m.get("content", "") for m in messages if m.get("role") == "user"]
    task = next((t for t in user_texts if t.strip()), "") if user_texts else ""
    task = " ".join(task.split())[:160]

    bodies = [m for m in messages if m.get("role") != "system"]
    steps = [context._summarize_unit(u) for u in context.split_units(bodies)]
    # 每条用户消息都是一步；日志里只保留工具调用与最后回复，避免与任务行重复
    steps = [s for s in steps if not s.startswith("- 用户:")]
    if len(steps) > 12:
        steps = steps[:6] + [f"- …（中间 {len(steps) - 8} 步省略）"] + steps[-2:]

    final = ""
    for m in reversed(messages):
        if m.get("role") == "assistant" and m.get("content"):
            final = " ".join(str(m["content"]).split())[:200]
            break

    lines = [f"## {today:%H:%M} 会话 {session_id}"]
    if task:
        lines.append(f"- 任务: {task}")
    if steps:
        lines.extend(steps)
    if final:
        lines.append(f"- 结果: {final}")
    total = int(usage.get("total_tokens") or 0)
    if total:
        lines.append(f"- tokens: {total}")

    with path.open("a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n\n")
    return f"会话日志已写入 {path.name}"
