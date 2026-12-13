"""终端单选菜单（--init 厂商/模型选择）：↑↓ 移动、回车确认、Esc 取消、可键入序号/自定义 id。

真终端走平台原始键（Windows msvcrt / POSIX termios cbreak），原地重绘光标行；
非 TTY（管道 / CI / 单测）自动退回编号 input()——脚本与测试不需要终端也能跑。
渲染只用 VT 上移+清行，颜色走 theme（NO_COLOR 自动裸文本）。零依赖。
"""
from __future__ import annotations

import os
import sys

from . import theme

HINT = "↑↓ 选择 · 回车确认 · Esc 取消 · 直接输入序号或自定义 id"


def _is_tty() -> bool:
    try:
        return bool(sys.stdin and sys.stdin.isatty() and sys.stdout and sys.stdout.isatty())
    except (AttributeError, ValueError):
        return False


def _win_events():
    """Windows 控制台键事件流：(kind, ch)，kind ∈ up/down/home/end/enter/esc/backspace/interrupt/text。"""
    import msvcrt

    special = {"H": "up", "P": "down", "G": "home", "O": "end"}
    while True:
        ch = msvcrt.getwch()
        if ch in ("\x00", "\xe0"):
            kind = special.get(msvcrt.getwch())
            if kind:
                yield (kind, "")
        elif ch == "\r":
            yield ("enter", "")
        elif ch == "\x1b":
            yield ("esc", "")
        elif ch == "\x03":
            yield ("interrupt", "")
        elif ch in ("\x08", "\x7f"):
            yield ("backspace", "")
        elif ch >= " ":
            if "\ud800" <= ch <= "\udbff":  # 非 BMP 字符是代理对，补读低代理
                ch += msvcrt.getwch()
            yield ("text", ch)
        # 其余控制字符忽略


def _posix_events():
    """POSIX cbreak 键事件流：与 _win_events 同构。"""
    import select
    import termios
    import tty

    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        while True:
            ch = sys.stdin.read(1)
            if ch == "\x1b":
                # 短超时区分「方向键转义序列」与「单独 Esc」
                if not select.select([sys.stdin], [], [], 0.05)[0]:
                    yield ("esc", "")
                    continue
                seq = sys.stdin.read(2)
                if seq == "[A":
                    yield ("up", "")
                elif seq == "[B":
                    yield ("down", "")
                elif seq == "[H":
                    yield ("home", "")
                elif seq == "[F":
                    yield ("end", "")
                # 其他转义序列忽略
            elif ch in ("\r", "\n"):
                yield ("enter", "")
            elif ch == "\x03":
                yield ("interrupt", "")
            elif ch == "\x7f":
                yield ("backspace", "")
            else:
                yield ("text", ch)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def select_from_list(
    prompt: str,
    items: list[str],
    details: list[str] | None = None,
    default: int = 0,
    reader=None,
    selected_suffix: str = "",
) -> int | str | None:
    """单选菜单。

    返回：int = 选中下标；str = 用户键入的文本（序号越界时也按文本返回）；
    None = 取消（Esc / 退路 EOF）。空列表直接返回 None。
    selected_suffix：选中项行尾标记（如「（设为默认）」），随光标同步移动，
    让「行首的单选状态 + 行尾的角色说明」始终指向同一项。
    非 TTY 且未注入 reader 时走编号 input() 退路；Ctrl-C 以 KeyboardInterrupt 上抛。
    """
    if not items:
        return None
    default = max(0, min(int(default), len(items) - 1))
    details = details or [""] * len(items)
    if reader is None:
        if not _is_tty():
            return _fallback_input(prompt, items, details, default, selected_suffix)
        theme.enable_vt()
        reader = _win_events() if os.name == "nt" else _posix_events()
    return _loop_tty(prompt, items, details, default, reader, selected_suffix)


def _fallback_input(prompt, items, details, default, selected_suffix="") -> int | str | None:
    """非终端退路：打印编号列表后读一行。"""
    print(prompt)
    for i, title in enumerate(items):
        mark = "●" if i == default else "○"
        suffix = selected_suffix if i == default else ""
        print(f"  {mark} {i + 1:>2}. {title}{suffix}")
        if details[i]:
            print(theme.sgr(theme.GREY, f"        {details[i]}"))
    try:
        raw = input("选择 [回车 = 默认；输入序号或自定义 id]：").strip()
    except EOFError:
        return None
    if not raw:
        return default
    if raw.isdigit():
        idx = int(raw) - 1
        if 0 <= idx < len(items):
            return idx
    return raw


def _loop_tty(prompt, items, details, cursor, reader, selected_suffix="") -> int | str | None:
    """真终端交互循环：原地重绘，缓冲行支持键入序号 / 自定义 id / 退格。

    行数按块实际计算（有详情行两项一行，无详情一行）：print 补的最后一个换行
    让光标停在块下方，重绘上移 = len(rows)，与块结构无关地稳定。
    """
    n = len(items)
    buffer = ""
    width = theme.terminal_width()  # 超宽折行会破坏行高假设，一律截断

    def block() -> list[str]:
        parts = ["\r\x1b[K" + theme.sgr(theme.BOLD, theme.truncate(prompt, width))]
        for i, (title, detail) in enumerate(zip(items, details)):
            mark = "●" if i == cursor else "○"
            suffix = selected_suffix if i == cursor else ""
            line = theme.truncate(f" {mark} {i + 1:>2}. {title}{suffix}", width)
            if i == cursor:
                line = theme.sgr(theme.BOLD, line)
            parts.append("\r\x1b[K" + line)
            plain_detail = theme.truncate(f"        {detail}", width) if detail else ""
            if plain_detail:
                parts.append("\r\x1b[K" + theme.sgr(theme.GREY, plain_detail))
        tip = theme.truncate(f"  {HINT}   输入：{buffer}" if buffer else f"  {HINT}", width)
        parts.append("\r\x1b[K" + theme.sgr(theme.GREY, tip))
        return parts

    print("\n".join(block()), flush=True)
    events = iter(reader)
    while True:
        kind, ch = next(events)
        if kind == "interrupt":
            raise KeyboardInterrupt
        if kind == "up":
            cursor = (cursor - 1) % n
        elif kind == "down":
            cursor = (cursor + 1) % n
        elif kind == "home":
            cursor = 0
        elif kind == "end":
            cursor = n - 1
        elif kind == "backspace":
            buffer = buffer[:-1]
        elif kind == "esc":
            return None
        elif kind == "enter":
            text = buffer.strip()
            if text:
                if text.isdigit():
                    idx = int(text) - 1
                    if 0 <= idx < n:
                        return idx
                return text
            return cursor
        elif kind == "text":
            buffer += ch
        # 上移序列必须单独发、不能拼进 join：跟在它后面的换行会把光标再压回一行，
        # 每帧净上移少一行 → 「选择厂商」漂移重影（真机反馈踩坑，测试已钉死）。
        # print 补的末换行让光标停在块下一行，故上移量 = 块实际行数。
        rows = block()
        print(f"\x1b[{len(rows)}A", end="", flush=True)
        print("\n".join(rows), flush=True)
