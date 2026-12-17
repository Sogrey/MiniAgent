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
from collections import deque

from . import theme

HINT_PREFIX = "  "


class Completer:
    """补全接口：给当前整行与光标位置，返回 (候选列表, 替换起点)。"""

    def complete(self, text: str, cursor: int) -> tuple[list[tuple[str, str]], int]:
        return [], cursor


class _WindowsKeyReader:
    """用 ReadConsoleInputW 读取原始按键事件。

    为什么不用 msvcrt.getwch：它只返回字符，而终端常把 Ctrl+Enter 也翻译成 '\\r'，
    "回车发送 / Ctrl+回车换行"就分不出来。原始事件里有 VK_RETURN + Ctrl 修饰键
    状态，与字符无关，才靠得住。拿不到控制台（管道、SSH 等）时返回 available=False，
    由调用方回退 msvcrt。
    """

    VK_END, VK_HOME, VK_LEFT, VK_UP, VK_RIGHT, VK_DOWN, VK_DELETE = (
        0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2E,
    )
    VK_RETURN = 0x0D
    CTRL = 0x0004 | 0x0008  # RIGHT_CTRL_PRESSED | LEFT_CTRL_PRESSED
    SHIFT = 0x0010

    def __init__(self) -> None:
        import ctypes
        import ctypes.wintypes as wintypes

        self._ctypes = ctypes
        self._wintypes = wintypes
        self._handles = {}

        class KEY_EVENT_RECORD(ctypes.Structure):
            _fields_ = [
                ("bKeyDown", wintypes.BOOL),
                ("wRepeatCount", wintypes.WORD),
                ("wVirtualKeyCode", wintypes.WORD),
                ("wVirtualScanCode", wintypes.WORD),
                ("uChar", wintypes.WCHAR),
                ("dwControlKeyState", wintypes.DWORD),
            ]

        class INPUT_RECORD(ctypes.Structure):
            _fields_ = [("EventType", wintypes.WORD), ("Event", KEY_EVENT_RECORD)]

        self._record_type = INPUT_RECORD
        self._kernel32 = ctypes.windll.kernel32
        self._handle = self._kernel32.GetStdHandle(-10)  # STD_INPUT_HANDLE
        self._pending: deque = deque()

    def available(self) -> bool:
        """stdin 是真实控制台才能读键事件，否则回退 msvcrt。"""
        if not self._handle or self._handle in (-1, self._ctypes.c_void_p(-1).value):
            return False
        mode = self._wintypes.DWORD(0)
        return bool(self._kernel32.GetConsoleMode(self._handle, self._ctypes.byref(mode)))

    def _fill(self) -> None:
        batch = (self._record_type * 64)()
        count = self._wintypes.DWORD(0)
        ok = self._kernel32.ReadConsoleInputW(
            self._handle, batch, 64, self._ctypes.byref(count)
        )
        if not ok:
            raise OSError("ReadConsoleInputW 调用失败")
        for i in range(count.value):
            record = batch[i]
            if record.EventType != 0x0001:  # 只关心 KEY_EVENT
                continue
            if record.Event.bKeyDown:
                self._pending.append(record.Event)

    def next_event(self):
        """阻塞取下一个按键按下事件。"""
        while not self._pending:
            self._fill()
        return self._pending.popleft()


class _State:
    """一次 read() 的可变状态。渲染与按键逻辑都在这里，便于离线测试。"""

    def __init__(self, prompt: str, prompt_plain: str, completer: Completer | None,
                 history: list[str], write, cols: int, hint: str = "", hint_right: str = "") -> None:
        self.completer = completer
        self.history = history
        self.write = write
        self.cols = max(30, cols)
        self.hint = hint
        self.hint_right = hint_right.strip()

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
        # 上一帧渲染高度（redraw/erase 有界擦除用，绝不波及下方状态栏）
        self.last_height = 0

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
        if with_hint and (self.hint or self.hint_right):
            lines.append(self._hint_line())

        cursor_row, cursor_col = positions[min(self.cursor, len(positions) - 1)]
        return lines, 1 + cursor_row, 6 + cursor_col

    def _hint_line(self) -> str:
        """提示行：左操作提示 + 右工作区路径，右端贴齐输入框宽度。

        空间分配：路径封顶（半行且给提示语至少留 14 列），超长中间省略；
        提示语拿剩余宽度，不够就尾截断（样板文字让位于路径信息）。
        """
        total_w = self.box_w - 2  # 提示行最大宽度（含 2 列前缀）
        budget = total_w - 3  # 中缝 1 列：左 + 右共享
        right = self.hint_right
        rw = 0
        if right:
            cap = max(8, min(budget - 14, max(24, total_w // 2)))
            right = theme.shorten(right, cap)
            rw = theme.display_width(right)
        left_room = max(0, budget - rw) if right else total_w - 2
        left = theme.truncate(self.hint, left_room) if self.hint else ""
        line = HINT_PREFIX + theme.sgr(theme.GREY, left)
        if right:
            pad = max(1, total_w - 2 - theme.display_width(left) - rw)
            line += " " * pad + theme.sgr(theme.GREY, right)
        return line

    def redraw(self, with_hint: bool = True) -> None:
        lines, crow, ccol = self._render(with_hint)
        menu_count = len(self.menu) if self.menu else 0
        parts: list[str] = []
        if self.cursor_row:
            parts.append(f"\x1b[{self.cursor_row}A")
        parts.append("\r")
        # 有界擦除（v0.6.12）：只清上一帧自己的高度，不用 \x1b[J——
        # 那会波及下方固定状态栏，每次按键都重绘还会在部分终端面板产生叠印残影
        if self.last_height:
            for _ in range(self.last_height):
                parts.append("\x1b[2K\x1b[1B")
            parts.append(f"\x1b[{self.last_height}A\r")
        parts.append(lines[0])
        for line in lines[1:]:
            parts.append("\n" + line)

        last = len(lines) - 1
        if self.menu:
            for i, (value, desc) in enumerate(self.menu):
                label = theme.truncate(f"{value.strip()}  {desc}", self.box_w - 8)
                style = theme.REVERSE if i == self.menu_idx else theme.GREY
                parts.append("\n" + "  " + theme.sgr(style, " " + label + " "))
            last += menu_count

        up = last - crow
        if up:
            parts.append(f"\x1b[{up}A")
        parts.append("\r")
        if ccol:
            parts.append(f"\x1b[{ccol}C")

        self.cursor_row = crow
        self.last_height = len(lines) + menu_count
        self.write("".join(parts))

    # ---------- 擦除 / 冻结 ----------

    def erase(self) -> None:
        parts: list[str] = []
        if self.cursor_row:
            parts.append(f"\x1b[{self.cursor_row}A")
        parts.append("\r")
        if self.last_height:
            for _ in range(self.last_height):
                parts.append("\x1b[2K\x1b[1B")
            parts.append(f"\x1b[{self.last_height}A\r")
        self.write("".join(parts))
        self.cursor_row = 0
        self.last_height = 0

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

    def _complete(self, auto: bool = False) -> None:
        """补全。auto=True 来自输入 / 后的自动触发：只弹菜单不打字。

        自动模式只看命令区（光标在首个空格前的 / 前缀里），避免打到参数区
        时菜单闪跳；与 Tab 手动补全同一菜单，↑↓ 选择、Enter 采纳、Esc 关闭、
        继续输入即过滤。
        """
        if not self.completer:
            return
        matches, start = self.completer.complete(self.buf, self.cursor)
        if not matches:
            self._close_menu()
            return
        if len(matches) == 1 and not auto:
            self.menu_start = start
            self._replace(start, matches[0][0])
            self._close_menu()
            return

        if not auto:
            common = os.path.commonprefix([m[0] for m in matches])
            if len(common) > self.cursor - start:
                self._replace(start, common)
        self.menu = matches
        self.menu_start = start
        self.menu_idx = 0

    def _auto_menu(self) -> None:
        """输入命令区时自动弹命令菜单（免 Tab）。不在命令区或不想弹就关闭。"""
        head = self.buf[: self.cursor]
        if head.startswith("/") and " " not in head and self.cursor == len(self.buf):
            self._complete(auto=True)
        else:
            self._close_menu()

    # ---------- 按键 ----------

    def handle(self, kind: str, data: str = "") -> tuple[str, str] | None:
        """返回 None 表示继续编辑；返回 ("submit"/"eof"/"interrupt", 文本)。"""
        if kind == "text":
            self._close_menu()
            self.insert(data)
            if data.strip() and data[:1] not in ("\n", "\t"):
                self._auto_menu()  # 输入命令区时自动弹菜单（免 Tab）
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
            self._auto_menu()  # 删字符同样更新过滤（含删到只剩 / 重新列全部）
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
        # 输出钩子（可选）：固定状态栏模式下，editor 的 \x1b[J / \x1b[2J 会擦掉底部
        # 状态栏，cli 挂钩子在每次写入后按需重绘
        self.write_hook = None
        # 上一轮没有任何新输出（如空回车）时置 True：跳过分隔换行，输入框原地重绘，
        # 否则每按一次回车框就下移一行、逐步覆盖下方内容（真机 2026-12-16）
        self.skip_leading_newline = False

    def _emit(self, text: str) -> None:
        # 钩子是附加行为不是替代：状态栏重绘不能吞掉 editor 自身的绘制输出
        # （v0.6.12 真机踩坑：hook 里只重绘状态栏，输入框整个消失）
        if self.write_hook is not None:
            self.write_hook(text)
        self._write(text)

    # ---------- 对外 ----------

    def read(self, hint: str = "", plain_prompt: str = "你 ❯ ", hint_right: str = "") -> str | None:
        """读一条消息。回车发送，Ctrl+回车换行。返回 None 表示 EOF（Ctrl-D）。

        hint_right：提示行右侧附加文本（当前工作区路径），过长自动中间省略。
        """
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
            write=self._emit,
            cols=theme.terminal_width(cap=200),
            hint=hint,
            hint_right=hint_right,
        )
        if not self.skip_leading_newline:
            self._emit("\n")  # 与上一段输出隔一行；只写一次，重绘不再重复
        self.skip_leading_newline = False
        state.redraw()

        result = self._loop(state)
        kind, line = result

        if kind == "submit":
            if not line.strip():
                state.erase()
                return ""
            state.redraw(with_hint=False)  # 输入框原地冻结成用户消息卡片
            self._emit("\n\n")  # 卡片与后续输出之间留一行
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
        # 优先原始键事件：只有它能区分 Ctrl+回车 与 回车
        reader = self._make_key_reader()
        if reader is not None:
            return self._loop_windows_events(state, reader)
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
    def _make_key_reader():
        try:
            reader = _WindowsKeyReader()
            return reader if reader.available() else None
        except Exception:  # noqa: BLE001 - 拿不到控制台就回退 msvcrt
            return None

    def _loop_windows_events(self, state: _State, reader) -> tuple[str, str]:
        while True:
            key = self._translate_key_event(reader)
            if key is None:
                continue
            result = state.handle(*key)
            if result:
                return result
            reader_pending = len(reader._pending) if hasattr(reader, "_pending") else 0
            while reader_pending:
                key = self._translate_key_event(reader)
                reader_pending -= 1
                if key is None:
                    continue
                result = state.handle(*key)
                if result:
                    return result
            state.redraw()

    @staticmethod
    def _translate_key_event(reader) -> tuple[str, str] | None:
        """把一个原始键事件翻译成 (kind, data)。事件回车/修饰键状态判断换行。"""
        event = reader.next_event()
        ctrl = bool(event.dwControlKeyState & _WindowsKeyReader.CTRL)
        shift = bool(event.dwControlKeyState & _WindowsKeyReader.SHIFT)
        vk = event.wVirtualKeyCode
        ch = event.uChar or ""

        if vk == _WindowsKeyReader.VK_RETURN:
            # 与终端字符翻译无关：Ctrl/Shift 按住就是换行，否则发送
            return ("newline" if (ctrl or shift) else "enter"), ""
        vk_map = {
            _WindowsKeyReader.VK_HOME: "home",
            _WindowsKeyReader.VK_END: "end",
            _WindowsKeyReader.VK_LEFT: "left",
            _WindowsKeyReader.VK_RIGHT: "right",
            _WindowsKeyReader.VK_UP: "up",
            _WindowsKeyReader.VK_DOWN: "down",
            _WindowsKeyReader.VK_DELETE: "delete",
        }
        if vk in vk_map:
            return vk_map[vk], ""
        if not ch:
            return None  # 纯修饰键等无字符事件

        control_chars = {
            "\x03": "interrupt", "\x04": "eof", "\x08": "backspace",
            "\t": "tab", "\x1b": "esc", "\x15": "kill",
            "\x0c": "clear", "\x01": "home", "\x05": "end",
        }
        if ch in control_chars:
            return control_chars[ch], ""
        if ch >= " ":
            # 非 BMP 字符是两个代理对事件，补读低代理拼回去
            if "\ud800" <= ch <= "\udbff":
                low = reader.next_event()
                ch += low.uChar or ""
            return "text", ch
        return None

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
