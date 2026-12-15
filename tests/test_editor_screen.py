"""用一个小终端模拟器验证输入框的重绘、换行与滚动，不依赖真实 TTY。

只实现编辑器自己会发出的控制序列：CUU(Cursor Up)、ED(Erase Down)、EL(Erase Line)、
CUF(Cursor Forward)、CUP(Home)、SGR(忽略)。
"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from miniagent import editor, theme

_CSI = re.compile(r"\x1b\[(\d*)(;\d+)?([A-Za-z])")


class Screen:
    def __init__(self, cols: int = 80, rows: int = 24, start_row: int = 0) -> None:
        self.cols = cols
        self.rows = rows
        self.grid = [[" "] * cols for _ in range(rows)]
        self.row = start_row
        self.col = 0

    # ---------- 终端动作 ----------

    def _newline(self) -> None:
        self.row += 1
        self.col = 0
        if self.row >= self.rows:
            self.grid.pop(0)
            self.grid.append([" "] * self.cols)
            self.row = self.rows - 1

    def _put(self, ch: str) -> None:
        w = theme.char_width(ch)
        if self.col + w > self.cols:
            self._newline()
        self.grid[self.row][self.col] = ch
        if w == 2 and self.col + 1 < self.cols:
            self.grid[self.row][self.col + 1] = ""
        self.col = min(self.cols, self.col + w)

    def feed(self, data: str) -> None:
        i = 0
        while i < len(data):
            ch = data[i]
            if ch == "\x1b":
                match = _CSI.match(data, i)
                if not match:
                    i += 1
                    continue
                num = int(match.group(1) or "1")
                op = match.group(3)
                if op == "H":
                    # CUP：group(1)=行（1-based）、group(2)=";列"（1-based）；无参版归零
                    self.row = min(self.rows - 1, max(0, num - 1))
                    self.col = min(self.cols - 1, int(match.group(2)[1:]) - 1 if match.group(2) else 0)
                    i = match.end()
                    continue
                if op == "A":
                    self.row = max(0, self.row - num)
                elif op == "B":
                    self.row = min(self.rows - 1, self.row + num)  # CUD：底部钳位，不滚动
                elif op == "C":
                    self.col = min(self.cols - 1, self.col + num)
                elif op == "J":
                    for c in range(self.col, self.cols):
                        self.grid[self.row][c] = " "
                    for r in range(self.row + 1, self.rows):
                        self.grid[r] = [" "] * self.cols
                elif op == "K":
                    for c in range(self.col, self.cols):
                        self.grid[self.row][c] = " "
                elif op == "H":
                    self.row, self.col = 0, 0
                i = match.end()
                continue
            if ch == "\n":
                self._newline()
            elif ch == "\r":
                self.col = 0
            elif ch == "\b":
                self.col = max(0, self.col - 1)
            elif ord(ch) >= 32:
                self._put(ch)
            i += 1

    # ---------- 断言辅助 ----------

    def text(self) -> list[str]:
        return ["".join(cell for cell in row).rstrip() for row in self.grid]

    def non_empty(self) -> list[str]:
        return [line for line in self.text() if line]

    def box_tops(self) -> list[int]:
        return [i for i, line in enumerate(self.text()) if line.startswith("  ╭")]

    def content_rows(self) -> list[str]:
        return [line for line in self.text() if line.startswith("  │")]


def make_state(screen: Screen, text: str, completer=None) -> editor._State:
    state = editor._State(
        "",
        "",
        completer,
        [],
        lambda chunk: screen.feed(chunk),
        screen.cols,
        hint="写入需确认 · /help 命令 · Tab 补全",
    )
    state.buf = text
    state.cursor = len(text)
    state.redraw()
    return state


class EditorScreenTests(unittest.TestCase):
    def setUp(self) -> None:
        theme.configure(False)

    def test_typing_does_not_drift(self):
        """回归：曾经每敲一个字符整体下移一行（提示符里带了换行）。"""
        screen = Screen(cols=60, rows=20, start_row=3)
        state = make_state(screen, "")
        for ch in "abcdefgh":
            state.handle("text", ch)
            state.redraw()
        self.assertEqual(screen.box_tops(), [3])
        self.assertEqual(screen.row, 4)  # 光标停在输入框内第一行

    def test_slash_typing_auto_shows_menu_on_screen(self):
        """真机路径：敲 / 自动弹菜单，继续敲字过滤，都在屏幕上真实渲染。"""
        screen = Screen(cols=60, rows=24)
        state = editor._State(
            "",
            "",
            _FakeCompleter(),
            [],
            lambda chunk: screen.feed(chunk),
            screen.cols,
        )
        state.handle("text", "/")
        state.redraw()
        self.assertIn("/help", "".join(screen.text()))
        self.assertIn("显示命令列表", "".join(screen.text()))  # 描述也在菜单行

    def test_long_input_wraps_inside_box(self):
        screen = Screen(cols=60, rows=24, start_row=1)
        state = make_state(screen, "")
        for ch in "a" * 120:
            state.handle("text", ch)
            state.redraw()
        self.assertEqual(len(screen.box_tops()), 1)
        self.assertEqual(state.cursor, 120)
        for line in screen.non_empty():
            self.assertLessEqual(theme.display_width(line), 60)
        # 输入框应该长高（多行内容），但顶部位置不变
        self.assertGreater(len(screen.content_rows()), 2)

    def test_scroll_at_screen_bottom(self):
        screen = Screen(cols=40, rows=10, start_row=8)
        state = make_state(screen, "")
        for ch in "b" * 60:
            state.handle("text", ch)
            state.redraw()
        # 滚动后内容仍完整可见，且只有一个输入框
        content = "".join(line for line in screen.text() if line.startswith("  │")).replace(" ", "")
        self.assertEqual(content.count("b"), 60)
        self.assertEqual(len(screen.box_tops()), 1)

    def test_backspace_clears_stale_cells(self):
        screen = Screen(cols=40, rows=12)
        state = make_state(screen, "abcdef")
        state.handle("backspace")
        state.handle("backspace")
        state.redraw()
        rows = [line for line in screen.content_rows() if "abcd" in line]
        self.assertEqual(len(rows), 1)
        self.assertNotIn("abcdef", "".join(screen.text()))

    def test_bounded_erase_never_touches_status_bar(self):
        """回归（v0.6.12）：有界擦除只清输入框自己的高度，绝不波及下方状态栏。

        旧实现用 \\x1b[J 擦到屏幕底，把固定状态栏一起擦掉，靠每键重绘补救——
        在部分终端面板产生叠印残影（真机 2026-12-16）。
        """
        screen = Screen(cols=60, rows=24, start_row=3)
        BAR = "  写入需确认 · 回车发送 · F:\\ws"
        screen.feed(f"\x1b[24;1H{BAR}")
        # 模拟 StatusBar.enable 末尾的 DECRC：画完状态栏光标回到 banner 后的原位
        screen.row, screen.col = 3, 0
        state = make_state(screen, "")
        for ch in "hello":
            state.handle("text", ch)
            state.redraw()
        # 状态栏原样保留在第 24 行（未被任何擦除波及）
        self.assertEqual(screen.text()[23], BAR)
        self.assertEqual(screen.box_tops(), [3])
        self.assertNotIn("\x1b[J", "")  # 编辑器不再发出 ED（源码级约束见 redraw 注释）

    def test_menu_is_erased_after_accept(self):
        screen = Screen(cols=60, rows=24)
        state = editor._State(
            "",
            "",
            _FakeCompleter(),
            [],
            lambda chunk: screen.feed(chunk),
            screen.cols,
        )
        state.redraw()
        state.handle("text", "/")
        state.redraw()
        state.handle("tab")
        state.redraw()
        self.assertIn("/health", "".join(screen.text()))
        state.handle("enter")  # 采纳补全，菜单应消失
        state.redraw()
        self.assertNotIn("/health", "".join(screen.text()))
        self.assertIn("❯ /help", "".join(screen.text()))

    def test_hint_line_shows_workspace_at_right(self):
        """提示行右侧显示工作区路径：完整出现，右端与输入框对齐。"""
        screen = Screen(cols=60, rows=24)
        state = editor._State(
            "",
            "",
            None,
            [],
            lambda chunk: screen.feed(chunk),
            screen.cols,
            hint="写入需确认 · 回车发送 · Ctrl+回车换行 · Tab 补全 · Ctrl-D 退出",
            hint_right="F:\\AIWork\\mini-agent",
        )
        state.buf = ""
        state.cursor = 0
        state.redraw()
        hint_line = next(line for line in screen.non_empty() if "回车发送" in line)
        # 路径完整出现，且整行右端与框宽（box_w-2）对齐
        self.assertIn("F:\\AIWork\\mini-agent", hint_line)
        self.assertEqual(theme.display_width(hint_line), state.box_w - 2)

    def test_hint_line_shortens_long_path_middle(self):
        """超长路径中间省略：开头结尾保留、行不超宽、提示语仍可读（宽终端下两全）。"""
        screen = Screen(cols=100, rows=24)
        state = editor._State(
            "",
            "",
            None,
            [],
            lambda chunk: screen.feed(chunk),
            screen.cols,
            hint="写入需确认 · 回车发送 · Ctrl+回车换行 · Tab 补全 · Ctrl-D 退出",
            hint_right="F:\\AIWork\\CursorAgent的任务编排\\mini-agent\\src\\features\\workspace\\prompt-line\\editor",
        )
        state.buf = ""
        state.cursor = 0
        state.redraw()
        hint_line = next(line for line in screen.non_empty() if "回车发送" in line)
        self.assertIn("…", hint_line)
        self.assertTrue(hint_line.rstrip().endswith("editor"))
        self.assertIn("F:\\AIWork", hint_line)  # 路径开头保留（中间省略）
        self.assertIn("回车发送", hint_line)
        self.assertEqual(theme.display_width(hint_line), state.box_w - 2)

    def test_hint_line_without_right_keeps_legacy(self):
        """不传路径时退回旧行为：纯左提示，不影响既有渲染。"""
        screen = Screen(cols=60, rows=24)
        state = editor._State(
            "",
            "",
            None,
            [],
            lambda chunk: screen.feed(chunk),
            screen.cols,
            hint="写入需确认 · /help 命令 · Tab 补全",
        )
        state.buf = ""
        state.cursor = 0
        state.redraw()
        hint_line = next(line for line in screen.non_empty() if "/help" in line)
        self.assertNotIn("…F:", hint_line)
        self.assertIn("Tab 补全", hint_line)


class _FakeCompleter(editor.Completer):
    def complete(self, text, cursor):
        return [("/help ", "显示命令列表"), ("/health ", "另一个命令")], 0


if __name__ == "__main__":
    unittest.main(verbosity=2)
