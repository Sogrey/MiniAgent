from __future__ import annotations

import io
import os
import sys
import time
import unittest
import unittest.mock
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agmind import commands, editor, highlight, markdown, theme
from agmind.tui import Console, DIFF_MAX_LINES


class HighlightTests(unittest.TestCase):
    def test_python_keyword_string_comment(self):
        tokens = highlight.highlight_line("def f(x):  # 注释", "python")
        styles = {text: style for text, style in tokens}
        self.assertEqual(styles.get("def"), theme.MAGENTA)
        self.assertTrue(any(style == theme.GREY and "注释" in text for text, style in tokens))
        self.assertTrue(any(style == theme.CYAN and text == "f" for text, style in tokens))

    def test_keyword_inside_string_is_not_recolored(self):
        tokens = highlight.highlight_line('msg = "def class"', "python")
        hits = [(text, style) for text, style in tokens if "def" in text]
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0][1], theme.GREEN)

    def test_unknown_language_is_plain(self):
        self.assertEqual(highlight.highlight_line("SELECT * FROM t", "sql"), [("SELECT * FROM t", ())])

    def test_json_key_and_value(self):
        tokens = highlight.highlight_line('"model": "qwen", "n": 3', "json")
        styles = {text: style for text, style in tokens}
        self.assertEqual(styles.get('"model"'), theme.CYAN)
        self.assertEqual(styles.get('"qwen"'), theme.GREEN)
        self.assertEqual(styles.get("3"), theme.YELLOW)

    def test_diff_line_styles(self):
        """unified diff 行级语义着色：+绿 / -红 / @@青 / 文件头加粗 / 元信息灰 / 上下文原色。"""
        cases = [
            ("+ added line", theme.GREEN),
            ("- removed line", theme.RED),
            ("@@ -1,2 +1,3 @@", theme.CYAN),
            ("--- a/src/x.py", theme.BOLD + theme.RED),
            ("+++ b/src/x.py", theme.BOLD + theme.GREEN),
            ("diff --git a/x b/y", theme.GREY),
            ("index 1a2b3c..4d5e6f 100644", theme.GREY),
            ("\\ No newline at end of file", theme.GREY),
        ]
        for line, style in cases:
            tokens = highlight.highlight_line(line, "diff")
            matches = [s for t, s in tokens if t == line]
            self.assertEqual(matches, [style], line)
        # 上下文行不着色
        self.assertEqual(
            highlight.highlight_line("    context = 1", "diff"),
            [("    context = 1", ())],
        )

    def test_diff_family_aliases(self):
        self.assertTrue(highlight.supports("diff"))
        self.assertTrue(highlight.supports("patch"))
        self.assertEqual(highlight.family("udiff"), "diff")
        self.assertFalse(highlight.supports("sql"))


class ConsoleTests(unittest.TestCase):
    def setUp(self) -> None:
        theme.configure(False)

    def _render(self, verbose: bool, tty: bool = False) -> str:
        buffer = io.StringIO()
        console = Console(color=False, footer=False)
        console.set_think_verbose(verbose)
        console._tty = tty
        with redirect_stdout(buffer):
            console.reasoning("先看看文件")
            console.reasoning("，再改。")
            console.text("答案在这里。")
            console.text_end()
        return buffer.getvalue()

    def test_reasoning_collapses_to_one_line(self):
        out = self._render(verbose=False)
        self.assertIn("✻ 思考", out)
        self.assertIn("答案在这里", out)
        self.assertNotIn("先看看文件", out)

        # 思考摘要与回答正文之间必须空一行（TTY 路径）
        lines = self._render(verbose=False, tty=True).splitlines()
        idx = next(i for i, line in enumerate(lines) if "✻ 思考" in line)
        self.assertEqual(lines[idx + 1], "")
        self.assertIn("答案在这里", lines[idx + 2])

    def test_verbose_reasoning_is_shown(self):
        out = self._render(verbose=True)
        self.assertIn("先看看文件", out)
        self.assertIn("答案在这里", out)

    def test_reasoning_shown_by_default(self):
        """默认构造：思考正文浅灰直接显示，收尾带摘要行。"""
        buffer = io.StringIO()
        console = Console(color=False, footer=False)  # 不 set，默认就直显
        self.assertTrue(console.think_verbose)
        with redirect_stdout(buffer):
            console.reasoning("先检查一下文件内容。")
            console.text("答案。")
            console.text_end()
        out = buffer.getvalue()
        self.assertIn("先检查一下文件内容", out)
        self.assertIn("✻ 思考", out)   # 收尾摘要行
        self.assertIn("答案。", out)

    def test_silent_mode_hides_reasoning_body(self):
        """/think off 静默：只有摘要行，没有正文。"""
        buffer = io.StringIO()
        console = Console(color=False, footer=False)
        console.set_think_verbose(False)
        with redirect_stdout(buffer):
            console.reasoning("这段思考不应出现")
            console.text("答案。")
            console.text_end()
        out = buffer.getvalue()
        self.assertNotIn("这段思考不应出现", out)
        self.assertIn("✻ 思考", out)
        self.assertIn("答案。", out)

    def test_long_reasoning_truncated_with_hint(self):
        """超长思考截断提示，避免刷屏。"""
        buffer = io.StringIO()
        console = Console(color=False, footer=False)
        with redirect_stdout(buffer):
            console.reasoning("字" * 2_500)
            console.text_end()
        out = buffer.getvalue()
        self.assertIn("思考过长，后续省略", out)
        self.assertIn("✻ 思考", out)
        self.assertIn("2500 字", out)  # 摘要行记原始长度

    def _run_tools(self, events) -> str:
        """events: [(call_name, desc), (result_ok, summary), ...] 流式回放。

        回放结束统一 text_end()（相当于模型开始说话），触发缓冲 flush。
        """
        buffer = io.StringIO()
        console = Console(color=False, footer=False)
        with redirect_stdout(buffer):
            for event in events:
                if isinstance(event[0], str):
                    console.tool_call(event[0], event[1])
                else:
                    console.tool_result(event[0], event[1])
            console.text_end()
        return buffer.getvalue()

    def test_single_tool_keeps_two_line_style(self):
        out = self._run_tools([
            ("read_file", "read_file  a.py"),
            (True, "共 10 行，显示 1-10"),
        ])
        lines = [l for l in out.splitlines() if l.strip()]
        self.assertIn("● Read", lines[0])
        self.assertTrue(lines[1].strip().startswith("└"), lines[1])
        self.assertNotIn("× ", out)  # 单次不打计数

    def test_repeated_tools_merge_into_tree(self):
        """连续同工具调用合并为树形：一个头 + ├/└ 分支。"""
        out = self._run_tools([
            ("read_file", "read_file  a.py"), (True, "共 10 行，显示 1-10"),
            ("read_file", "read_file  b.py"), (True, "共 20 行，显示 1-20"),
            ("read_file", "read_file  c.py"), (True, "共 30 行，显示 1-30"),
        ])

        self.assertIn("× 3", out)                       # 计数
        self.assertEqual(out.count("● Read"), 1)        # 只有一个头
        self.assertIn("├", out)                         # 树形分支
        self.assertIn("└", out)                         # 收尾分支
        self.assertIn("共 30 行", out)                   # 每条结果仍在
        lines = [l for l in out.splitlines() if "共" in l]
        self.assertEqual(len(lines), 3)

    def test_different_tool_breaks_the_batch(self):
        """换工具立即切块：Read 一块、Bash 一块，不串树。"""
        buffer = io.StringIO()
        console = Console(color=False, footer=False)
        with redirect_stdout(buffer):
            console.tool_call("read_file", "read_file  a.py")
            console.tool_result(True, "共 10 行")
            console.tool_call("run_shell", "run_shell  pytest")
            console.tool_result(True, "3 passed")
            console.text_end()
        out = buffer.getvalue()
        self.assertEqual(out.count("● Read"), 1)
        self.assertEqual(out.count("● Bash"), 1)
        self.assertIn("3 passed", out)

    def test_parallel_results_backfill_in_order(self):
        """并行调用（全部 tool_call 先到、结果后到）按 FIFO 对号入座。

        真机踩坑：之前只回填末条待定项，前几次调用的记录只剩一个勾，
        参数与结果全部丢失。
        """
        out = self._run_tools([
            ("web_fetch", "web_fetch  https://a"),
            ("web_fetch", "web_fetch  https://b"),
            ("web_fetch", "web_fetch  https://c"),
            (True, "r-a"),
            (True, "r-b"),
            (True, "r-c"),
        ])
        self.assertIn("× 3", out)
        branches = [l for l in out.splitlines() if l.strip().startswith(("├", "└"))]
        self.assertEqual(len(branches), 3, out)
        self.assertIn("r-a", branches[0])
        self.assertIn("r-b", branches[1])
        self.assertIn("r-c", branches[2])

    def _run_tools_with_diffs(self, events) -> str:
        """events: [(call_name, desc), (result_ok, summary), (DIFF, text), ...]；
        结果与 diff 交错回放（loop 的真实顺序），text_end 触发 flush。"""
        buffer = io.StringIO()
        console = Console(color=False, footer=False)
        with redirect_stdout(buffer):
            for event in events:
                if event[0] == "DIFF":
                    console.tool_diff(event[1])
                elif isinstance(event[0], str):
                    console.tool_call(event[0], event[1])
                else:
                    console.tool_result(event[0], event[1])
            console.text_end()
        return buffer.getvalue()

    SAMPLE_DIFF = "--- a/x.py\n+++ b/x.py\n@@ -1,2 +1,2 @@\n-old line\n+new line"

    def test_tool_diff_renders_under_tree_node(self):
        """单次 edit：彩色 diff 块跟在树节点之后，顺序不乱（颜色另行在 highlight 用例验证）。"""
        out = self._run_tools_with_diffs([
            ("edit_file", "edit_file  x.py"),
            (True, "已修改 x.py：替换 1 处"),
            ("DIFF", self.SAMPLE_DIFF),
        ])
        self.assertIn("● Edit", out)
        self.assertIn("+new line", out)
        self.assertIn("-old line", out)
        self.assertIn("@@ -1,2 +1,2 @@", out)
        # 顺序：树头 → 结果行 → diff 块（块行带 │ 水槽前缀）
        lines = out.splitlines()
        head_idx = next(i for i, ln in enumerate(lines) if "● Edit" in ln)
        diff_idx = next(i for i, ln in enumerate(lines) if "│" in ln and "+new line" in ln)
        self.assertGreater(diff_idx, head_idx)
        self.assertTrue(any("已修改" in ln for ln in lines[head_idx:diff_idx]))

    def test_tool_diff_attaches_per_result_in_batch(self):
        """批量同工具：两次 edit 的 diff 各自挂自己的节点（FIFO 结果 + 紧跟 diff）。"""
        out = self._run_tools_with_diffs([
            ("edit_file", "edit_file  a.py"),
            ("edit_file", "edit_file  b.py"),
            (True, "改了 a"),
            ("DIFF", "+++ b/a.py\n@@ -1 +1 @@\n+a-diff"),
            (True, "改了 b"),
            ("DIFF", "+++ b/b.py\n@@ -2 +2 @@\n+b-diff"),
        ])
        self.assertIn("× 2", out)
        self.assertIn("+a-diff", out)
        self.assertIn("+b-diff", out)
        # 各自配对：a 的 diff 在 b 的结果行之前，b 的 diff 在最后
        lines = out.splitlines()
        a_idx = next(i for i, ln in enumerate(lines) if "a-diff" in ln)
        b_result = next(i for i, ln in enumerate(lines) if "改了 b" in ln)
        b_idx = next(i for i, ln in enumerate(lines) if "b-diff" in ln)
        self.assertLess(a_idx, b_result)
        self.assertGreater(b_idx, b_result)

    def test_tool_diff_bounded_lines(self):
        """超长 diff 截断到上限并标注省略行数，不刷屏。"""
        long_diff = "\n".join(f"+ line {i}" for i in range(80))
        out = self._run_tools_with_diffs([
            ("write_file", "write_file  big.py"),
            (True, "已覆盖 big.py"),
            ("DIFF", long_diff),
        ])
        self.assertIn("…（另", out)
        gutter_lines = [ln for ln in out.splitlines() if ln.lstrip().startswith("│")]
        self.assertEqual(len(gutter_lines), DIFF_MAX_LINES + 1)  # 截断提示行占一行

    def test_tool_diff_standalone_when_batch_already_flushed(self):
        """缓冲已被中途冲刷（如 info 输出触发 flush）：diff 孤立打印，紧跟其后不丢。"""
        buffer = io.StringIO()
        console = Console(color=False, footer=False)
        with redirect_stdout(buffer):
            console.tool_call("edit_file", "edit_file  x.py")
            console.tool_result(True, "已修改")
            console.info("中途一条提示")  # info 触发 _flush_pending
            console.tool_diff(self.SAMPLE_DIFF)
        out = buffer.getvalue()
        self.assertIn("● Edit", out)
        self.assertIn("+new line", out)


class WidthTests(unittest.TestCase):
    def test_cjk_counts_two_columns(self):
        self.assertEqual(theme.display_width("中文"), 4)
        self.assertEqual(theme.display_width("ab中"), 4)

    def test_wrap_keeps_within_width(self):
        text = "这是一段没有任何空格的中文段落，用来验证按显示宽度折行不会超宽。" * 3
        lines = theme.wrap_tokens([(text, ())], 30)
        self.assertGreater(len(lines), 1)
        for prefix, tokens in lines:
            self.assertTrue(theme.display_width(prefix + theme.paint(tokens)) <= 30)

    def test_wrap_uses_continuation_prefix(self):
        lines = theme.wrap_tokens(
            [("word " * 40, ())], 24, first_prefix="• ", next_prefix="  "
        )
        self.assertEqual(lines[0][0], "• ")
        self.assertEqual(lines[1][0], "  ")

    def test_punctuation_never_starts_a_line(self):
        text = "这是一段用来验证中文折行标点的长句子，句号不应该单独跑到下一行。"
        lines = theme.wrap_tokens([(text, ())], 20)
        for prefix, tokens in lines:
            body = "".join(t for t, _ in tokens)
            self.assertFalse(body[:1] in "，。、；：！？", body)
            self.assertTrue(theme.display_width(prefix + body) <= 20)

    def test_shorten_middle_ellipsis(self):
        """shorten：短原文样返回；超长保头保尾、中间省略号，总宽恰为目标宽。"""
        self.assertEqual(theme.shorten("F:\\proj", 20), "F:\\proj")
        path = "F:\\AIWork\\CursorAgent的任务编排\\agmind-repo"
        out = theme.shorten(path, 20)
        self.assertEqual(theme.display_width(out), 20)
        self.assertIn("…", out)
        self.assertTrue(out.startswith("F:\\AIWork"))
        self.assertTrue(out.endswith("mind-repo"))
        # 窄到只容 1 列也不崩
        self.assertEqual(theme.shorten(path, 1), "…")
        self.assertEqual(theme.shorten(path, 0), "")


class MarkdownTests(unittest.TestCase):
    def setUp(self) -> None:
        theme.configure(False)
        self.lines: list[str] = []

    def render(self, text: str, width: int = 50) -> list[str]:
        renderer = markdown.MarkdownRenderer(self.lines.append, width=width)
        renderer.feed(text)
        renderer.flush()
        return self.lines

    def test_inline_markers_are_stripped(self):
        out = "\n".join(self.render("这是 **重点** 和 `code` 以及 [链接](https://x.y)。"))
        self.assertNotIn("**", out)
        self.assertNotIn("`", out)
        self.assertIn("重点", out)
        self.assertIn("code", out)
        self.assertIn("链接", out)

    def test_headings_and_bullets(self):
        out = "\n".join(self.render("## 小标题\n\n- 第一项\n- 第二项\n"))
        self.assertNotIn("##", out)
        self.assertIn("小标题", out)
        self.assertIn("• 第一项", out)

    def test_code_fence_preserves_body(self):
        out = "\n".join(self.render("```python\ndef f():\n    return 1\n```\n"))
        self.assertNotIn("```", out)
        self.assertIn("def f():", out)
        self.assertIn("    return 1", out)
        self.assertIn("python", out)

    def test_diff_code_block_renders(self):
        """```diff 围栏：块头标 diff，正文行原样进高亮管线（着色由 highlight 家族负责）。"""
        out = "\n".join(self.render("```diff\n--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-old\n+new\n```\n"))
        self.assertIn("┌─ diff", out)
        self.assertIn("--- a/x.py", out)
        self.assertIn("@@ -1 +1 @@", out)
        self.assertIn("-old", out)
        self.assertIn("+new", out)
        self.assertNotIn("```", out)

    def test_table_separator_is_dropped(self):
        out = self.render("| a | b |\n|---|---|\n| 1 | 2 |\n")
        self.assertFalse(any("---" in line for line in out))
        self.assertTrue(any("1" in line for line in out))

    def test_table_renders_aligned_and_inline_styled(self):
        """真表格（带分隔行）整块缓冲后按列对齐：所有行等显示宽、
        单元格里的行内样式（加粗/代码）也解析，不再裸露源码。"""
        out = self.render(
            "| 候选 | 来源 |\n"
            "|---|---|\n"
            "| **pptx** | anthropics |\n"
            "| guizang | `op7418` |\n",
            width=40,
        )
        joined = "\n".join(out)
        self.assertNotIn("**", joined)  # 行内加粗已解析
        self.assertNotIn("`", joined)   # 行内代码已解析
        self.assertFalse(any("---" in l for l in out))
        self.assertTrue(any("pptx" in l and "anthropics" in l for l in out))
        lines = [l for l in out if l.strip()]
        self.assertGreater(len(lines), 1)
        widths = {theme.display_width(l) for l in lines}
        self.assertEqual(len(widths), 1, lines)  # 列对齐：表头/数据/分隔线等宽

    def test_table_wide_cells_wrap_within_columns(self):
        """超宽单元格在列内折行，不破坏列对齐，也不超出终端宽。"""
        out = self.render(
            "| 名 | 说明 |\n"
            "|---|---|\n"
            "| a | 这是一段很长很长的中文说明用来验证列内折行 |\n",
            width=24,
        )
        for line in out:
            self.assertLessEqual(theme.display_width(line), 24, line)
        self.assertTrue(any("这是一段" in line for line in out))

    def test_table_is_not_dimmed(self):
        """表格是结论主体：不允许 DIM（浅灰只留给思考与工具过程）。"""
        theme.configure(True)
        self.addCleanup(theme.configure, False)
        if not theme.enabled():  # NO_COLOR 环境下颜色被关，无从验证
            self.skipTest("环境中设置了 NO_COLOR")
        out = self.render("| a | b |\n|---|---|\n| 1 | 2 |\n", width=30)
        joined = "\n".join(out)
        self.assertNotIn("\x1b[2m", joined)
        self.assertIn("1", joined)

    def test_table_without_separator_falls_back_readable(self):
        """凑不成真表格（没有分隔行）：退回单行竖线样式，正常亮度。"""
        out = self.render("| a | b |\n| c | d |\n", width=30)
        joined = "\n".join(out)
        self.assertIn("a", joined)
        self.assertIn("│", joined)
        self.assertFalse(any("---" in line for line in out))

    def test_partial_line_waits_for_newline(self):
        renderer = markdown.MarkdownRenderer(self.lines.append, width=50)
        renderer.feed("**未完成")
        self.assertEqual(self.lines, [])
        renderer.feed("的强调**\n")
        self.assertNotIn("**", "\n".join(self.lines))


class ExecSpinnerTests(unittest.TestCase):
    """执行期转圈：TTY 下耗时工具原地显示「执行中… X.Xs」，下一条输出前清行。"""

    def test_tty_spinner_runs_and_clears_on_result(self):
        buffer = io.StringIO()
        console = Console(color=False, footer=False)
        console._tty = True  # 模拟终端：转圈写 sys.stdout（此处已重定向到 StringIO）
        with redirect_stdout(buffer):
            console.tool_exec("run_shell")
            time.sleep(0.55)  # 0.2s 一帧，至少转起来两圈
            console.tool_result(True, "3 passed")
        out = buffer.getvalue()
        self.assertIn("Bash 执行中…", out)
        self.assertIn("0.", out)  # 计时在走
        self.assertIn("\r\x1b[K", out)  # 停止时清行让位
        self.assertIn("3 passed", out)

    def test_non_tty_spinner_is_silent(self):
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            console = Console(color=False, footer=False)  # 非 TTY：零输出
            console.tool_exec("run_shell")
            time.sleep(0.3)
            console.tool_result(True, "3 passed")
        out = buffer.getvalue()
        self.assertNotIn("执行中", out)
        self.assertIn("3 passed", out)

    def test_any_output_stops_spinner_first(self):
        buffer = io.StringIO()
        console = Console(color=False, footer=False)
        console._tty = True
        with redirect_stdout(buffer):
            console.tool_exec("web_fetch")
            time.sleep(0.45)
            console.text("正文来了")
            console.text_end()
        out = buffer.getvalue()
        self.assertIn("web_fetch 执行中…", out)
        self.assertNotIn("执行中…\x1b[K正文", out.replace("\r", ""))  # 转圈已清行，正文不粘行


class CommandTests(unittest.TestCase):
    def test_prefix_suggests_commands(self):
        matches, start = commands.suggest("/co")
        names = [m[0].strip() for m in matches]
        self.assertEqual(start, 0)
        self.assertIn("/compact", names)
        self.assertIn("/config", names)
        self.assertIn("/cost", names)

    def test_no_suggestion_after_args(self):
        matches, _ = commands.suggest("/model qwen")
        self.assertEqual(matches, [])

    def test_fuzzy_subsequence_match(self):
        """子序列模糊匹配：/cst 命中 /cost（c-s-t 按序出现），不限于首字母。"""
        matches, _ = commands.suggest("/cst")
        self.assertEqual([m[0].strip() for m in matches], ["/cost"])
        # /xit 也命中 /exit 的尾巴
        matches, _ = commands.suggest("/xit")
        self.assertEqual([m[0].strip() for m in matches], ["/exit"])

    def test_prefix_beats_subsequence(self):
        """前缀命中永远排在模糊命中前面。"""
        matches, _ = commands.suggest("/he")
        self.assertEqual(matches[0][0].strip(), "/help")  # 前缀
        # /changes 也含 h-e 子序列，但排后面
        self.assertIn("/changes", [m[0].strip() for m in matches])

    def test_no_match_returns_empty(self):
        self.assertEqual(commands.suggest("/zzz")[0], [])

    def test_fuzzy_rank_scoring(self):
        self.assertEqual(commands.fuzzy_rank("help", "he"), 0)  # 前缀
        self.assertIsNone(commands.fuzzy_rank("cost", "zzz"))  # 不命中
        rank = commands.fuzzy_rank("compact", "cpt")
        self.assertIsInstance(rank, int)
        self.assertGreaterEqual(rank, 2)  # 模糊命中基础分

    def test_aliases_resolve(self):
        self.assertEqual(commands.find("/quit").name, "/exit")
        self.assertIsNone(commands.find("/nope"))

    def test_parse_cli_style_input_resume(self):
        """误敲进聊天框的 --resume 就地消化：带 ID、带中文尾巴、裸、= 形态都识别。"""
        # 用户照启动提示敲的原文（含「继续」尾巴）
        self.assertEqual(commands.parse_cli_style_input("--resume 20261213-0150-59bc 继续"),
                         ("resume", "20261213-0150-59bc"))
        self.assertEqual(commands.parse_cli_style_input("--resume 3"), ("resume", "3"))
        self.assertEqual(commands.parse_cli_style_input("--resume"), ("resume", "latest"))
        self.assertEqual(commands.parse_cli_style_input("--resume=abc123"), ("resume", "abc123"))
        # 普通消息与其他参数不放行给拦截器
        self.assertIsNone(commands.parse_cli_style_input("帮我修个 bug"))
        self.assertIsNone(commands.parse_cli_style_input("--yes 直接干"))
        self.assertIsNone(commands.parse_cli_style_input(""))


class _RecordingCompleter(editor.Completer):
    def complete(self, text, cursor):
        if text.startswith("/he"):
            return [("/help ", "显示命令列表")], 0
        if text.startswith("/"):
            return [("/help ", "a"), ("/clear ", "b")], 0
        return [], cursor


class KeyMappingTests(unittest.TestCase):
    """回车发送 / Ctrl+回车换行：Windows 与 POSIX 两套键码翻译必须一致。"""

    def test_windows_entermaps(self):
        editor_mod = sys.modules["agmind.editor"]

        class FakeMsvcrt:
            def __init__(self, keys):
                self.keys = list(keys)
                self.pos = 0

            def getwch(self):
                ch = self.keys[self.pos]
                self.pos += 1
                return ch

        # \r = 回车（发送），\n = Ctrl+回车（换行），Ctrl-J = \n 同效
        fake = FakeMsvcrt(["\r", "\n"])
        self.assertEqual(editor_mod.LineEditor._windows_key(fake), ("enter", ""))
        self.assertEqual(editor_mod.LineEditor._windows_key(fake), ("newline", ""))

    def test_posix_keymaps(self):
        editor_mod = sys.modules["agmind.editor"]
        import select as _select  # noqa: F401

        class FakeOs:
            def read(self, fd, n):
                return self.payload.pop(0)

        fake_os = FakeOs()
        fake_os.payload = [b"\r"]
        self.assertEqual(
            editor_mod.LineEditor._posix_key(0, None, fake_os), ("enter", "")
        )
        fake_os.payload = [b"\n"]
        self.assertEqual(
            editor_mod.LineEditor._posix_key(0, None, fake_os), ("newline", "")
        )

    def test_windows_key_event_enter_vs_ctrl_enter(self):
        """原始键事件路径：VK_RETURN + Ctrl/Shift = 换行，否则发送。

        这是真实终端里的判定逻辑——msvcrt 拿到的字符无法区分 Ctrl+回车。
        """
        VK_RETURN = 0x0D
        CTRL = 0x0008
        SHIFT = 0x0010
        editor_mod = sys.modules["agmind.editor"]

        class FakeEvent:
            def __init__(self, vk, ch, state):
                self.wVirtualKeyCode = vk
                self.uChar = ch
                self.dwControlKeyState = state

        class FakeReader:
            def __init__(self, events):
                self.events = list(events)

            def next_event(self):
                return self.events.pop(0)

        translate = editor_mod.LineEditor._translate_key_event
        # 回车 → 发送
        self.assertEqual(
            translate(FakeReader([FakeEvent(VK_RETURN, "\r", 0)])), ("enter", "")
        )
        # Ctrl+回车 → 换行（即使终端把字符翻译成了 \r）
        self.assertEqual(
            translate(FakeReader([FakeEvent(VK_RETURN, "\r", CTRL)])), ("newline", "")
        )
        # Shift+回车 → 换行
        self.assertEqual(
            translate(FakeReader([FakeEvent(VK_RETURN, "\r", SHIFT)])), ("newline", "")
        )
        # 方向键（VK_UP=0x26，无字符）
        self.assertEqual(
            translate(FakeReader([FakeEvent(0x26, "", 0)])), ("up", "")
        )
        # 普通字符
        self.assertEqual(
            translate(FakeReader([FakeEvent(0x41, "a", 0)])), ("text", "a")
        )


def make_state(text: str = "") -> editor._State:
    write = lambda _: None  # noqa: E731 - 测试不关心转义序列
    state = editor._State("你 ❯ ", "你 ❯ ", _RecordingCompleter(), [], write, 40)
    state.buf = text
    state.cursor = len(text)
    return state


class EditorTests(unittest.TestCase):
    def test_typing_and_submit(self):
        state = make_state()
        for ch in "abc":
            state.handle("text", ch)
        self.assertEqual(state.handle("enter")[1], "abc")

    def test_enter_sends_and_ctrl_enter_breaks_line(self):
        """回车提交消息；Ctrl+回车（newline）在框内插入换行后再提交。"""
        state = make_state()
        state.handle("text", "第一行")
        self.assertIsNone(state.handle("newline"))  # Ctrl+回车：换行，不提交
        self.assertEqual(state.buf, "第一行\n")
        state.handle("text", "第二行")
        kind, line = state.handle("enter")  # 回车：提交
        self.assertEqual(kind, "submit")
        self.assertEqual(line, "第一行\n第二行")

        # 多行内容提交后，输入框卡片内应有两行
        state2 = make_state()
        state2.buf = "第一行\n第二行"
        state2.cursor = len(state2.buf)
        rows = state2._layout_text()[0]
        self.assertEqual(len(rows), 2)

    def test_backspace_and_delete(self):
        state = make_state("abc")
        state.cursor = 2
        state.handle("backspace")
        self.assertEqual(state.buf, "ac")
        state.handle("delete")
        self.assertEqual(state.buf, "a")

    def test_single_completion_replaces_prefix(self):
        state = make_state("/he")
        state.handle("tab")
        self.assertEqual(state.buf, "/help ")

    def test_multiple_matches_open_menu_and_enter_accepts(self):
        state = make_state("/")
        state.handle("tab")
        self.assertIsNotNone(state.menu)
        state.handle("down")
        result = state.handle("enter")
        self.assertIsNone(result)  # 采纳补全，不提交
        self.assertEqual(state.buf, "/clear ")

    def test_slash_auto_opens_menu_without_tab(self):
        """输入 / 即自动弹命令菜单（免 Tab）；继续输入即过滤。"""
        state = make_state()
        state.handle("text", "/")
        self.assertIsNotNone(state.menu)  # 自动弹出
        self.assertGreater(len(state.menu), 1)
        # 继续输入过滤：/he 后只剩 /help（_RecordingCompleter 规则）
        state.handle("text", "h")
        state.handle("text", "e")
        self.assertEqual([m[0] for m in state.menu], ["/help "])
        # 菜单打开时 Enter 是采纳，不是提交
        result = state.handle("enter")
        self.assertIsNone(result)
        self.assertEqual(state.buf, "/help ")

    def test_plain_text_does_not_open_menu(self):
        """普通文字输入不弹菜单。"""
        state = make_state()
        state.handle("text", "h")
        state.handle("text", "i")
        self.assertIsNone(state.menu)

    def test_backspace_refilters_auto_menu(self):
        """退格同样过滤：/he 退回 /h、退回 / 全量。"""
        state = make_state()
        state.handle("text", "/")
        state.handle("text", "h")
        state.handle("text", "e")
        self.assertEqual(len(state.menu), 1)
        state.handle("backspace")
        self.assertGreater(len(state.menu), 1)
        state.handle("backspace")
        self.assertGreater(len(state.menu), 1)  # 只剩 /，全量列表

    def test_typing_space_closes_auto_menu(self):
        """进入参数区（空格）自动关菜单，不再闪跳。"""
        state = make_state()
        state.handle("text", "/")
        self.assertIsNotNone(state.menu)
        state.handle("text", " ")
        self.assertIsNone(state.menu)

    def test_esc_closes_menu_and_enter_submits(self):
        """Esc 关菜单后回车是提交而不是采纳。"""
        state = make_state("/")
        state.handle("tab")
        self.assertIsNotNone(state.menu)
        state.handle("esc")
        self.assertIsNone(state.menu)
        result = state.handle("enter")
        self.assertEqual(result, ("submit", "/"))

    def test_history_recall(self):
        write = lambda _: None  # noqa: E731
        state = editor._State("你 ❯ ", "你 ❯ ", None, ["/help", "hi"], write, 40)
        state.handle("up")
        self.assertEqual(state.buf, "hi")
        state.handle("up")
        self.assertEqual(state.buf, "/help")
        state.handle("down")
        self.assertEqual(state.buf, "hi")

    def test_eof_on_empty_line(self):
        state = make_state()
        self.assertEqual(state.handle("eof")[0], "eof")


class StatusBarTests(unittest.TestCase):
    """固定底部状态栏：滚动区预留、写入后重绘、退出复位（v0.6.12 真机反馈）。"""

    def setUp(self) -> None:
        # 终端尺寸必须钉死：断言里的滚动区/行号（1;23r、24;1H、23;1H）按 24 行算，
        # 而 shutil.get_terminal_size 在真终端下返回实际高度（40 行的窗口直接全红），
        # 带 LINES 环境变量的 CI/伪终端同理。用例钉成 80×24，与设计口径一致。
        patcher = unittest.mock.patch(
            "shutil.get_terminal_size",
            return_value=os.terminal_size((80, 24)),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _capture(self, fn):
        buffer = io.StringIO()
        console = Console(color=False, footer=False)
        console._tty = True
        with redirect_stdout(buffer):
            fn(console)
        return buffer.getvalue()

    def test_enable_redraw_disable_sequence(self):
        def run(console):
            console.status_bar("写入需确认 · 回车发送", r"F:\ws")
            console.status_bar_touch()
            console.status_bar_off()

        out = self._capture(run)
        self.assertIn("\x1b[1;23r", out)      # DECSTBM 预留最后一行（24 行终端）
        self.assertIn("写入需确认 · 回车发送", out)
        self.assertIn(r"F:\ws", out)
        self.assertEqual(out.count("\x1b8"), 3)  # enable 画一次 + touch 重绘一次 + disable 还原一次
        # 退出：先抹状态栏行再复位滚动区（栏文字不得残留屏底），光标原位还原
        self.assertIn("\x1b7\x1b[24;1H\x1b[2K\x1b[r\x1b8", out)

    def test_enable_rescues_cursor_on_status_row(self):
        """光标停在状态行（滚动区外）：拉回区内最后一行并滚一行，不再原位恢复。

        2026-12-17 真机：屏幕已满时启动（上次退出残留 + banner 顶到最底行），
        原位恢复让输入框画在状态栏上、区外换行不滚屏，框体被屏幕底缘截断。
        """

        def run(console):
            console._sb._cursor_row = lambda: 24  # 光标恰在状态行（24 行终端）
            console.status_bar("左", "右")

        out = self._capture(run)
        self.assertIn("\x1b[1;23r", out)          # 滚动区照设
        self.assertIn("\x1b[24;1H\x1b[2K", out)   # 状态栏照画在最后一行
        self.assertIn("\x1b[23;1H\n", out)        # 救援：区内最后一行行首 + 滚一行
        self.assertNotIn("\x1b8", out)            # 救援路径不做 DECRC 原位还原

    def test_enable_restores_cursor_when_inside_region(self):
        """光标在滚动区内（正常对话状态）：维持原位恢复老路径。"""

        def run(console):
            console._sb._cursor_row = lambda: 5
            console.status_bar("左", "右")

        out = self._capture(run)
        self.assertIn("\x1b8", out)
        self.assertNotIn("\x1b[23;1H\n", out)

    def test_cursor_row_none_when_unqueryable(self):
        """非 TTY / 非 Windows 查不到光标行：返回 None，enable 按老路径原位恢复。"""
        console = Console(color=False, footer=False)
        with redirect_stdout(io.StringIO()):
            self.assertIsNone(console._sb._cursor_row())

    def test_small_terminal_disabled(self):
        def run(console):
            console.status_bar("x", "y")

        with unittest.mock.patch(
            "shutil.get_terminal_size", return_value=os.terminal_size((80, 8))
        ):
            out = self._capture(run)  # <10 行：不启用
        self.assertNotIn("\x1b[1;", out)  # 小屏不启用，避免挤压正文

    def test_non_tty_noop(self):
        console = Console(color=False, footer=False)
        console._tty = False
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            console.status_bar("a", "b")
            console.status_bar_touch()
            console.status_bar_off()
        self.assertEqual(buffer.getvalue(), "")


class EditorHookTests(unittest.TestCase):
    """editor 输出钩子是附加行为：状态栏重绘不能吞掉输入框绘制（真机踩坑）。"""

    def test_write_hook_additive_not_replacing(self):
        ed = editor.LineEditor()
        hooked: list[str] = []
        ed.write_hook = lambda t: hooked.append(t)
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            ed._emit("box-line")
        self.assertEqual(hooked, ["box-line"])          # 钩子收到内容（触发状态栏重绘）
        self.assertIn("box-line", buffer.getvalue())    # 正文照常写出（输入框不消失）


class StatusBarGeometryTests(unittest.TestCase):
    """几何哨兵（2026-12-17 真机：长 turn 期间窗口缩放→状态栏被挤出屏幕）。

    长分钟级 run_turn 期间只有 spinner 心跳在跑；字体缩放/窗口拖拽改变行数后，
    旧 DECSTBM 与新窗口失步，内容会直接写到真实底行。哨兵发现几何变化就
    完整重布（重设滚动区+重绘+光标救援）。
    """

    def setUp(self) -> None:
        patcher = unittest.mock.patch(
            "shutil.get_terminal_size", return_value=os.terminal_size((80, 24))
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _capture(self, fn):
        buffer = io.StringIO()
        console = Console(color=False, footer=False)
        console._tty = True
        with redirect_stdout(buffer):
            fn(console)
        return buffer.getvalue()

    def test_geometry_change_triggers_full_relayout(self):
        def run(console):
            console.status_bar("左", "右")          # 80×24 布区：DECSTBM 1;23r
            with unittest.mock.patch(              # 模拟用户缩放窗口到 30 行
                "shutil.get_terminal_size",
                return_value=os.terminal_size((80, 30)),
            ):
                console.status_bar_touch()         # editor 每键重绘路径

        out = self._capture(run)
        self.assertIn("\x1b[1;23r", out)           # 初次布区（24 行）
        self.assertIn("\x1b[1;29r", out)           # 哨兵发现变化→按 30 行重布

    def test_geometry_stable_no_relayout(self):
        def run(console):
            console.status_bar("左", "右")
            console.status_bar_touch()             # 几何没变：只重绘栏行，不重设滚动区

        out = self._capture(run)
        self.assertEqual(out.count("\x1b[1;23r"), 1)

    def test_check_geometry_false_when_unchanged_true_when_changed(self):
        console = Console(color=False, footer=False)
        console._tty = True
        with redirect_stdout(io.StringIO()):
            console.status_bar("a", "b")
            self.assertFalse(console._sb.check_geometry())
            with unittest.mock.patch(
                "shutil.get_terminal_size",
                return_value=os.terminal_size((120, 40)),
            ):
                self.assertTrue(console._sb.check_geometry())

    def test_guard_region_rescues_cursor_outside(self):
        """审批 input 前守卫：光标在区外（≥ 行数）时拉回区内末行滚一行。"""

        def run(console):
            console.status_bar("左", "右")
            console._sb._cursor_row = lambda: 24   # 光标恰在状态行（24 行终端）
            console.guard_region()                 # Approver.ask 会调用的守卫

        out = self._capture(run)
        self.assertIn("\x1b[23;1H\n", out)         # 拉回区内最后一行行首 + 滚一行

    def test_guard_region_noop_when_inside(self):
        def run(console):
            console.status_bar("左", "右")
            console._sb._cursor_row = lambda: 10
            console.guard_region()

        out = self._capture(run)
        self.assertNotIn("\x1b[23;1H\n", out)      # 区内：不折腾，零额外输出


if __name__ == "__main__":
    unittest.main(verbosity=2)
