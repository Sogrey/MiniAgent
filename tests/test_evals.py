"""评测基建单测：轨迹归档（run._save_trace）与回放（evals.replay）。

归档与回放是失败定位的主通道——transcript 里少一段、sandbox 里多拖了
session 目录，都会让"复现一次失败"变难。这里用假轨迹钉住格式契约。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import evals.replay as replay  # noqa: E402
import evals.run as run  # noqa: E402


def _write_jsonl(path: Path, records: list[dict]) -> None:
    path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n",
        encoding="utf-8",
    )


class ShortenTests(unittest.TestCase):
    def test_short_input_untouched(self):
        self.assertEqual(replay._shorten("abc", 10), "abc")

    def test_long_input_truncated_with_ellipsis(self):
        out = replay._shorten("a" * 50, 10)
        self.assertEqual(len(out), 10)
        self.assertTrue(out.endswith("…"))

    def test_whitespace_collapsed(self):
        self.assertEqual(replay._shorten("a\nn  b\tc", 50), "a n b c")

    def test_none_becomes_string(self):
        self.assertEqual(replay._shorten(None, 10), "None")


class ListTracesTests(unittest.TestCase):
    def test_missing_dir_is_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            with unittest.mock.patch.object(replay, "TRACES_DIR", Path(tmp) / "none"):
                self.assertEqual(replay.list_traces(), [])

    def test_rows_and_tolerance(self):
        with tempfile.TemporaryDirectory() as tmp:
            traces = Path(tmp)
            (traces / "tX01").mkdir()
            (traces / "tX01" / "verdict.json").write_text(
                json.dumps({"ok": True, "turns": 3, "tokens": 100, "detail": "ok"}),
                encoding="utf-8",
            )
            (traces / "tX02").mkdir()  # 无 verdict → 容错行
            (traces / "tX03").mkdir()
            (traces / "tX03" / "verdict.json").write_text("{ 坏 json", encoding="utf-8")
            (traces / "not_a_dir.txt").write_text("x", encoding="utf-8")  # 非目录跳过
            with unittest.mock.patch.object(replay, "TRACES_DIR", traces):
                rows = replay.list_traces()
            self.assertEqual([r[0] for r in rows], ["tX01", "tX02", "tX03"])
            self.assertIn("PASS", rows[0][1])
            self.assertIn("无判定记录", rows[1][1])
            self.assertIn("无判定记录", rows[2][1])


def _make_trace(dest: Path, ok: bool = True) -> Path:
    """造一个最小但字段齐全的轨迹目录。"""
    dest.mkdir(parents=True)
    (dest / "task.json").write_text(
        json.dumps({"id": "tX01", "prompt": "读取文件并总结", "category": "x"}),
        encoding="utf-8",
    )
    (dest / "verdict.json").write_text(
        json.dumps({"ok": ok, "detail": "ok" if ok else "缺 ['alpha']",
                    "turns": 3, "tokens": 42, "elapsed": 1.5}),
        encoding="utf-8",
    )
    _write_jsonl(dest / "transcript.jsonl", [
        {"ts": 1, "type": "user", "content": "读取文件并总结"},
        {"ts": 2, "type": "assistant", "content": "先看看目录",
         "reasoning": None, "tool_calls": [
             {"id": "c1", "function": {"name": "read_file", "arguments": '{"path": "a.txt"}'}},
         ]},
        {"ts": 3, "type": "tool_result", "name": "read_file", "ok": True,
         "args": {"path": "a.txt"}, "preview": "hello\nworld"},
        {"ts": 4, "type": "hook", "event": "Stop", "exit_code": 0, "stdout": "", "stderr": ""},
        {"ts": 5, "type": "compact", "before_tokens": 9000, "after_tokens": 2000},
        {"ts": 6, "type": "hook_stop_continue", "hint": "文件里没写结论，继续"},
        {"ts": 7, "type": "assistant", "content": "结论：两个函数", "reasoning": "想想",
         "tool_calls": None},
    ])
    _write_jsonl(dest / "checkpoints.jsonl", [
        {"ts": 2.5, "seq": 1, "path": r"C:\work\sandbox\a.txt", "existed": False, "backup": ""},
    ])
    return dest


class RenderTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.traces = Path(self._tmp.name)
        self.trace = _make_trace(self.traces / "tX01")

    def tearDown(self):
        self._tmp.cleanup()

    def test_full_timeline(self):
        text = replay.render(self.trace)
        self.assertIn("轨迹 tX01", text)
        self.assertIn("PASS  ok", text)
        self.assertIn("题目：读取文件并总结", text)
        self.assertIn("用户", text)
        self.assertIn("调用   read_file", text)
        self.assertIn("·", text)          # 工具结果行
        self.assertIn("钩子   Stop", text)
        self.assertIn("压缩   9000 → 2000", text)
        self.assertIn("Stop 拦截后继续修", text)
        self.assertIn("结论：两个函数", text)
        # 检查点来自 checkpoints.jsonl，按 ts 插在调用之后、结果之前
        self.assertIn("检查点 #1 写 a.txt", text)

    def test_checkpoint_between_call_and_result(self):
        """检查点按时间戳插队：read_file 调用(ts=2) → 检查点(2.5) → 结果(ts=3)。"""
        lines = replay.render(self.trace).splitlines()
        i_call = next(i for i, ln in enumerate(lines) if "调用   read_file" in ln)
        i_ckpt = next(i for i, ln in enumerate(lines) if "检查点" in ln)
        i_result = next(i for i, ln in enumerate(lines) if "hello" in ln)
        self.assertLess(i_call, i_ckpt)
        self.assertLess(i_ckpt, i_result)

    def test_tools_only_hides_model_text(self):
        text = replay.render(self.trace, tools_only=True)
        self.assertIn("调用   read_file", text)   # 工具调用保留
        self.assertNotIn("先看看目录", text)        # 模型文本隐藏
        self.assertNotIn("结论：两个函数", text)
        self.assertIn("hello", text)               # 工具结果保留

    def test_missing_transcript_is_graceful(self):
        (self.trace / "transcript.jsonl").unlink()
        text = replay.render(self.trace)
        self.assertIn("找不到 transcript.jsonl", text)

    def test_bad_jsonl_line_skipped(self):
        with (self.trace / "transcript.jsonl").open("a", encoding="utf-8") as fh:
            fh.write("{这是坏行\n")
        text = replay.render(self.trace)  # 不抛异常，好行照常渲染
        self.assertIn("结论：两个函数", text)

    def test_fail_trace_gets_repro_hint(self):
        (self.trace / "verdict.json").write_text(
            json.dumps({"ok": False, "detail": "缺 ['alpha']", "turns": 1}), encoding="utf-8")
        self.assertIn("--keep-traces", replay.repro_command(self.trace))


class MainTests(unittest.TestCase):
    def test_repro_mode_prints_command_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            trace = _make_trace(Path(tmp) / "tX01", ok=False)
            with unittest.mock.patch.object(replay, "TRACES_DIR", Path(tmp)):
                import io
                buf = io.StringIO()
                with unittest.mock.patch("sys.stdout", buf):
                    rc = replay.main(["tX01", "--repro"])
            self.assertEqual(rc, 0)
            self.assertIn("--keep-traces", buf.getvalue())

    def test_unknown_id_returns_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            with unittest.mock.patch.object(replay, "TRACES_DIR", Path(tmp)):
                rc = replay.main(["tX99"])
        self.assertEqual(rc, 1)


class SaveTraceTests(unittest.TestCase):
    """run._save_trace 归档契约：session 目录里的产物只挑 transcript/checkpoints，
    沙箱终态不能把 .mini-agent 拖进来。"""

    def test_archive_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = Path(tmp) / "sandbox"
            session_dir = sandbox / ".mini-agent" / "sessions" / "sess01"
            session_dir.mkdir(parents=True)
            (sandbox / "fixture.py").write_text("def alpha(): pass", encoding="utf-8")
            (sandbox / "out.txt").write_text("结果", encoding="utf-8")
            (session_dir / "transcript.jsonl").write_text('{"type":"user"}\n', encoding="utf-8")
            (session_dir / "checkpoints.jsonl").write_text(
                '{"seq":1,"path":"out.txt"}\n', encoding="utf-8")
            (session_dir / "messages.json").write_text("[]", encoding="utf-8")
            (session_dir / "backup" / "0001").mkdir(parents=True)

            traces_dir = Path(tmp) / "traces"
            task = {"id": "tX01", "prompt": "p"}
            with unittest.mock.patch.object(run, "TRACES_DIR", traces_dir):
                dest = run._save_trace(
                    task, sandbox,
                    session=unittest.mock.Mock(dir=session_dir),
                    ok=False, detail="缺 x", meta={"turns": 2, "tokens": 10, "elapsed": 1.0},
                )

            # 归档四件：题目 / 判定 / 事件流 / 检查点
            self.assertTrue((dest / "task.json").is_file())
            self.assertTrue((dest / "verdict.json").is_file())
            self.assertTrue((dest / "transcript.jsonl").is_file())
            self.assertTrue((dest / "checkpoints.jsonl").is_file())
            # 沙箱终态：fixture 与 agent 产物在，会话杂物不在
            self.assertTrue((dest / "sandbox" / "fixture.py").is_file())
            self.assertTrue((dest / "sandbox" / "out.txt").is_file())
            self.assertFalse((dest / "sandbox" / ".mini-agent").exists())
            # verdict 带 meta（回放头部显示轮数/tokens 依赖它）
            verdict = json.loads((dest / "verdict.json").read_text(encoding="utf-8"))
            self.assertEqual(verdict["turns"], 2)
            self.assertFalse(verdict["ok"])

    def test_rerun_clears_old_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = Path(tmp) / "sandbox"
            session_dir = sandbox / ".mini-agent" / "sessions" / "s1"
            session_dir.mkdir(parents=True)
            traces_dir = Path(tmp) / "traces"
            task = {"id": "tX01", "prompt": "p"}
            with unittest.mock.patch.object(run, "TRACES_DIR", traces_dir):
                run._save_trace(task, sandbox, unittest.mock.Mock(dir=session_dir),
                                True, "ok", {})
                stale = traces_dir / "tX01" / "上一轮残留.txt"
                stale.write_text("旧", encoding="utf-8")
                run._save_trace(task, sandbox, unittest.mock.Mock(dir=session_dir),
                                False, "x", {})
            self.assertFalse(stale.exists())   # 同 id 只留最新


if __name__ == "__main__":
    unittest.main(verbosity=2)
