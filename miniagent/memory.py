"""跨对话记忆：MEMORY.md（模型追加的长期要点）+ 每日会话日志（自动摘录）。

三级记忆，各管一段：
1. 上下文内压缩（context.compact）——单轮会话内的短期记忆，窗口内自愈；
2. 会话快照（session.messages + --resume）——会话级中期记忆，可恢复可回滚；
3. 本模块——跨对话长期记忆：换对话、重启进程后仍然可用。

目录约定（workspace 根，git 应忽略）：
  .mini-agent/
    memory/MEMORY.md               长期要点：模型经 memory_append 追加，人工可编辑
    memory/sessions/YYYY-MM-DD.md  每日会话自动日志：每轮增量落盘（不调模型）
    tmp/                           agent 工作临时目录（系统提示告知模型可用）

日志只记关键信息（任务 / 动作 / 结果 / 用量），不记流水账：
不搬工具结果预览，重复同工具调用合并计数，失败标记 ✗；
每轮结束立即迫盘，强杀进程最多丢当前轮。
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from . import context

ROOT_NAME = ".mini-agent"
MEMORY_LIMIT = 8_000  # MEMORY.md 注入上限（字符）
LOG_LIMIT = 4_000  # 单次注入的历史日志上限
MIN_MEANINGFUL = 6  # 过短的用户消息按闲聊丢弃，不逃日志

# 闲聊/无信息量模式：命中则该内容不进任何记忆（MODEL.md、日志）。
# 刻意保守——只拦明显的寒暄与确认，宁可多记不可误杀。
_CHATTER_PATTERNS = [
    r"^(?:(?:嗯+|哦+|哈+|好+|行+|对+|是+|否|ok|okay|好的?|可以|收到|明白|了解|懂的?了?|继续|接着?来|等等?|稍等|谢谢|感谢|辛苦了?|再会|拜拜|晚安|加油|没问题|就这样|完成|结束|done|continue|ok的?)[!。！!.～~\s]*)$",
    r"^(?:test|测试|hello|hi|hey|你好(呀|啊)?|你们好|早上好|下午好|晚上好)[!！!。\s]*$",
    r"^(?:你|您)(?:好|在吗|在不在|是谁|能做什么|会什么|怎么用|是什么模型)[?？\s]*$",
    r"^/\w+\s*$",  # 纯斜杠命令，无信息量
]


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


def is_chatter(text: str) -> bool:
    """判断一段用户/模型文本是否为无信息量的闲聊（不进任何记忆）。"""
    t = text.strip()
    return len(t) < MIN_MEANINGFUL or any(re.match(p, t, re.IGNORECASE) for p in _CHATTER_PATTERNS)


def is_trivial_session(messages: list[dict]) -> bool:
    """整个会话是否无记录价值：没有工具调用、没有有效任务、又短。"""
    has_tool = any(m.get("role") == "assistant" and m.get("tool_calls") for m in messages)
    if has_tool:
        return False
    user_texts = [m.get("content", "") for m in messages if m.get("role") == "user"]
    if not user_texts:
        return True
    return all(isinstance(t, str) and (is_chatter(t) or len(t.strip()) < MIN_MEANINGFUL * 3) for t in user_texts)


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

_NOT_WORTH_MEMO = (
    "临时状态（当前任务的TODO、刚读过的文件）",
    "闲聊/寒暄/情绪表达",
    "一句就能从代码里看出来的事实（只记录需要跨会话才能知道的事）",
    "敏感信息（密钥、密码、内网地址）",
)


def append_to_memory(workspace: Path, text: str) -> str:
    """追加一条长期记忆。只追加不覆盖，防止模型重写搞坏整份记忆。

    有两道过滤：闲聊直接拒收；疑似价值不足时拒收并提示记录标准。
    判断不了就拒收——记忆的价值靠信噪比，宁缺毋滥。
    """
    text = text.strip()
    if not text:
        return "[error] 记忆内容为空"
    if is_chatter(text):
        return "[拒绝] 这条属于闲聊/寒暄，不值得占用长期记忆。值得记的是：关键决策、踩过的坑、用户偏好、重要文件位置"
    if len(text) < 10 and not re.search(r"[\u4e00-\u9fffA-Za-z]", text):
        return "[拒绝] 记忆内容太短且无实质信息"

    path = memory_file(workspace)
    existing = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
    head = f"- ({datetime.now():%Y-%m-%d}) {text}"
    if head.split(") ", 1)[-1] in existing:
        return "[跳过] 这条已在长期记忆里，不重复记录"

    ensure_dirs(workspace)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(head + "\n")
    return f"已记入长期记忆: {text[:80]}"


def memo_reject_hint() -> str:
    """给系统提示用的“什么不该记”清单。"""
    return "；".join(_NOT_WORTH_MEMO)


def read_memory(workspace: Path) -> str:
    path = memory_file(workspace)
    if not path.is_file():
        return "（长期记忆为空。用 memory_append 记入第一条。）"
    return path.read_text(encoding="utf-8", errors="replace")


def _failed(result_text: str) -> bool:
    """工具结果是否算失败（日志里标记 ✗）。"""
    if result_text.startswith(("[error]", "[denied]", "[blocked]")):
        return True
    m = re.search(r"exit=(-?\d+)", result_text)
    return bool(m and int(m.group(1)) != 0)


def _call_hint(args: dict) -> str:
    for key in ("path", "file", "command", "pattern", "query", "url"):
        if args.get(key):
            return str(args[key])
    return ""


def summarize_actions(turn_messages: list[dict]) -> str:
    """把一轮消息压成一行「动作」：工具调用去重计数，不带结果预览。

    格式：read_file × 3（a.py、b.py、c.py）；run_shell(python -m unittest) ✗
    """
    groups: list[tuple[str, list[str], int, int]] = []  # (名称, hints, 次数, 失败数)
    for unit in context.split_units(turn_messages):
        msg = unit.first
        if msg.get("role") != "assistant" or not msg.get("tool_calls"):
            continue
        calls = msg["tool_calls"]
        follow = [m for m in unit.messages[1:] if m.get("role") == "tool"]
        for i, call in enumerate(calls):
            fn = call.get("function", {})
            name = fn.get("name", "?")
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            result = follow[i].get("content", "") if i < len(follow) else ""
            failed = _failed(str(result))
            if groups and groups[-1][0] == name:
                name_, hints, n, bad = groups[-1]
                hints.append(_call_hint(args))
                groups[-1] = (name_, hints, n + 1, bad + int(failed))
            else:
                groups.append((name, [_call_hint(args)], 1, int(failed)))

    parts: list[str] = []
    for name, hints, n, bad in groups:
        shown = [h for h in hints if h]
        shown = shown[:4]
        more = n - len(shown)
        inner = "、".join(context._one_line(h, 48) for h in shown)
        if more > 0:
            inner += f"、…共{n}个" if inner else f"共{n}个"
        mark = " ✗" if bad else ""
        body = f"({inner})" if inner else ""
        parts.append(f"{name} × {n}{body}{mark}" if n > 1 else f"{name}{body}{mark}")
    return "；".join(parts)


class SessionLog:
    """每日会话日志的增量写入器：每轮落盘，强杀最多丢当前轮。

    格式（只记关键，不记流水账）：

      ## 23:35 会话 <id>                    ← 首个有效轮次时写入
      - 任务: 把超时改成 60
      - 动作: read_file × 3（a.py、b.py、c.py）；run_shell(python -m unittest) ✗
      - 动作: edit_file(c.py)                ← 每轮一行
      - 结果: 已改完，超时现在是 60。
      - tokens: 42420                       ← close() 时写入

    "用户编程习惯 / 收益”类长期要点由模型经 memory_append 写入 MEMORY.md，
    日志只管“这个会话做了什么、结果如何”。
    """

    def __init__(self, workspace: Path, session_id: str) -> None:
        self.workspace = workspace
        self.session_id = session_id
        self._header_written = False
        self._turns_logged = 0

    def _today_file(self) -> Path:
        return log_dir(self.workspace) / f"{datetime.now():%Y-%m-%d}.md"

    def _append(self, lines: list[str]) -> None:
        ensure_dirs(self.workspace)
        with self._today_file().open("a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")

    def log_turn(self, turn_messages: list[dict]) -> bool:
        """一轮结束立即迫盘（cli 在每次 run_turn 后调用）。

        纯闲聊轮不写；首个有效轮次先写块头与任务行。
        """
        action = summarize_actions(turn_messages)
        task = ""
        for m in turn_messages:
            if m.get("role") == "user" and not is_chatter(str(m.get("content", ""))):
                task = " ".join(str(m["content"]).split())[:160]
                break
        if not self._header_written:
            if not action and not task:
                return False  # 整轮闲聊，还没有值得开块的内容
            head = [f"## {datetime.now():%H:%M} 会话 {self.session_id}"]
            if task:
                head.append(f"- 任务: {task}")
            self._append(head)
            self._header_written = True
        if action:
            self._append([f"- 动作: {action}"])
            self._turns_logged += 1
        return True

    def close(self, messages: list[dict], usage: dict) -> str:
        """会话退出时收尾：补最后回复与用量。从未写过块头则放弃（闲聊会话）。"""
        if not self._header_written:
            if is_trivial_session(messages):
                return "闲聊会话，不值得记录，已舍弃"
            # 兜底：没经过 log_turn 的旧路径（如测试直接调 close）
            self.log_turn(messages)
        final = ""
        for m in reversed(messages):
            if m.get("role") == "assistant" and m.get("content") and not is_chatter(str(m["content"])):
                final = " ".join(str(m["content"]).split())[:200]
                break
        lines: list[str] = []
        if final:
            lines.append(f"- 结果: {final}")
        total = int(usage.get("total_tokens") or 0)
        if total:
            lines.append(f"- tokens: {total}")
        if lines:
            self._append(lines)
        return f"会话日志已写入 {self._today_file().name}"
