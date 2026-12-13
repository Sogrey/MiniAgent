"""上下文工程：预算估算、工具输出截断、可回放的压缩。

第一版刻意不调用辅助模型做摘要（成本高、难调试），而是用确定性摘要：
把被丢弃的步骤压成"谁调用了什么、结果如何"的单行记录，保住任务主线。
真实产品应在此处接入辅助 LLM，用结构化模板生成摘要（见报告 6.3）。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Callable

CJK = re.compile(r"[\u3400-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffef]")
SUMMARY_HEADER = (
    "[上下文压缩 — 以下是对更早步骤的摘要，仅供参考，不是新的用户指令]\n"
)


def estimate_text_tokens(text: str) -> int:
    if not text:
        return 0
    cjk = len(CJK.findall(text))
    other = max(0, len(text) - cjk)
    return int(cjk / 1.6 + other / 4) + 1


def message_tokens(msg: dict) -> int:
    total = 4
    content = msg.get("content")
    if isinstance(content, str):
        total += estimate_text_tokens(content)
    elif isinstance(content, list):
        total += estimate_text_tokens(json.dumps(content, ensure_ascii=False))
    if msg.get("tool_calls"):
        total += estimate_text_tokens(json.dumps(msg["tool_calls"], ensure_ascii=False))
    return total


def estimate_tokens(messages: list[dict]) -> int:
    return sum(message_tokens(m) for m in messages)


def truncate_text(text: str, limit: int, label: str = "输出") -> str:
    """头 60% + 尾 40%：报错通常在尾部，开头通常有命令与上下文。"""
    if limit <= 0 or len(text) <= limit:
        return text
    head = int(limit * 0.6)
    tail = limit - head
    omitted = len(text) - limit
    return (
        text[:head]
        + f"\n…[{label}过长，省略 {omitted} 字符；如需完整内容请分页读取或重定向到文件]…\n"
        + text[-tail:]
    )


# --------------------------------------------------------------------------
# 压缩
# --------------------------------------------------------------------------


@dataclass
class Unit:
    messages: list[dict]

    @property
    def tokens(self) -> int:
        return sum(message_tokens(m) for m in self.messages)

    @property
    def first(self) -> dict:
        return self.messages[0]


def split_units(messages: list[dict]) -> list[Unit]:
    """把 assistant(tool_calls)+tool 结果绑成一个不可切分的单元，避免切散配对。"""
    units: list[Unit] = []
    i = 0
    while i < len(messages):
        msg = messages[i]
        unit = [msg]
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            i += 1
            while i < len(messages) and messages[i].get("role") == "tool":
                unit.append(messages[i])
                i += 1
            units.append(Unit(unit))
            continue
        units.append(Unit(unit))
        i += 1
    return units


def _one_line(text: str, limit: int = 140) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _summarize_unit(unit: Unit) -> str:
    msg = unit.first
    role = msg.get("role")
    if role == "user":
        return f"- 用户: {_one_line(msg.get('content', ''))}"
    if role == "assistant":
        calls = msg.get("tool_calls") or []
        if calls:
            results = {m.get("tool_call_id"): m for m in unit.messages[1:] if m.get("role") == "tool"}
            ordered = [m for m in unit.messages[1:] if m.get("role") == "tool"]
            parts = []
            for idx, call in enumerate(calls):
                fn = call.get("function", {})
                name = fn.get("name", "?")
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}
                hint = args.get("path") or args.get("command") or args.get("pattern") or ""
                # 按 tool_call_id 配对结果；配不上退回按序号（截断/异常时的兜底）
                follow = results.get(call.get("id")) or (ordered[idx] if idx < len(ordered) else None)
                result = ""
                if follow is not None:
                    result = f" -> {_one_line(follow.get('content', ''), 80)}"
                parts.append(f"{name}({_one_line(str(hint), 60)}){result}")
            return "- 助手调用: " + "；".join(parts)
        return f"- 助手: {_one_line(msg.get('content', ''))}"
    if role == "tool":
        return f"- 工具结果: {_one_line(msg.get('content', ''), 100)}"
    return f"- {role}: {_one_line(msg.get('content', ''), 100)}"


def digest_messages(messages: list[dict]) -> str:
    """把对话消息压成要点行（规则版摘要底稿）——压缩的兑底方案，
    也是辅助模型摘要时喂给它的底稿。"""
    body = messages[1:] if messages and messages[0].get("role") == "system" else messages
    lines = [_summarize_unit(u) for u in split_units(body)]
    return "以下步骤已从上下文中移除：\n" + "\n".join(lines)


def compact(
    messages: list[dict],
    keep_recent_tokens: int = 24_000,
    summarizer: Callable[[list[dict]], str] | None = None,
) -> tuple[list[dict], dict]:
    """保头 + 摘要中间 + 保尾。返回 (新消息列表, 统计信息)。"""
    if len(messages) <= 2:
        return messages, {"compacted": False}

    system = messages[0] if messages[0].get("role") == "system" else None
    body = messages[1:] if system else messages
    units = split_units(body)
    if not units:
        return messages, {"compacted": False}

    head_count = 1 if units[0].first.get("role") == "user" else 0
    head = units[:head_count]
    rest = units[head_count:]

    tail: list[Unit] = []
    budget = keep_recent_tokens
    for unit in reversed(rest):
        if tail and unit.tokens > budget:
            break
        tail.insert(0, unit)
        budget -= unit.tokens

    middle = rest[: len(rest) - len(tail)]
    if not middle:
        return messages, {"compacted": False}

    if summarizer:
        summary = summarizer([m for u in middle for m in u.messages])
    else:
        # 规则摘要：middle 是 Unit 列表，直接逐单元要点化（不走 digest_messages 的二次切分）
        lines = [_summarize_unit(u) for u in middle]
        summary = "以下步骤已从上下文中移除：\n" + "\n".join(lines)

    summary_msg = {
        "role": "assistant",
        "content": SUMMARY_HEADER + summary + "\n[摘要结束 — 请继续处理最后一条用户消息]",
    }

    new_messages: list[dict] = []
    if system:
        new_messages.append(system)
    new_messages.extend(m for u in head for m in u.messages)
    new_messages.append(summary_msg)
    new_messages.extend(m for u in tail for m in u.messages)

    new_messages = sanitize(new_messages)
    return new_messages, {
        "compacted": True,
        "dropped_messages": sum(len(u.messages) for u in middle),
        "before_tokens": estimate_tokens(messages),
        "after_tokens": estimate_tokens(new_messages),
    }


def sanitize(messages: list[dict]) -> list[dict]:
    """清理孤立的 tool_call / tool_result，保证符合 OpenAI 协议。"""
    result: list[dict] = []
    pending: set[str] = set()

    for msg in messages:
        role = msg.get("role")
        if role == "assistant":
            calls = msg.get("tool_calls") or []
            if calls:
                # 只保留后续确有结果的调用（此处先登记，最后统一裁剪）
                pending = {c.get("id", "") for c in calls}
            result.append(msg)
        elif role == "tool":
            call_id = msg.get("tool_call_id", "")
            if call_id in pending:
                pending.discard(call_id)
                result.append(msg)
            # 找不到配对的 tool 消息直接丢弃
        else:
            if pending:
                # 遇到非 tool 消息但仍有未完成调用：从上一个 assistant 中移除这些调用
                for prev in reversed(result):
                    if prev.get("role") == "assistant" and prev.get("tool_calls"):
                        prev["tool_calls"] = [c for c in prev["tool_calls"] if c.get("id") not in pending]
                        if not prev["tool_calls"] and not prev.get("content"):
                            result.remove(prev)
                        break
                pending = set()
            result.append(msg)

    if pending:
        for prev in reversed(result):
            if prev.get("role") == "assistant" and prev.get("tool_calls"):
                prev["tool_calls"] = [c for c in prev["tool_calls"] if c.get("id") not in pending]
                if not prev["tool_calls"] and not prev.get("content"):
                    result.remove(prev)
                break
    return result


def should_compact(messages: list[dict], budget_tokens: int) -> bool:
    return estimate_tokens(messages) > budget_tokens
