"""Hooks 测试：加载、匹配、模板、退出码语义、零配置零开销、接入循环。

钩子命令要跨 cmd/PowerShell 之外也得稳，统一用 `python -c` 生成退出码与 stderr。
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
import unittest.mock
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
        if self.index >= len(self.script):
            raise AssertionError(
                f"FakeLLM 脚本耗尽：{len(self.script)} 步已用完，第 {self.index + 1} 次调用越界"
                f"（循环比预期多跑了一轮，查工具失败/钩子重复拦截）。最后一条消息：{str(messages[-1])[:300]}"
            )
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


class DefaultHooksTests(unittest.TestCase):
    """零配置默认钩子：特征检测、auto/on/off 语义、用户配置优先。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name).resolve()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _make_tests(self, body: str = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n") -> None:
        d = self.ws / "tests"
        d.mkdir(parents=True, exist_ok=True)
        (d / "test_x.py").write_text(body, encoding="utf-8")

    def test_no_tests_dir_no_hooks(self):
        self.assertEqual(hk.detect_default_hooks(self.ws), [])

    def test_empty_tests_dir_no_hooks(self):
        (self.ws / "tests").mkdir(parents=True, exist_ok=True)
        self.assertEqual(hk.detect_default_hooks(self.ws), [])

    @unittest.mock.patch("importlib.util.find_spec", return_value=None)
    def test_unittest_runner_when_no_pytest(self, _fs):
        self._make_tests()
        hooks = hk.detect_default_hooks(self.ws)
        self.assertEqual(len(hooks), 1)
        self.assertEqual(hooks[0].event, "Stop")
        self.assertEqual(hooks[0].source, "default")
        self.assertIn("unittest discover -s tests -q", hooks[0].command)
        self.assertIn("|| exit 2", hooks[0].command)

    @unittest.mock.patch("importlib.util.find_spec", return_value=object())
    def test_pytest_runner_when_available(self, _fs):
        self._make_tests()
        hooks = hk.detect_default_hooks(self.ws)
        self.assertIn("pytest -q", hooks[0].command)

    def test_ruff_hooks_only_when_configured_and_installed(self):
        self._make_tests()
        with unittest.mock.patch("shutil.which", return_value=None):
            self.assertEqual(len(hk.detect_default_hooks(self.ws)), 1)  # 只有 Stop
        (self.ws / "ruff.toml").write_text("line-length = 100\n", encoding="utf-8")
        with unittest.mock.patch("shutil.which", return_value="C:/bin/ruff.exe"):
            hooks = hk.detect_default_hooks(self.ws)
        post = [h for h in hooks if h.event == "PostToolUse"]
        self.assertEqual({h.matcher for h in post}, {"edit_file", "write_file"})
        self.assertTrue(all('check --quiet "{path}"' in h.command for h in post))

    def test_auto_respects_user_config(self):
        self._make_tests()
        write_settings(self.ws, {"hooks": [{"event": "Stop", "command": "echo hi"}]})
        runner = HookRunner(self.ws, default_hooks="auto")
        self.assertEqual(len(runner.hooks), 1)
        self.assertEqual(runner.hooks[0].command, "echo hi")

    def test_auto_injects_when_no_user_hooks(self):
        self._make_tests()
        with unittest.mock.patch("shutil.which", return_value=None):
            runner = HookRunner(self.ws, default_hooks="auto")
        self.assertEqual(len(runner.hooks), 1)
        self.assertEqual(runner.hooks[0].source, "default")

    def test_off_never_injects(self):
        self._make_tests()
        with unittest.mock.patch("shutil.which", return_value=None):
            runner = HookRunner(self.ws, default_hooks="off")
        self.assertEqual(runner.hooks, [])

    def test_on_appends_beside_user_hooks(self):
        self._make_tests()
        write_settings(self.ws, {"hooks": [{"event": "Stop", "command": "echo hi"}]})
        with unittest.mock.patch("shutil.which", return_value=None):
            runner = HookRunner(self.ws, default_hooks="on")
        sources = [h.source for h in runner.hooks]
        self.assertEqual(sources, ["default", "user"])

    def test_summary_marks_default(self):
        self._make_tests()
        with unittest.mock.patch("shutil.which", return_value=None):
            runner = HookRunner(self.ws, default_hooks="auto")
        self.assertIn("（默认）", runner.summary())


class DefaultStopHookLoopTests(unittest.TestCase):
    """默认 Stop 测试钩子的端到端闭环：测试失败 → 拦截停止 → 模型被迫继续修。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name).resolve()
        # 本用例假 LLM 毫秒级循环：写坏测试 → Stop 钩子 discover（写 pyc）→ edit_file 同秒改写
        # 且长度不变 → 第二次 discover 会读到陈旧 pyc（CPython 只用秒级 mtime + size 判失效，
        # CI 快机器上整个循环压在 1 秒内）→ 测试仍失败 → Stop 再拦截 → 脚本耗尽。
        # 禁写 pyc 让两次 discover 都读真实源文件（Windows 慢启动跨秒所以本机一直全绿）。
        patcher = unittest.mock.patch.dict(os.environ, {"PYTHONDONTWRITEBYTECODE": "1"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _loop(self, llm) -> AgentLoop:
        cfg = Config.load(self.ws, {"stream": False, "default_hooks": "auto"}, user_home=self.ws / "nohome")
        cfg.workspace = self.ws
        cfg.session_root = self.ws / ".mini-agent" / "sessions"
        cfg.auto_approve = True
        session = Session(cfg.workspace, cfg.session_root)
        return AgentLoop(cfg, llm, session, Approver(auto=True, console=SilentConsole()), SilentConsole())

    def test_failing_test_blocks_stop_until_model_fixes(self):
        bad = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_bad(self):\n        self.assertEqual(1, 2)\n"
        good = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_bad(self):\n        self.assertEqual(1, 1)\n"
        (self.ws / "tests").mkdir(parents=True, exist_ok=True)
        (self.ws / "tests" / "test_x.py").write_text(bad, encoding="utf-8")
        (self.ws / "broken.py").write_text("VALUE = 2\n", encoding="utf-8")
        # 第 1 步：模型直接说完成 → Stop 钩子测试失败被拦 → 追加消息要求续修
        # 第 2 步：模型修好 tests/test_x.py → 再次 Stop → 测试绿 → 允许停止
        llm = FakeLLM([
            {"text": "完成。"},
            {"tool": ("read_file", {"path": "tests/test_x.py"})},
            {"tool": ("edit_file", {"path": "tests/test_x.py",
                                    "old_string": "self.assertEqual(1, 2)",
                                    "new_string": "self.assertEqual(1, 1)"})},
            {"text": "测试已修复，全部通过。"},
        ])
        loop = self._loop(llm)
        with unittest.mock.patch("importlib.util.find_spec", return_value=None):
            answer = loop.run("把测试修绿")
        self.assertEqual(answer, "测试已修复，全部通过。")
        # 第一轮的"完成"被拦回：上下文里应有钩子回灌的继续指示
        continue_msgs = [m for m in loop.messages
                         if m.get("role") == "user" and "Stop 钩子要求继续处理" in str(m.get("content"))]
        self.assertEqual(len(continue_msgs), 1)
        events = [json.loads(l) for l in loop.session.transcript.read_text(encoding="utf-8").splitlines() if l.strip()]
        stop_hook_runs = [e for e in events if e.get("type") == "hook" and e.get("event") == "Stop"]
        self.assertTrue(any(e.get("exit_code") == 2 for e in stop_hook_runs))
        # 被拦截时 loop.messages.pop 过吗？不——Stop 拦截不 pop，只追加指示；最终回答仍是最后一条
        self.assertIn("已修改", "".join(str(m.get("content")) for m in loop.messages if m.get("role") == "tool"))


class TypeCheckHooksTests(unittest.TestCase):
    """类型检查默认钩子（v0.6.0）：探测矩阵、命令形态、输出流重定向。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name).resolve()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _hooks(self):
        with unittest.mock.patch("importlib.util.find_spec", return_value=object()), \
             unittest.mock.patch("shutil.which", return_value=None):
            return hk.detect_type_check_hooks(self.ws)

    def test_no_config_no_hooks_even_with_mypy_available(self):
        (self.ws / "app.py").write_text("x: int = 'a'\n", encoding="utf-8")
        # 无 mypy 配置：即使 mypy 可用也不注入（零开销铁律）
        with unittest.mock.patch("importlib.util.find_spec", return_value=object()):
            self.assertEqual(hk.detect_type_check_hooks(self.ws), [])
        self.assertEqual(self._hooks(), [])

    def test_mypy_ini_injects_three_hooks(self):
        (self.ws / "mypy.ini").write_text("[mypy]\n", encoding="utf-8")
        hooks = self._hooks()
        self.assertEqual(len(hooks), 3)
        posts = [h for h in hooks if h.event == "PostToolUse"]
        stop = next(h for h in hooks if h.event == "Stop")
        self.assertEqual({h.matcher for h in posts}, {"edit_file", "write_file"})
        self.assertTrue(all("--follow-imports=silent" in h.command for h in posts))
        self.assertTrue(all('1>&2' in h.command for h in posts))  # stdout→stderr 回灌关键
        self.assertIn("1>&2 || exit 2", stop.command)  # 门禁：拦截必须带诊断

    def test_pyproject_and_setup_cfg_mypy_sections_detect(self):
        (self.ws / "pyproject.toml").write_text("[tool.mypy]\nstrict = true\n", encoding="utf-8")
        self.assertEqual(len(self._hooks()), 3)
        (self.ws / "pyproject.toml").unlink()
        (self.ws / "setup.cfg").write_text("[mypy]\n", encoding="utf-8")
        self.assertEqual(len(self._hooks()), 3)

    def test_config_without_tool_unavailable_injects_nothing(self):
        (self.ws / "mypy.ini").write_text("[mypy]\n", encoding="utf-8")
        with unittest.mock.patch("importlib.util.find_spec", return_value=None), \
             unittest.mock.patch("shutil.which", return_value=None):
            self.assertEqual(hk.detect_type_check_hooks(self.ws), [])  # 配置在但 mypy 不可用：不注入

    def test_pyright_fallback_and_mypy_priority(self):
        (self.ws / "pyrightconfig.json").write_text("{}\n", encoding="utf-8")
        with unittest.mock.patch("importlib.util.find_spec", return_value=None), \
             unittest.mock.patch("shutil.which", return_value="C:/bin/pyright.cmd"):
            hooks = hk.detect_type_check_hooks(self.ws)
        self.assertEqual(len(hooks), 3)
        self.assertTrue(all("pyright" in h.command for h in hooks))
        # mypy 配置与 pyright 并存：mypy 优先
        (self.ws / "mypy.ini").write_text("[mypy]\n", encoding="utf-8")
        with unittest.mock.patch("importlib.util.find_spec", return_value=object()), \
             unittest.mock.patch("shutil.which", return_value=None):
            hooks = hk.detect_type_check_hooks(self.ws)
        self.assertTrue(all("mypy" in h.command for h in hooks))
        self.assertEqual(3, len(hooks))

    @unittest.skipUnless(importlib.util.find_spec("mypy") is not None, "本机未装 mypy")
    def test_real_mypy_posttooluse_feedback_flow(self):
        """真跑一次：诊断必须出现在 stderr（1>&2 生效），否则门禁拦了也不报。"""
        (self.ws / "mypy.ini").write_text("[mypy]\n", encoding="utf-8")
        (self.ws / "app.py").write_text(
            "def add(a: int, b: int) -> int:\n    return a + b\n\n\nx: str = add(1, 2)\n",
            encoding="utf-8")
        hooks = hk.detect_type_check_hooks(self.ws)
        post = next(h for h in hooks if h.event == "PostToolUse")
        outcome = hk.run_hook(post, self.ws, tool="edit_file", args={"path": "app.py"})
        self.assertEqual(outcome.exit_code, 1)
        self.assertFalse(outcome.block)
        self.assertIn("app.py", outcome.feedback)  # feedback 取 stderr，必须含诊断
        # 修好后放行。根因备注（全量跑偶发 exit != 0 的定位）：两次内容字节数
        # 完全相同（x: str → x: int），mypy 增量缓存按 (mtime, size) 走「未变更」
        # 快速信任路径——两次写入时间戳一旦相同就命中陈旧缓存返回旧 exit 1
        # （可用 os.utime 设回旧 mtime 100% 复现）。显式拨后 mtime 保证缓存必然
        # 失效，排除这一整类扈动。
        (self.ws / "app.py").write_text(
            "def add(a: int, b: int) -> int:\n    return a + b\n\n\nx: int = add(1, 2)\n",
            encoding="utf-8")
        fixed_stat = os.stat(self.ws / "app.py")
        os.utime(self.ws / "app.py", ns=(fixed_stat.st_atime_ns + 1_000_000_000,
                                         fixed_stat.st_mtime_ns + 1_000_000_000))
        outcome2 = hk.run_hook(post, self.ws, tool="edit_file", args={"path": "app.py"})
        self.assertEqual(outcome2.exit_code, 0)


class ReviewGateTests(unittest.TestCase):
    """自动审查门禁（v0.6.0）：auto/on/off、阈值、拦一次放行、派过 review 免检。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name).resolve()
        for i in range(3):
            (self.ws / f"mod{i}.py").write_text(f"V{i} = {i}\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _loop(self, llm, **cfg_over):
        cfg = Config.load(self.ws, {"stream": False, "default_hooks": "off"}, user_home=self.ws / "nohome")
        cfg.workspace = self.ws
        cfg.session_root = self.ws / ".mini-agent" / "sessions"
        cfg.auto_approve = True
        for key, value in cfg_over.items():
            setattr(cfg, key, value)
        session = Session(cfg.workspace, cfg.session_root)
        return AgentLoop(cfg, llm, session, Approver(auto=True, console=SilentConsole()), SilentConsole())

    def _edit_script(self, n, tail):
        # 先读后改（既有规则）；new 用 i*10+1 避免 i=0 时 old==new 被工具拒绝
        steps = []
        for i in range(n):
            steps.append({"tool": ("read_file", {"path": f"mod{i}.py"})})
        for i in range(n):
            steps.append({"tool": ("edit_file", {"path": f"mod{i}.py",
                                                "old_string": f"V{i} = {i}",
                                                "new_string": f"V{i} = {i * 10 + 1}"})})
        return steps + tail

    def test_auto_gate_blocks_then_allows(self):
        """auto：3 文件改动未审 → 首次停止被拦；无视提醒直接再停 → 放行（拦一次防死循环）。"""
        llm = FakeLLM(self._edit_script(3, [{"text": "改完了。"}, {"text": "本次改动简单，无需审查。"}]))
        loop = self._loop(llm)
        answer = loop.run("把三个文件都改一遍")
        self.assertEqual(answer, "本次改动简单，无需审查。")
        gates = [m for m in loop.messages if m.get("role") == "user" and "[auto-review]" in str(m.get("content"))]
        self.assertEqual(len(gates), 1)  # 只拦一次
        self.assertIn("mod0.py", gates[0]["content"])
        events = [json.loads(l) for l in loop.session.transcript.read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertTrue(any(e.get("type") == "hook_stop_continue" and "[auto-review]" in e.get("hint", "")
                            for e in events))

    def test_below_threshold_no_gate(self):
        llm = FakeLLM(self._edit_script(2, [{"text": "小改动完成。"}]))
        loop = self._loop(llm)
        answer = loop.run("改两个文件")
        self.assertEqual(answer, "小改动完成。")
        self.assertFalse(any("[auto-review]" in str(m.get("content")) for m in loop.messages))

    def test_reviewed_session_skips_gate(self):
        llm = FakeLLM(self._edit_script(3, [{"text": "改完了，已派 review。"}]))
        loop = self._loop(llm)
        loop.reviewed_this_session = True  # 等价于派过 task(review) 成功
        answer = loop.run("改三个文件")
        self.assertEqual(answer, "改完了，已派 review。")
        self.assertFalse(any("[auto-review]" in str(m.get("content")) for m in loop.messages))

    def test_off_never_blocks(self):
        llm = FakeLLM(self._edit_script(3, [{"text": "不审查直接完成。"}]))
        loop = self._loop(llm, auto_review="off")
        answer = loop.run("改三个文件")
        self.assertEqual(answer, "不审查直接完成。")
        self.assertFalse(any("[auto-review]" in str(m.get("content")) for m in loop.messages))

    def test_on_mode_single_file_change_gates(self):
        llm = FakeLLM(self._edit_script(1, [{"text": "就改了一处。"}, {"text": "好的，补一个 review。"}]))
        loop = self._loop(llm, auto_review="on")
        answer = loop.run("改一个文件")
        self.assertEqual(answer, "好的，补一个 review。")
        self.assertTrue(any("[auto-review]" in str(m.get("content")) for m in loop.messages))

    def test_threshold_configurable(self):
        # threshold=2：改两个文件即拦（第一条"完成"被门禁拦回，第二条收尾）
        llm = FakeLLM(self._edit_script(2, [{"text": "两个文件，改完了。"}, {"text": "不需要审查，改动很小。"}]))
        loop = self._loop(llm, auto_review_files=2)
        answer = loop.run("改两个文件")
        self.assertEqual(answer, "不需要审查，改动很小。")
        self.assertTrue(any("[auto-review]" in str(m.get("content")) for m in loop.messages))


if __name__ == "__main__":
    unittest.main(verbosity=2)
