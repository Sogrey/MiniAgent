"""终端呈现基础：颜色能力、宽字符宽度、换行计算、VT 开关。

只用标准库。所有样式都是"可选"的：一旦关闭颜色（--no-color / NO_COLOR / 非 TTY），
sgr() 原样返回文本，上层逻辑不需要写两套。
"""
from __future__ import annotations

import os
import re
import shutil
import sys
import unicodedata

RESET = "\x1b[0m"

# 样式片段。多个片段用元组相加组合，最终拼成一条 SGR 序列，避免嵌套 reset 破坏外层样式。
BOLD = ("1",)
DIM = ("2",)
ITALIC = ("3",)
UNDERLINE = ("4",)
REVERSE = ("7",)
RED = ("31",)
GREEN = ("32",)
YELLOW = ("33",)
BLUE = ("34",)
MAGENTA = ("35",)
CYAN = ("36",)
GREY = ("90",)

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_ENABLED = True


def configure(color: bool) -> None:
    """按参数与环境变量决定是否输出颜色。"""
    global _ENABLED
    _ENABLED = bool(color) and not os.environ.get("NO_COLOR")


def enabled() -> bool:
    return _ENABLED


def supports_color(stream=None) -> bool:
    stream = stream or sys.stdout
    if os.environ.get("NO_COLOR"):
        return False
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError):
        return False


def enable_vt() -> None:
    """Windows 10+ 控制台默认关闭 VT 转义，打开它，失败也不影响使用。"""
    if os.name != "nt":
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)
    except Exception:  # noqa: BLE001 - 终端能力探测不能成为启动失败的理由
        pass


def sgr(style: tuple[str, ...], text: str) -> str:
    if not text or not style or not _ENABLED:
        return text
    return "\x1b[" + ";".join(style) + "m" + text + RESET


def strip_ansi(text: str) -> str:
    return _ANSI.sub("", text)


def char_width(ch: str) -> int:
    """终端列宽：CJK 与全角算 2 列，组合字符与控制字符算 0 列。"""
    if ch == "\t":
        return 4
    if ord(ch) < 32:
        return 0
    if unicodedata.combining(ch):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


def display_width(text: str) -> int:
    return sum(char_width(c) for c in strip_ansi(text))


def terminal_width(fallback: int = 100, cap: int = 110) -> int:
    """终端宽度。上限默认 110：再宽的长段落读起来就累了。"""
    try:
        cols = shutil.get_terminal_size((fallback, 24)).columns
    except OSError:
        cols = fallback
    return max(40, min(cols, cap))


def terminal_height(fallback: int = 24) -> int:
    """终端行数（状态栏滚动区用）。太小就不启用固定状态栏。"""
    try:
        rows = shutil.get_terminal_size((80, fallback)).lines
    except OSError:
        rows = fallback
    return max(1, rows)


def truncate(text: str, width: int) -> str:
    """按显示宽度截断，超出加省略号。不考虑转义序列（调用前自行 strip）。"""
    if width <= 0:
        return ""
    out = []
    used = 0
    for ch in strip_ansi(text):
        w = char_width(ch)
        if used + w > width - 1:
            out.append("…")
            break
        out.append(ch)
        used += w
    return "".join(out)


def shorten(text: str, width: int) -> str:
    """中间省略：保头保尾各半，中间换省略号（路径类文本尾巴更有信息量，不用尾截断）。"""
    if width <= 1:
        return "…"[:width] if width == 1 else ""
    total = display_width(text)
    if total <= width:
        return text
    head_w = (width - 1) // 2
    tail_w = width - 1 - head_w
    out: list[str] = []
    used = 0
    for ch in text:
        w = char_width(ch)
        if used + w > head_w:
            break
        out.append(ch)
        used += w
    out.append("…")
    tail: list[str] = []
    used = 0
    for ch in reversed(text):
        w = char_width(ch)
        if used + w > tail_w:
            break
        tail.append(ch)
        used += w
    return "".join(out) + "".join(reversed(tail))


def pad(text: str, width: int, align: str = "left") -> str:
    """按显示宽度补齐（用于 banner、帮助表的列对齐）。"""
    gap = width - display_width(text)
    if gap <= 0:
        return text
    if align == "right":
        return " " * gap + text
    return text + " " * gap


Token = tuple[str, tuple[str, ...]]
# 中文排版里不允许出现在行首的标点：折行时把它和前一个字一起带到下一行
_NO_LINE_START = "，。、；：！？）》】”’,.;:!?)]}"


def wrap_tokens(
    tokens: list[Token],
    width: int,
    first_prefix: str = "",
    next_prefix: str = "",
) -> list[tuple[str, list[Token]]]:
    """把带样式片段按显示宽度折行，返回 [(行前缀, 片段列表)]。

    折行规则：优先在空格处断；中文没有空格，就在字符边界硬断，保证不超宽。
    行首标点会连同前一个字一起挪到下一行，避免"。"单独占一行。
    """
    lines: list[tuple[str, list[Token]]] = []
    prefix = first_prefix
    cur: list[Token] = []
    col = display_width(prefix)
    limit = max(8, width)

    def flush() -> None:
        nonlocal cur, prefix, col
        while cur and cur[-1][0] == " ":
            cur.pop()
        lines.append((prefix, cur))
        cur = []
        prefix = next_prefix
        col = display_width(prefix)

    def width_of(tokens_: list[Token]) -> int:
        return sum(char_width(t) for t, _ in tokens_)

    for text, style in tokens:
        for ch in text:
            w = char_width(ch)
            if col + w > limit and cur and ch != " ":
                if ch in _NO_LINE_START and len(cur) >= 2:
                    # 把行尾已有的标点连同它前面的一个字一起带到下一行
                    tail: list[Token] = []
                    while cur and cur[-1][0] in _NO_LINE_START:
                        tail.insert(0, cur.pop())
                    if cur:
                        tail.insert(0, cur.pop())
                    flush()
                    for token_text, token_style in tail:
                        cur.append((token_text, token_style))
                        col += char_width(token_text)
                else:
                    space_at = None
                    for idx in range(len(cur) - 1, 0, -1):
                        if cur[idx][0] == " ":
                            space_at = idx
                            break
                    head = cur[:space_at] if space_at is not None else []
                    rest = cur[space_at + 1 :] if space_at is not None else []
                    if head and display_width(prefix) + width_of(head) > limit * 0.5:
                        # 英文按空格断词，别把单词劈成两半
                        while head and head[-1][0] == " ":
                            head.pop()
                        lines.append((prefix, head))
                        prefix = next_prefix
                        cur = list(rest)
                        col = display_width(prefix) + width_of(cur)
                    else:
                        flush()
            if ch == " " and not cur and col == display_width(prefix):
                continue  # 行首空格丢掉
            cur.append((ch, style))
            col += w

    flush()
    return lines


def paint(tokens: list[Token]) -> str:
    """把片段列表合成字符串，相同样式的相邻片段合并成一次 SGR。"""
    out: list[str] = []
    buf: list[str] = []
    current: tuple[str, ...] | None = None
    for text, style in tokens:
        if current is None:
            current = style
        elif style != current:
            out.append(sgr(current, "".join(buf)))
            buf = []
            current = style
        buf.append(text)
    if buf:
        out.append(sgr(current or (), "".join(buf)))
    return "".join(out)
