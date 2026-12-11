"""行编辑器：无第三方依赖的输入框，带历史、Tab 补全菜单与语法框。

设计目标对齐 Claude Code 那类终端体验：

- 输入区是一个带边框的卡片，支持软折行（CJK 按 2 列算），光标定位正确；
- Tab 在框下弹出命令菜单，↑↓ 选择、Enter 采纳、Esc 关闭；
- 提交后输入框原地冻结成一张"用户消息卡片"，不会随重绘漂移；
- 非 TTY（管道、CI）退回内置 input()。

注意：所有会被重复绘制的内容都不能自带换行——之前提示符里塞了一个 "\n"，
每敲一个字符就整体下移一行，就是这个问题。
"""
from __future__ import annotations

import os
import sys

from . import theme

HINT_PREFIX = "  "


class Completer:
    """补全接口：给当前整行与光标位置，返回 (候选列表, 替换起点)。"""

    def complete(self, text: str, cursor: int) -> tuple[list[tuple[str, str]], int]:
        return [], cursor


class _State:
    """一次 read() 的可变状态。渲染与按键逻辑都在这里，便于离线测试。"""

    def __init__(self, prompt: str, prompt_plain: str, completer: Completer | None,
                 history: list[str], write, cols: int, hint: str = "") -> None:
        self.completer = completer
        self.history = history
        self.write = write
        self.cols = max(30, cols)
        self.hint = hint

        # 输入框几何：总宽 box_w，内部文本宽 text_w
        self.box_w = max(24, min(self.cols - 2, 108))
        self.text_w = max(8, self.box_w - 8)

        self.buf = ""
        self.cursor = 0
        self.menu: list[tuple[str, str]] | None = None
        self.menu_idx = 0
        self.menu_start = 0
        self.hist_idx: int | None = None
        self.draft = ""
        self.cursor_row = 0

    # ---------- 文本布局 ----------

    def _layout_text(self) -> tuple[list[str], list[tuple[int, int]]]:
        rows: list[str] = [""]
        row, col = 0, 0
        positions: list[tuple[int, int]] = []
        for ch in self.buf:
            positions.append((row, col))
            if ch == "\n":
                rows.append("")
                row += 1
                col = 0
                continue
            w = theme.char_width(ch)
            if col + w > self.text_w:
                rows.append("")
                row += 1
                col = 0
                positions[-1] = (row, col)
            rows[row] += ch
            col += w
        positions.append((row, col))
        return rows, positions

    def _top(self) -> str:
        return (
            theme.sgr(theme.GREY, "  ╭─ ")
            + theme.sgr(theme.BOLD, "你")
            + theme.sgr(theme.GREY, " " + "─" * max(0, self.box_w - 9) + "╮")
        )

    def _bottom(self) -> str:
        return theme.sgr(theme.GREY, "  ╰" + "─" * max(0, self.box_w - 4) + "╯")

    def _content_line(self, row_text: str, first: bool) -> str:
        body = row_text if row_text else ""
        pad = " " * max(0, self.text_w - theme.display_width(body))
        left = "  " + theme.sgr(theme.GREY, "│ ") + theme.sgr(theme.CYAN, "❯ " if first else "  ")
        return left + body + pad + theme.sgr(theme.GREY, " │")

    def _render(self, with_hint: bool = True) -> tuple[list[str], int, int]:
        rows, positions = self._layout_text()
        lines = [self._top()]
        if not self.buf:
            rows = [theme.sgr(theme.GREY, "问点什么，或输入 / 查看命令")]
        for index, row in enumerate(rows):
            lines.append(self._content_line(row, index == 0))
        lines.append(self._bottom())
        if with_hint and self.hint:
            lines.append(HINT_PREFIX + theme.sgr(theme.GREY, theme.truncate(self.hint, self.box_w - 4)))

        cursor_row, cursor_col = positions[min(self.cursor, len(positions) - 1)]
        return lines, 1 + cursor_row, 6 + cursor_col

    def redraw(self, with_hint: bool = True) -> None:
        lines, crow, ccol = self._render(with_hint)
        parts: list[str] = []
        if self.cursor_row:
            parts.append(f"\x1b[{self.cursor_row}A")
        parts.append("\r\x1b[J")
        parts.append(lines[0])
        for line in lines[1:]:
            parts.append("\n" + line)

        last = len(lines) - 1
        if self.menu:
            for i, (value, desc) in enumerate(self.menu):
                label = theme.truncate(f"{value.strip()}  {desc}", self.box_w - 8)
                style = theme.REVERSE if i == self.menu_idx else theme.GREY
                parts.append("\n" + "  " + theme.sgr(style, " " + label + " "))
            last += len(self.menu)

        up = last - crow
        if up:
            parts.append(f"\x1b[{up}A")
        parts.append("\r")
        if ccol:
            parts.append(f"\x1b[{ccol}C")

        self.cursor_row = crow
        self.write("".join(parts))

    # ---------- 擦除 / 冻结 ----------

    def erase(self) -> None:
        parts: list[str] = []
        if self.cursor_row:
            parts.append(f"\x1b[{self.cursor_row}A")
        parts.append("\r\x1b[J")
        self.write("".join(parts))
        self.cursor_row = 0

    # ---------- 编辑 ----------

    def insert(self, text: str) -> None:
        self.buf = self.buf[: self.cursor] + text + self.buf[self.cursor :]
        self.cursor += len(text)

    def _replace(self, start: int, value: str) -> None:
        self.buf = self.buf[:start] + value + self.buf[self.cursor :]
        self.cursor = start + len(value)

    def _close_menu(self) -> None:
        self.menu = None
        self.menu_idx = 0

    # ---------- 补全 ----------

    def _complete(self) -> None:
        if not self.completer:
            return
        matches, start = self.completer.complete(self.buf, self.cursor)
        if not matches:
            self._close_menu()
            return
        if len(matches) == 1:
            self.menu_start = start
            self._replace(start, matches[0][0])
            self._close_menu()
            return

        common = os.path.commonprefix([m[0] for m in matches])
        if len(common) > self.cursor - start:
            self._replace(start, common)
        self.menu = matches
        self.menu_start = start
        self.menu_idx = 0

    # ---------- 按键 ----------

    def handle(self, kind: str, data: str = "") -> tuple[str, str] | None:
        """返回 None 表示继续编辑；返回 ("submit"/"eof"/"interrupt", 文本)。"""
        if kind == "text":
            self._close_menu()
            self.insert(data)
            return None

        if kind == "enter":
            if self.menu:
                self._replace(self.menu_start, self.menu[self.menu_idx][0])
                self._close_menu()
                return None
            if self.cursor != len(self.buf):
                self.cursor = len(self.buf)
                self.redraw()
            return ("submit", self.buf)

        if kind == "newline":
            self._close_menu()
            self.insert("\n")
            return None

        if kind == "tab":
            self._complete()
            return None

        if kind == "esc":
            self._close_menu()
            return None

        if kind == "interrupt":
            return ("interrupt", "")

        if kind == "eof":
            if not self.buf:
                return ("eof", "")
            return self.handle("delete")

        if kind == "kill":
            self.buf = ""
            self.cursor = 0
            self._close_menu()
            return None

        if kind == "clear":
            self.write("\x1b[2J\x1b[H")
            self.cursor_row = 0
            return None

        if kind == "backspace":
            if self.cursor:
                self.buf = self.buf[: self.cursor - 1] + self.buf[self.cursor :]
                self.cursor -= 1
            return None

        if kind == "delete":
            if self.cursor < len(self.buf):
                self.buf = self.buf[: self.cursor] + self.buf[self.cursor + 1 :]
            return None

        if kind == "left":
            if self.menu:
                self._close_menu()
            self.cursor = max(0, self.cursor - 1)
            return None

        if kind == "right":
            if self.menu:
                self._close_menu()
            self.cursor = min(len(self.buf), self.cursor + 1)
            return None

        if kind == "home":
            self.cursor = 0
            return None

        if kind == "end":
            self.cursor = len(self.buf)
            return None

        if kind in ("up", "down"):
            if self.menu:
                step = -1 if kind == "up" else 1
                self.menu_idx = (self.menu_idx + step) % len(self.menu)
                return None
            self._history(kind)
            return None

        return None

    def _history(self, kind: str) -> None:
        if not self.history:
            return
        if kind == "up":
            if self.hist_idx is None:
                self.draft = self.buf
                self.hist_idx = len(self.history) - 1
            elif self.hist_idx > 0:
                self.hist_idx -= 1
            self.buf = self.history[self.hist_idx]
            self.cursor = len(self.buf)
            return
        if self.hist_idx is None:
            return
        self.hist_idx += 1
        if self.hist_idx >= len(self.history):
            self.hist_idx = None
            self.buf = self.draft
        else:
            self.buf = self.history[self.hist_idx]
        self.cursor = len(self.buf)


class LineEditor:
    def __init__(self, completer: Completer | None = None, history: list[str] | None = None) -> None:
        self.completer = completer
        self.history = history if history is not None else []

    # ---------- 对外 ----------

    def read(self, hint: str = "", plain_prompt: str = "你 ❯ ") -> str | None:
        """读一条消息。回车发送，Ctrl+回车换行。返回 None 表示 EOF（Ctrl-D）。"""
        if not self._interactive():
            try:
                return input(plain_prompt)
            except EOFError:
                return None

        self.history = self.history[-200:]
        state = _State(
            prompt="",
            prompt_plain="",
            completer=self.completer,
            history=self.history,
            write=self._write,
            cols=theme.terminal_width(cap=200),
            hint=hint,
        )
        self._write("\n")  # 与上一段输出隔一行；只写一次，重绘不再重复
        state.redraw()

        result = self._loop(state)
        kind, line = result

        if kind == "submit":
            if not line.strip():
                state.erase()
                return ""
            state.redraw(with_hint=False)  # 输入框原地冻结成用户消息卡片
            self._write("\n\n")  # 卡片与后续输出之间留一行
            if not self.history or self.history[-1] != line:
                self.history.append(line)
            return line

        state.erase()
        if kind == "interrupt":
            return ""
        return None

    # ---------- 内部 ----------

    @staticmethod
    def _write(text: str) -> None:
        sys.stdout.write(text)
        sys.stdout.flush()

    @staticmethod
    def _interactive() -> bool:
        try:
            return bool(sys.stdin.isatty() and sys.stdout.isatty())
        except (AttributeError, ValueError):
            return False

    def _loop(self, state: _State) -> tuple[str, str]:
        if os.name == "nt":
            return self._loop_windows(state)
        return self._loop_posix(state)

    # ---------- Windows ----------

    def _loop_windows(self, state: _State) -> tuple[str, str]:
        import msvcrt

        while True:
            key = self._windows_key(msvcrt)
            if key is None:
                continue
            result = state.handle(*key)
            if result:
                return result
            # 粘贴或快速输入时把排队中的按键一次性处理完，只重绘一次
            while msvcrt.kbhit():
                key = self._windows_key(msvcrt)
                if key is None:
                    continue
                result = state.handle(*key)
                if result:
                    return result
            state.redraw()

    @staticmethod
    def _windows_key(msvcrt) -> tuple[str, str] | None:
        keys = {
            "H": "up", "P": "down", "K": "left", "M": "right",
            "G": "home", "O": "end", "S": "delete",
        }
        ch = msvcrt.getwch()
        if ch in ("\x00", "\xe0"):
            kind = keys.get(msvcrt.getwch())
            return (kind, "") if kind else None
        if ch == "\r":
            return "enter", ""
        if ch == "\n":  # Ctrl+回车（或 Ctrl-J）：在输入框里换行
            return "newline", ""
        if ch == "\t":
            return "tab", ""
        if ch == "\x1b":
            return "esc", ""
        if ch == "\x03":
            return "interrupt", ""
        if ch == "\x04":
            return "eof", ""
        if ch in ("\x08", "\x7f"):
            return "backspace", ""
        if ch == "\x15":
            return "kill", ""
        if ch == "\x0c":
            return "clear", ""
        if ch == "\x01":
            return "home", ""
        if ch == "\x05":
            return "end", ""
        if ch >= " ":
            # 非 BMP 字符在 Windows 上是代理对，要再读一个码元拼回去
            if "\ud800" <= ch <= "\udbff":
                ch += msvcrt.getwch()
            return "text", ch
        return None

    # ---------- POSIX ----------

    def _loop_posix(self, state: _State) -> tuple[str, str]:
        import select
        import termios
        import tty

        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)
            # 禁用 ICRNL：不把回车（CR）翻译成 LF，
            # 这样 \r = 回车发送、\n = Ctrl+回车换行，两个键才能区分
            attrs = termios.tcgetattr(fd)
            attrs[0] &= ~termios.ICRNL
            termios.tcsetattr(fd, termios.TCSADRAIN, attrs)
            while True:
                kind, data = self._posix_key(fd, select, os)
                result = state.handle(kind, data)
                if result:
                    return result
                state.redraw()
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)

    @staticmethod
    def _posix_key(fd, select, os_mod) -> tuple[str, str]:
        raw = os_mod.read(fd, 1)
        if raw == b"\x1b":
            seq = b""
            while len(seq) < 8 and select.select([fd], [], [], 0.01)[0]:
                seq += os_mod.read(fd, 1)
            mapping = {
                b"[A": "up", b"[B": "down", b"[C": "right", b"[D": "left",
                b"[H": "home", b"[F": "end", b"OH": "home", b"OF": "end",
                b"[3~": "delete", b"[1~": "home", b"[7~": "home",
                b"[4~": "end", b"[8~": "end",
            }
            return mapping.get(seq, "esc"), ""

        if raw == b"\r":
            return "enter", ""
        if raw == b"\n":  # Ctrl+回车（或 Ctrl-J）：在输入框里换行
            return "newline", ""
        if raw == b"\t":
            return "tab", ""
        if raw == b"\x03":
            return "interrupt", ""
        if raw == b"\x04":
            return "eof", ""
        if raw in (b"\x7f", b"\x08"):
            return "backspace", ""
        if raw == b"\x15":
            return "kill", ""
        if raw == b"\x0c":
            return "clear", ""
        if raw == b"\x01":
            return "home", ""
        if raw == b"\x05":
            return "end", ""

        lead = raw[0]
        length = 1
        if lead >= 0xF0:
            length = 4
        elif lead >= 0xE0:
            length = 3
        elif lead >= 0xC0:
            length = 2
        if length > 1:
            raw += os_mod.read(fd, length - 1)
        return "text", raw.decode("utf-8", "replace")
