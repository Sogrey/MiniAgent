"""Hooks 测试：加载、匹配、模板、退出码语义、零配置零开销、接入循环。

钩子命令要跨 cmd/PowerShell 之外也得稳，统一用 `python -c` 生成退出码与 stderr。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from miniagent import hooks as hk
from miniagent.config import Config
from miniagent.hooks import HookOutcome, HookRunner, build_command, matches
from miniagent.llm import LLMResponse
from miniagent.loop import AgentLoop, Approver
from miniagent.session import Session


class FakeLLM:
    """与 test_core.FakeLLM 相同的脚本化模型，避免跨文件相对导入。"""

    def __init__(self, script):
        self.script = list(script)
        self.index = 0

    def chat(self, messages, tools=None):
        step = self.script[self.index]
        self.index += 1
        if "tool" in step:
            name, args = step["tool"]
            return LLMResponse(
                tool_calls=[{
                    "id": f"call_{self.index}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
                }]
            )
        return LLMResponse(content=step["text"])

    def stream(self, messages, tools=None):
        resp = self.chat(messages, tools)
        yield {"type": "done", "response": resp}


class SilentConsole:
    def text(self, chunk): pass
    def reasoning(self, chunk): pass
    def tool_call(self, name, desc): pass
    def tool_result(self, ok, summary): pass
    def info(self, text): pass
    def error(self, text): pass
    def text_end(self): pass


PY_EXIT1 = 'python -c "import sys;print(\'hook: 请跑 pytest\', file=sys.stderr);sys.exit(1)"'
PY_EXIT2 = 'python -c "import sys;print(\'why not\', file=sys.stderr);sys.exit(2)"'


def write_settings(workspace: Path, data: dict) -> None:
    path = workspace / ".mini-agent" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


class HookConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name).resolve()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_no_config_zero_overhead(self):
        runner = HookRunner(self.ws)
        self.assertFalse(runner.enabled)
        self.assertEqual(runner.fire("PreToolUse", tool="read_file"), [])

    def test_load_and_match(self):
        write_settings(self.ws, {
            "hooks": [
                {"event": "PostToolUse", "matcher": "edit_file", "command": "pytest -q {path}"},
                {"event": "Stop", "command": "echo done"},
                {"event": "NotAnEvent", "command": "echo x"},   # 无效事件被忽略
                {"event": "Stop"},                              # 缺 command 被忽略
            ]
        })
        runner = HookRunner(self.ws)
        self.assertEqual(len(runner.hooks), 2)
        self.assertTrue(matches(runner.hooks[0], "PostToolUse", "edit_file"))
        self.assertFalse(matches(runner.hooks[0], "PostToolUse", "read_file"))
        self.assertTrue(matches(runner.hooks[1], "Stop", None))

    def test_bad_json_returns_empty(self):
        path = self.ws / ".mini-agent" / "settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{broken", encoding="utf-8")
        self.assertEqual(HookRunner(self.ws).hooks, [])

    def test_template_variables(self):
        cmd = build_command(
            "pytest -q {path} --session={session} {tool} {command} {nope}",
            tool="edit_file",
            args={"path": "tests/test_a.py", "command": "pnpm tsc"},
            session_id="s1",
            cwd=str(self.ws),
        )
        self.assertIn("tests/test_a.py", cmd)
        self.assertIn("--session=s1", cmd)
        self.assertIn("edit_file", cmd)
        self.assertIn("pnpm tsc", cmd)
        self.assertNotIn("{nope}", cmd)
        self.assertNotIn("{", cmd)

    def test_template_path_falls_back_to_shell_first_word(self):
        cmd = build_command("lint {path}", tool="run_shell", args={"command": "pnpm build"})
        self.assertIn("pnpm", cmd)


class HookOutcomeTests(unittest.TestCase):
    def test_exit_code_semantics(self):
        ok = HookOutcome(0, "", "")
        self.assertFalse(ok.block)
        self.assertFalse(ok.emit_feedback)

        warn = HookOutcome(1, "", "lint: 3 warnings")
        self.assertFalse(warn.block)
        self.assertTrue(warn.emit_feedback)
        self.assertIn("warnings", warn.feedback)

        block = HookOutcome(2, "", "测试失败：2 errors")
        self.assertTrue(block.block)
        self.assertTrue(block.emit_feedback)

        crash = HookOutcome(1, "", "FileNotFoundError: x", crashed=True)
        self.assertFalse(crash.block)
        self.assertTrue(crash.emit_feedback)
        self.assertIn("钩子执行失败", crash.feedback)


class HookRunnerExecTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name).resolve()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _runner_with(self, command: str, event: str = "PreToolUse", matcher: str = "*") -> HookRunner:
        write_settings(self.ws, {"hooks": [{"event": event, "matcher": matcher, "command": command}]})
        return HookRunner(self.ws)

    def test_exit_0_silent_pass(self):
        runner = self._runner_with("exit 0")
        (result,) = runner.fire("PreToolUse", tool="read_file")
        self.assertEqual(result[1].exit_code, 0)
        self.assertFalse(result[1].emit_feedback)

    def test_exit_1_feedback(self):
        runner = self._runner_with(PY_EXIT1)
        (result,) = runner.fire("PreToolUse", tool="read_file")
        self.assertFalse(result[1].block)
        self.assertIn("请跑 pytest", result[1].feedback)

    def test_exit_2_blocks(self):
        runner = self._runner_with(PY_EXIT2)
        (result,) = runner.fire("PreToolUse", tool="read_file")
        self.assertTrue(result[1].block)
        self.assertIn("why not", result[1].feedback)

    def test_event_and_matcher_filter(self):
        write_settings(self.ws, {
            "hooks": [{"event": "PostToolUse", "matcher": "edit_file", "command": "exit 2"}]
        })
        runner = HookRunner(self.ws)
        self.assertEqual(runner.fire("PreToolUse", tool="edit_file"), [])   # 事件不符
        self.assertEqual(runner.fire("PostToolUse", tool="read_file"), [])  # matcher 不符
        self.assertEqual(len(runner.fire("PostToolUse", tool="edit_file")), 1)


class HookLoopIntegrationTests(unittest.TestCase):
    """端到端：钩子接在真实 AgentLoop 上。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ws = self.root / "ws"
        self.ws.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _loop(self, script) -> AgentLoop:
        session = Session(self.ws, self.root / "sessions")
        cfg = Config(workspace=self.ws, session_root=self.root / "sessions",
                     auto_approve=True, stream=False)
        return AgentLoop(cfg, script, session, Approver(auto=True, console=SilentConsole()), SilentConsole())

    def test_pretooluse_block_feeds_back(self):
        write_settings(self.ws, {
            "hooks": [{"event": "PreToolUse", "matcher": "run_shell", "command": PY_EXIT2}]
        })
        llm = FakeLLM([
            {"tool": ("run_shell", {"command": "echo hi"})},
            {"text": "被钩子拦了。"},
        ])
        loop = self._loop(llm)
        loop.run("跑个命令")
        tool_msg = [m for m in loop.messages if m.get("role") == "tool"][0]
        self.assertIn("[blocked]", tool_msg["content"])
        self.assertIn("PreToolUse", tool_msg["content"])
        events = [json.loads(l) for l in loop.session.transcript.read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertTrue(any(e.get("type") == "hook" and e.get("exit_code") == 2 for e in events))

    def test_posttooluse_feedback_appended_to_result(self):
        write_settings(self.ws, {
            "hooks": [{
                "event": "PostToolUse",
                "matcher": "edit_file",
                "command": PY_EXIT1,
            }]
        })
        # matcher 只对 edit_file 生效 → write_file 不触发
        write_settings(self.ws, {
            "hooks": [{
                "event": "PostToolUse",
                "matcher": "edit_file",
                "command": PY_EXIT1,
            }]
        })
        llm = FakeLLM([
            {"tool": ("write_file", {"path": "a.txt", "content": "x"})},
            {"text": "完成。"},
        ])
        loop = self._loop(llm)
        loop.run("写文件")
        tool_msg = [m for m in loop.messages if m.get("role") == "tool"][0]
        self.assertNotIn("hook:", tool_msg["content"])

    def test_posttooluse_hint_reaches_model(self):
        """matcher 命中时，PostToolUse 的 stderr 应拼进工具结果。"""
        write_settings(self.ws, {
            "hooks": [{
                "event": "PostToolUse",
                "matcher": "write_file",
                "command": PY_EXIT1,
            }]
        })
        llm = FakeLLM([
            {"tool": ("write_file", {"path": "a.txt", "content": "x"})},
            {"text": "完成。"},
        ])
        loop = self._loop(llm)
        loop.run("写文件")
        tool_msg = [m for m in loop.messages if m.get("role") == "tool"][0]
        self.assertIn("hook: 请跑 pytest", tool_msg["content"])

    def test_no_hooks_no_overhead_path(self):
        (self.ws / ".mini-agent").mkdir(parents=True, exist_ok=True)
        settings = self.ws / ".mini-agent" / "settings.json"
        if settings.exists():
            settings.unlink()
        llm = FakeLLM([
            {"tool": ("write_file", {"path": "b.txt", "content": "y"})},
            {"text": "完成。"},
        ])
        loop = self._loop(llm)
        loop.run("写文件")
        events = [json.loads(l) for l in loop.session.transcript.read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertFalse(any(e.get("type") == "hook" for e in events))


if __name__ == "__main__":
    unittest.main(verbosity=2)
