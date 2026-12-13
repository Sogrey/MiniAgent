"""终端单选菜单（menu.py）：↑↓/回车/Esc/键入序号/自定义 id，与非终端退路。"""
from __future__ import annotations

import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from miniagent.menu import select_from_list


def _events(*pairs):
    return iter(list(pairs))


class MenuLoopTests(unittest.TestCase):
    """注入键事件流驱动真终端循环（渲染走 redirect_stdout 捕获）。"""

    ITEMS = ["天翼AI（星辰 MaaS，推荐）", "DeepSeek", "Ollama（本地）"]
    DETAILS = ["https://api-maas.teleai.com.cn/v1 · Xing4.1-Preview", "https://api.deepseek.com/v1", "本地"]

    def _select(self, events, default=0, items=None, details=None):
        out = io.StringIO()
        with redirect_stdout(out):
            result = select_from_list(
                "选择厂商",
                items or self.ITEMS,
                details or self.DETAILS,
                default=default,
                reader=_events(*events),
            )
        return result, out.getvalue()

    def test_enter_selects_cursor_default(self):
        result, out = self._select([("enter", "")])
        self.assertEqual(result, 0)
        self.assertIn("选择厂商", out)
        self.assertIn("天翼AI", out)

    def test_arrow_down_then_enter(self):
        result, _ = self._select([("down", ""), ("enter", "")])
        self.assertEqual(result, 1)

    def test_arrow_up_wraps_to_last(self):
        result, _ = self._select([("up", ""), ("enter", "")])
        self.assertEqual(result, 2)

    def test_home_end_navigation(self):
        self.assertEqual(self._select([("end", ""), ("home", ""), ("enter", "")])[0], 0)

    def test_typed_digit_selects_index(self):
        result, _ = self._select([("text", "2"), ("enter", "")])
        self.assertEqual(result, 1)

    def test_typed_two_digit_selects_index(self):
        items = [f"m{i}" for i in range(1, 12)]
        result, _ = self._select([("text", "1"), ("text", "1"), ("enter", "")], items=items)
        self.assertEqual(result, 10)

    def test_typed_custom_id_returned_as_text(self):
        result, _ = self._select([("text", "d"), ("text", "s"), ("enter", "")])
        self.assertEqual(result, "ds")

    def test_out_of_range_digit_is_custom_text(self):
        result, _ = self._select([("text", "9"), ("text", "9"), ("enter", "")])
        self.assertEqual(result, "99")

    def test_backspace_edits_buffer(self):
        result, _ = self._select([("text", "1"), ("backspace", ""), ("text", "2"), ("enter", "")])
        self.assertEqual(result, 1)

    def test_esc_cancels_to_none(self):
        result, out = self._select([("esc", "")])
        self.assertIsNone(result)
        self.assertIn("Esc", out)

    def test_interrupt_raises_keyboard_interrupt(self):
        with self.assertRaises(KeyboardInterrupt):
            self._select([("interrupt", "")])

    def test_redraw_moves_cursor_up_between_frames(self):
        _, out = self._select([("down", ""), ("enter", "")])
        self.assertIn("\x1b[", out)  # VT 重绘序列存在（上移 + 清行）
        self.assertIn("▶", out)  # 光标标记

    def test_empty_items_returns_none(self):
        self.assertIsNone(select_from_list("空", [], reader=_events()))


class MenuFallbackTests(unittest.TestCase):
    """非 TTY 退路：打印编号列表后 input() 一行。"""

    def _fallback(self, typed: str, default=0):
        out = io.StringIO()
        with patch("builtins.input", return_value=typed), redirect_stdout(out):
            result = select_from_list("选择厂商", ["A", "B", "C"], ["a-detail", "", ""], default=default)
        return result, out.getvalue()

    def test_empty_input_returns_default(self):
        result, out = self._fallback("")
        self.assertEqual(result, 0)
        self.assertIn("●", out)  # 默认项高亮标记

    def test_digit_input_selects_index(self):
        result, _ = self._fallback("2")
        self.assertEqual(result, 1)

    def test_text_input_returned_as_custom_id(self):
        result, _ = self._fallback("teleai")
        self.assertEqual(result, "teleai")

    def test_eof_cancels(self):
        out = io.StringIO()
        with patch("builtins.input", side_effect=EOFError), redirect_stdout(out):
            result = select_from_list("选择厂商", ["A", "B"])
        self.assertIsNone(result)

    def test_details_printed(self):
        _, out = self._fallback("1")
        self.assertIn("a-detail", out)


class WinEventsTests(unittest.TestCase):
    """Windows 键码映射：0xE0/0x00 前缀方向键 / 回车 / Esc / 退格 / 文本（临时替换 msvcrt）。"""

    class _Done(Exception):
        pass

    def _events(self, keys):
        import sys
        import types

        it = iter(keys)

        def getwch():
            try:
                return next(it)
            except StopIteration:
                raise WinEventsTests._Done from None  # noqa: TRY301 - 控制流而非错误

        fake = types.SimpleNamespace(getwch=getwch)
        real = sys.modules.get("msvcrt")
        sys.modules["msvcrt"] = fake
        try:
            from miniagent.menu import _win_events

            events = []
            try:
                while True:
                    events.append(next(_win_events()))
            except WinEventsTests._Done:
                return events
        finally:
            if real is not None:
                sys.modules["msvcrt"] = real
            else:
                sys.modules.pop("msvcrt", None)

    def test_key_decoding(self):
        cases = [
            (["\xe0", "H"], [("up", "")]),
            (["\xe0", "P"], [("down", "")]),
            (["\xe0", "G"], [("home", "")]),
            (["\xe0", "O"], [("end", "")]),
            (["\r"], [("enter", "")]),
            (["\x1b"], [("esc", "")]),
            (["\x08"], [("backspace", "")]),
            (["\x03"], [("interrupt", "")]),
            (["a"], [("text", "a")]),
        ]
        for keys, expected in cases:
            with self.subTest(keys=keys):
                self.assertEqual(self._events(keys), expected)

    def test_ignored_special_keys_do_not_break_stream(self):
        # 0x00 前缀 + 未映射键位：跳过；随后的回车正常产出
        self.assertEqual(self._events(["\x00", "Z", "\r"]), [("enter", "")])


class InitMenuIntegrationTests(unittest.TestCase):
    """--init 非终端路径经菜单退路仍保持编号输入兼容（既有用例的等价回归）。"""

    def test_init_provider_menu_fallback_number(self):
        import json
        import tempfile
        from pathlib import Path

        from miniagent import cli

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            # 输入序列：厂商 "1"（天翼AI）→ base_url 回车默认 → 模型 回车默认
            with patch("builtins.input", side_effect=["1", "", ""]), \
                 patch("miniagent.cli._prompt_api_key", return_value="sk-x"), \
                 patch("miniagent.cli.fetch_models", return_value=["Xing4.1-Preview"]), \
                 redirect_stdout(io.StringIO()):
                code = cli.init_config(home=home)
            self.assertEqual(code, 0)
            data = json.loads((home / ".mini-agent" / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(data["provider"], "teleai")
            self.assertEqual(data["providers"]["teleai"]["model"], "Xing4.1-Preview")
