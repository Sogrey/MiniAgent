"""终端单选菜单（menu.py）：↑↓/回车/Esc/键入序号/自定义 id，与非终端退路。"""
from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from miniagent.menu import select_from_list
from miniagent import theme


def _events(*pairs):
    return iter(list(pairs))


_UNSET = object()


class MenuLoopTests(unittest.TestCase):
    """注入键事件流驱动真终端循环（渲染走 redirect_stdout 捕获）。"""

    ITEMS = ["天翼AI（星辰 MaaS，推荐）", "DeepSeek", "Ollama（本地）"]
    DETAILS = ["https://api-maas.teleai.com.cn/v1 · Xing4.1-Preview", "https://api.deepseek.com/v1", "本地"]

    def _select(self, events, default=0, items=None, details=_UNSET, selected_suffix=""):
        items = self.ITEMS if items is None else items
        det = self.DETAILS if details is _UNSET else details
        out = io.StringIO()
        with redirect_stdout(out):
            result = select_from_list(
                "选择厂商",
                items,
                det,
                default=default,
                reader=_events(*events),
                selected_suffix=selected_suffix,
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
        self.assertIn("●", out)  # 选中标记
        self.assertIn("○", out)  # 未选中标记

    def test_redraw_cursor_up_not_followed_by_newline(self):
        """重绘漂移回归：上移序列后必须紧跟 \\r 清行，不能被 join 进去跟一个换行。

        真机反馈：每按一次方向键「选择厂商」多一行——上移后被换行压回一行，
        每帧净上移少一行，块整体向下漂移。此用例钉死修复。
        """
        _, out = self._select([("down", ""), ("enter", "")])
        # 3 项 × 2 行 + 提示 + 底部提示 = 8 行
        self.assertIn("\x1b[8A\r\x1b[K", out)
        self.assertNotIn("\x1b[8A\n", out)

    def test_long_lines_truncated_to_terminal_width(self):
        """超宽行截断：折行会让块高超出预期，重绘同样漂移。"""
        from miniagent import theme

        items = ["很长的厂商名" * 20]
        details = ["https://example.com/" + "x" * 150]
        result, out = self._select([("enter", "")], items=items, details=details)
        self.assertEqual(result, 0)
        width = theme.terminal_width()
        for line in out.splitlines():
            self.assertLessEqual(theme.display_width(line), width, f"行超宽会折行漂移: {line[:40]}…")

    def test_selected_suffix_follows_cursor(self):
        """选中尾标（如（设为默认））只出现在光标行，且随 ↑↓ 同步移动（真机反馈）。"""
        result, out = self._select(
            [("down", ""), ("enter", "")],
            items=["deepseek-chat", "deepseek-reasoner", "deepseek-coder"],
            details=None,
            selected_suffix="（设为默认）",
        )
        self.assertEqual(result, 1)
        frames = out.split("\x1b[5A")  # 无详情：3 项 × 1 行 + 标题 + 底部提示 = 5 行
        self.assertIn("●  1. deepseek-chat（设为默认）", frames[0])
        self.assertIn("○  2. deepseek-reasoner", frames[0])
        self.assertIn("●  2. deepseek-reasoner（设为默认）", frames[1])  # 尾标随光标下移
        self.assertIn("○  1. deepseek-chat", frames[1])
        self.assertNotIn("deepseek-chat（设为默认）", frames[1])  # 旧行尾标已摘除

    def test_no_details_one_line_per_item(self):
        """无详情行：每项一行，重绘上移按实际行数算（不再固定 2n+2）。"""
        _, out = self._select([("down", ""), ("enter", "")], details=None)
        self.assertIn("\x1b[5A", out)  # 3 项 × 1 行 + 2
        self.assertNotIn("\x1b[8A", out)  # 不是旧的 2n+2

    def test_empty_items_returns_none(self):
        self.assertIsNone(select_from_list("空", [], reader=_events()))


class ViewportMenuTests(unittest.TestCase):
    """视口滚动菜单（第九轮真机反馈：模型几十个，列表超出屏幕 + 重绘漂移残影）。"""

    MODELS = [f"model-{i:02d}" for i in range(1, 31)]  # 30 项

    def _select(self, events, default=0, max_view=6):
        out = io.StringIO()
        with redirect_stdout(out):
            result = select_from_list(
                "选择默认模型（该 Key 下可用）",
                self.MODELS,
                None,
                default=default,
                reader=_events(*events),
                selected_suffix="（设为默认）",
                max_view=max_view,
            )
        return result, out.getvalue()

    def test_short_list_ignores_viewport(self):
        """列表不超过视口时仍走原整块路径（行为不变，等价 max_view=0）。"""
        out = io.StringIO()
        with redirect_stdout(out):
            result = select_from_list("选", ["a", "b"], None, reader=_events(("enter", "")), max_view=6)
        self.assertEqual(result, 0)
        self.assertNotIn("下面还有", out.getvalue())

    def _plain(self, out: str) -> str:
        return theme.strip_ansi(out.replace("\r\x1b[K", ""))

    def test_viewport_shows_window_and_more_hints(self):
        """首屏：只渲染窗口内项数 + 下面还有 N 项提示。"""
        result, out = self._select([("enter", "")], default=0)
        self.assertEqual(result, 0)
        plain = self._plain(out)
        self.assertIn("●  1. model-01（设为默认）", plain)
        self.assertIn("  6. model-06", plain)
        self.assertNotIn("  7. model-07", plain)  # 窗口外不渲染
        self.assertIn("下面还有 24 项", plain)
        self.assertNotIn("上面还有", plain)  # 顶部还没向上滚

    def test_cursor_scrolls_down_keeps_selection_visible(self):
        """连续向下：光标移出窗口时滚动，选中项始终在渲染行里，上箭头随之出现。"""
        events = [("down", "") for _ in range(9)] + [("enter", "")]
        result, out = self._select(events, default=0)
        self.assertEqual(result, 9)
        frames = out.split("\x1b[10A")  # 标题 + 上下提示占位 + 6 项 + 底部提示 = 10 行，恒定
        self.assertEqual(len(frames) - 1, 9)  # 9 次按键 9 次重绘，上移量从未变化（不漂移）
        later = self._plain(frames[-1])
        self.assertIn("● 10. model-10（设为默认）", later)  # 选中项在窗口内
        self.assertIn("下面还有 20 项", later)
        self.assertIn("上面还有 4 项", later)

    def test_cursor_scrolls_up_from_bottom(self):
        """光标默认在末尾（默认模型不在清单时提到首位场景的反向）：向上滚出窗口顶部时窗口上移。"""
        events = [("up", "") for _ in range(3)] + [("enter", "")]
        result, out = self._select(events, default=29)
        self.assertEqual(result, 26)
        self.assertIn("上面还有", self._plain(out))

    def test_end_home_navigation(self):
        """End 直达末项（滚动到尾部窗口）；Home 回首项（窗口回顶）。"""
        result, out = self._select([("end", ""), ("enter", "")], default=0)
        self.assertEqual(result, 29)
        tail = self._plain(out.split("\x1b[10A")[-1])
        self.assertIn("30. model-30（设为默认）", tail)
        self.assertNotIn("下面还有", tail)  # 已在尾部
        result2, out2 = self._select([("end", ""), ("home", ""), ("enter", "")], default=0)
        self.assertEqual(result2, 0)
        top = self._plain(out2.split("\x1b[10A")[-1])
        self.assertIn("●  1. model-01（设为默认）", top)

    def test_typed_digit_beyond_viewport_selects(self):
        """键入窗口外序号同样可选（序号是全列表的，不受视口影响）。"""
        result, _ = self._select([("text", "2"), ("text", "5"), ("enter", "")], default=0)
        self.assertEqual(result, 24)

    def test_wraps_from_first_to_last(self):
        """首项向上回绕到末项：窗口一次性跳到尾部。"""
        result, out = self._select([("up", ""), ("enter", "")], default=0)
        self.assertEqual(result, 29)
        self.assertIn("上面还有 24 项", self._plain(out))

    def test_constant_frame_rows_prevent_ghosting(self):
        """残影回归：滚动中每帧块行数必须恒定（光标与上下箭头行此消彼长不改变总高）。"""
        events = [("down", "") for _ in range(12)] + [("enter", "")]
        _, out = self._select(events, default=0)
        import re

        ups = [int(m) for m in re.findall(r"\x1b\[(\d+)A", out)]
        self.assertTrue(ups)
        self.assertEqual(len(set(ups)), 1)  # 每帧高度一致，重绘才不漂移不残影
        self.assertEqual(ups[0], 10)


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
            entries = {e["id"]: e for e in data["providers"]}  # 落盘为数组（每条带 id）
            self.assertEqual(entries["teleai"]["model"], "Xing4.1-Preview")


class InitMenuAnnotationTests(unittest.TestCase):
    """真机反馈二连：厂商列表标注已配置与环境变量名；选已配置厂商时说明覆盖语义。"""

    def setUp(self) -> None:
        import tempfile
        from pathlib import Path

        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name).resolve()
        self.path = self.home / ".mini-agent" / "config.json"
        self.path.parent.mkdir(parents=True)
        self.path.write_text(json.dumps({
            "provider": "deepseek",
            "providers": {
                "deepseek": {"base_url": "https://api.deepseek.com/v1", "api_key": "sk-old", "model": "deepseek-chat"},
            },
        }), encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _init(self, inputs, key="sk-new"):
        from miniagent import cli

        out = io.StringIO()
        with patch("builtins.input", side_effect=inputs), \
             patch("miniagent.cli._prompt_api_key", return_value=key), \
             patch("miniagent.cli.fetch_models", return_value=["deepseek-chat", "deepseek-reasoner"]), \
             redirect_stdout(out):
            code = cli.init_config(home=self.home)
        return code, out.getvalue()

    def _file_entries(self) -> dict:
        """读取落盘 providers（数组或对象形式），归一成 {id: block}。"""
        from miniagent.providers import providers_to_map

        data = json.loads(self.path.read_text(encoding="utf-8"))
        return providers_to_map(data.get("providers")), data

    def test_menu_marks_configured_and_env_names(self):
        # 菜单 1（天翼AI，未配置）→ base 回车 → 模型菜单回车
        code, out = self._init(["1", "", ""])
        self.assertEqual(code, 0)
        self.assertIn("【已配置", out)  # deepseek 行有【已配置】标注
        self.assertIn("环境变量 TELEAI_API_KEY", out)  # 菜单详情直接给变量名
        self.assertIn("环境变量 DEEPSEEK_API_KEY", out)

    def test_model_step_lists_available_and_marks_default(self):
        """新厂商：模型步骤列出该 Key 下可用模型，「（设为默认）」标在光标行。"""
        code, out = self._init(["1", "", ""])  # 天翼AI（未配置），拉到模型后回车取默认
        self.assertEqual(code, 0)
        self.assertIn("选择默认模型（该 Key 下可用）", out)
        self.assertIn("（设为默认）", out)
        self.assertIn("/model <ID> 随时切换", out)  # 收尾提示会话内可换模型

    def test_configured_provider_direct_use_verifies_and_keeps_file(self):
        """选已配置厂商 + 直接使用旧配置：验证一次、不改写厂商条目、provider 切过去。"""
        code, out = self._init(["2", "y"])  # 选 2（deepseek，已配置）→ 直接使用（y）
        self.assertEqual(code, 0)
        self.assertIn("验证已有配置", out)  # 验证一次（prompt 文本不进 stdout，只断 print 行）
        self.assertIn("验证通过：「deepseek」配置有效", out)
        self.assertIn("未改动「deepseek」的端点与 Key", out)
        self.assertIn("在项目目录运行 miniagent 即可用该配置开始对话", out)  # 直接用：不进模型选择
        entries, data = self._file_entries()
        self.assertEqual(entries["deepseek"]["api_key"], "sk-old")  # 旧 Key 原样
        self.assertEqual(data["provider"], "deepseek")  # provider 指过去
        # 直接用旧配置：厂商条目内容与旧配置等价（形式可能保持对象，不迁移）
        self.assertEqual(
            {k: entries["deepseek"][k] for k in ("base_url", "api_key", "model")},
            {"base_url": "https://api.deepseek.com/v1", "api_key": "sk-old", "model": "deepseek-chat"},
        )

    def test_configured_provider_reconfigure_walks_full_flow(self):
        """选已配置厂商 + 重新配置：走完整新流程，新值覆盖旧块。"""
        # 菜单 2（deepseek）→ 不直接用 n → base 回车 → Key mock → 模型菜单回车
        code, out = self._init(["2", "n", "", ""], key="sk-fresh")
        self.assertEqual(code, 0)
        self.assertIn("重新配置「deepseek」", out)
        self.assertIn("选择默认模型", out)
        entries, _ = self._file_entries()
        self.assertEqual(entries["deepseek"]["api_key"], "sk-fresh")  # 新 Key 覆盖旧值

    def test_configured_provider_direct_use_bad_key_offers_reconfigure(self):
        """旧 Key 验证不过：提供转重新配置的出口，选 n 干净退出。"""
        from miniagent import cli
        from miniagent.providers import ProviderError

        out = io.StringIO()
        inputs = ["2", "y", "n"]  # 选 deepseek → 直接使用 → 验证失败 → 不重配退出
        with patch("builtins.input", side_effect=inputs), \
             patch("miniagent.cli.fetch_models", side_effect=ProviderError("HTTP 401（鉴权失败，检查 API Key）", code=401)), \
             redirect_stdout(out):
            code = cli.init_config(home=self.home)
        self.assertEqual(code, 1)
        text = out.getvalue()
        self.assertIn("验证失败", text)  # _verify_provider 的失败提示（HTTP 401）
        self.assertIn("未改动，退出", text)  # 选 n 后干净退出，不进入重配流程
        self.assertNotIn("重新配置「deepseek」", text)  # 没走重新配置

    def test_key_prompt_plaintext_and_single_env_var(self):
        """Key 明文回显（不再 getpass），提示只给该厂商唯一环境变量名，不堆三个。"""
        calls = {}

        def fake_input(prompt=""):
            calls["prompt"] = prompt
            return ""

        from miniagent import cli

        with patch("builtins.input", side_effect=fake_input):
            fresh = cli._prompt_api_key(keep="", env_hint="DEEPSEEK_API_KEY")
        self.assertEqual(fresh, "")
        self.assertIn("留空则用环境变量 DEEPSEEK_API_KEY", calls["prompt"])
        self.assertNotIn("MINIAGENT_API_KEY", calls["prompt"])  # 每家厂商一个名字，不混列

        with patch("builtins.input", side_effect=fake_input):
            cli._prompt_api_key(keep="sk-old", env_hint="DEEPSEEK_API_KEY")
        self.assertIn("[sk-old]", calls["prompt"])  # 已存 Key 明文可见，回退语义清楚
        self.assertIn("-", calls["prompt"])

    def test_key_prompt_marks_detected_env_var(self):
        """环境变量已配置时在提示里标出来（反馈：不知道 - 之后环境变量到底有没有）。"""
        calls = {}

        def fake_input(prompt=""):
            calls["prompt"] = prompt
            return ""

        from miniagent import cli

        with patch("builtins.input", side_effect=fake_input):
            cli._prompt_api_key(keep="", env_hint="DEEPSEEK_API_KEY", env_detected=True)
        self.assertIn("已检测到 DEEPSEEK_API_KEY", calls["prompt"])
        with patch("builtins.input", side_effect=fake_input):
            cli._prompt_api_key(keep="", env_hint="DEEPSEEK_API_KEY", env_detected=False)
        self.assertNotIn("已检测到", calls["prompt"])

    def test_key_env_hint_single_name_per_provider(self):
        from miniagent import cli

        self.assertEqual(cli._key_env_hint("teleai"), "TELEAI_API_KEY")
        self.assertEqual(cli._key_env_hint("deepseek"), "DEEPSEEK_API_KEY")
        self.assertEqual(cli._key_env_hint("openai"), "OPENAI_API_KEY")  # 它的专属变量
        self.assertEqual(cli._key_env_hint("my-custom"), "MINIAGENT_API_KEY")  # 自定义兑底

    def test_auth_failure_requires_reentry_not_skip(self):
        """真机反馈：401 必须重新输入 Key，不允许带着坏 Key 跳到选模型一步。"""
        from miniagent import cli
        from miniagent.providers import ProviderError

        out = io.StringIO()
        # 选2（deepseek 已配置）→重新配置→base 回车→坏 Key→重输好 Key→模型默认
        inputs = ["2", "n", "", "sk-bad", "sk-good", ""]
        with patch("builtins.input", side_effect=inputs), \
             patch("miniagent.cli.fetch_models", side_effect=[
                 ProviderError("HTTP 401 Authorization Required（鉴权失败，检查 API Key）", code=401),
                 ["deepseek-chat", "deepseek-reasoner"],
             ]), \
             redirect_stdout(out):
            # _prompt_api_key 走真实实现（连 input 一起被序列化驱动），保留明文提示可测
            code = cli.init_config(home=self.home)
        self.assertEqual(code, 0)
        text = out.getvalue()
        self.assertIn("鉴权失败（HTTP 401）", text)
        self.assertIn("请重新输入", text)
        self.assertIn("验证通过", text)  # 第二次 Key 通过后才进入模型列表
        data = json.loads(self.path.read_text(encoding="utf-8"))
        entries = {e["id"]: e for e in data["providers"]}
        self.assertEqual(entries["deepseek"]["api_key"], "sk-good")  # 坏 Key 没被写盘

    def test_non_auth_failure_still_allows_proceed(self):
        """网络类失败不卡死：跳过验证走预设建议（与鉴权失败区分开）。"""
        from miniagent import cli
        from miniagent.providers import ProviderError

        out = io.StringIO()
        # 选1（天翼AI 未配置）→base 回车→Key 留空→模型默认（网络失败不卡死）
        inputs = ["1", "", "", ""]
        with patch("builtins.input", side_effect=inputs), \
             patch("miniagent.cli._prompt_api_key", return_value=""), \
             patch("miniagent.cli.fetch_models", side_effect=ProviderError("连接失败：refused", code=None)), \
             redirect_stdout(out):
            code = cli.init_config(home=self.home)
        self.assertEqual(code, 0)
        text = out.getvalue()
        self.assertIn("拉取失败", text)
        self.assertIn("预设建议", text)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        entries = {e["id"]: e for e in data["providers"]}
        self.assertIn("teleai", entries)  # 新配了天翼AI
        self.assertIn("deepseek", entries)  # 旧厂商保留
        self.assertEqual(data["provider"], "teleai")
        self.assertEqual(entries["teleai"]["model"], "Xing4.1-Preview")  # 模型菜单回到默认项（设为默认）
