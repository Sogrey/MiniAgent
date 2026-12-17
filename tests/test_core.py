from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from agmind import cli, context, memory, tools
from agmind.config import Config, save_user_config
from agmind.llm import LLMResponse
from agmind.loop import AgentLoop, Approver
from agmind.policy import Policy
from agmind.providers import ProviderError
from agmind.session import Session, recent_other


class SilentConsole:
    def text(self, chunk): pass
    def reasoning(self, chunk): pass
    def tool_call(self, name, desc): pass
    def tool_result(self, ok, summary): pass
    def info(self, text): pass
    def error(self, text): pass


class SanityTests(unittest.TestCase):
    """所有模块必须可导入可解析——REPL 入口不进测试网也要保语法。"""

    def test_all_modules_compile(self):
        import ast
        import agmind

        pkg_dir = Path(agmind.__file__).parent
        modules = sorted(pkg_dir.glob("*.py"))
        self.assertGreater(len(modules), 10)
        for path in modules:
            with self.subTest(module=path.name):
                ast.parse(path.read_text(encoding="utf-8"))


class Env:
    def __init__(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.workspace = self.root / "ws"
        self.workspace.mkdir()
        self.session = Session(self.workspace, self.root / "sessions")
        self.policy = Policy(self.workspace, auto_approve=True, deny_globs=["**/.env", "**/.ssh/**"])
        self.session.policy = self.policy
        self.cfg = Config(workspace=self.workspace, session_root=self.root / "sessions", auto_approve=True)
        self.ctx = tools.ToolContext(workspace=self.workspace, session=self.session, config=self.cfg)

    def close(self) -> None:
        self.tmp.cleanup()


class PolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = Env()

    def tearDown(self) -> None:
        self.env.close()

    def test_deny_secret_file(self):
        decision = self.env.policy.check("read_file", {"path": ".env"})
        self.assertFalse(decision.allowed)
        self.assertTrue(decision.hard_deny)

    def test_deny_outside_workspace(self):
        decision = self.env.policy.check("read_file", {"path": "../secret.txt"})
        self.assertFalse(decision.allowed)

    def test_read_only_blocks_write(self):
        policy = Policy(self.env.workspace, read_only=True, auto_approve=True)
        decision = policy.check("write_file", {"path": "a.txt", "content": "x"})
        self.assertFalse(decision.allowed)
        self.assertTrue(decision.hard_deny)

    def test_write_requires_approval_by_default(self):
        policy = Policy(self.env.workspace)
        decision = policy.check("write_file", {"path": "a.txt", "content": "x"})
        self.assertTrue(decision.allowed)
        self.assertTrue(decision.requires_approval)

    def test_high_risk_shell_always_asks(self):
        policy = Policy(self.env.workspace, auto_approve=True)
        decision = policy.check("run_shell", {"command": "git push --force origin main"})
        self.assertTrue(decision.allowed)
        self.assertTrue(decision.requires_approval)
        self.assertTrue(decision.high_risk)

    def test_hard_deny_shell(self):
        decision = self.env.policy.check("run_shell", {"command": "shutdown /s"})
        self.assertFalse(decision.allowed)


class ToolTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = Env()

    def tearDown(self) -> None:
        self.env.close()

    def test_write_read_edit(self):
        result = tools.execute(self.env.ctx, "write_file", {"path": "src/a.py", "content": "x = 1\ny = 2\n"})
        self.assertTrue(result.ok, result.content)

        result = tools.execute(self.env.ctx, "read_file", {"path": "src/a.py"})
        self.assertIn("1| x = 1", result.content)
        self.assertTrue(self.env.session.was_read(self.env.workspace / "src/a.py"))

        result = tools.execute(
            self.env.ctx, "edit_file", {"path": "src/a.py", "old_string": "y = 2", "new_string": "y = 3"}
        )
        self.assertTrue(result.ok, result.content)
        self.assertIn("y = 3", (self.env.workspace / "src/a.py").read_text(encoding="utf-8"))

    def test_undo_deletes_newly_created_file(self):
        """新建文件也记检查点（existed=False）：/undo 可删除它，/rewind code 不会漏。"""
        result = tools.execute(self.env.ctx, "write_file", {"path": "fresh.py", "content": "x = 1\n"})
        self.assertTrue(result.ok)
        self.assertTrue((self.env.workspace / "fresh.py").exists())
        message = self.env.session.undo_last()
        self.assertIn("已删除新建文件", message)
        self.assertFalse((self.env.workspace / "fresh.py").exists())

    def test_edit_requires_prior_read(self):
        (self.env.workspace / "b.py").write_text("a = 1\n", encoding="utf-8")
        result = tools.execute(
            self.env.ctx, "edit_file", {"path": "b.py", "old_string": "a = 1", "new_string": "a = 2"}
        )
        self.assertFalse(result.ok)
        self.assertIn("必须先读取", result.content)

    def test_edit_requires_unique_match(self):
        path = self.env.workspace / "c.py"
        path.write_text("x=1\nx=1\n", encoding="utf-8")
        tools.execute(self.env.ctx, "read_file", {"path": "c.py"})
        result = tools.execute(self.env.ctx, "edit_file", {"path": "c.py", "old_string": "x=1", "new_string": "x=2"})
        self.assertFalse(result.ok)
        self.assertIn("不唯一", result.content)

    def test_write_broken_python_fails_verify(self):
        """写后快检：坏语法立刻回灌 [verify] 行，不用等 REPL 启动才发现。"""
        result = tools.execute(
            self.env.ctx, "write_file",
            {"path": "broken.py", "content": "def f(:\n    pass\n"},
        )
        self.assertTrue(result.ok)  # 文件确实写入了
        self.assertIn("[verify] 语法检查失败", result.content)
        self.assertFalse(result.meta.get("verify_ok"))

    def test_edit_broken_python_fails_verify(self):
        path = self.env.workspace / "good.py"
        path.write_text("value = 1\n", encoding="utf-8")
        tools.execute(self.env.ctx, "read_file", {"path": "good.py"})
        result = tools.execute(
            self.env.ctx, "edit_file",
            {"path": "good.py", "old_string": "1", "new_string": "1 def("},
        )
        self.assertTrue(result.ok)
        self.assertIn("[verify] 语法检查失败", result.content)

    def test_good_python_and_non_python_pass_silently(self):
        result = tools.execute(
            self.env.ctx, "write_file", {"path": "fine.py", "content": "x = [i for i in range(3)]\n"}
        )
        self.assertNotIn("[verify]", result.content)
        self.assertTrue(result.meta.get("verify_ok"))
        result = tools.execute(
            self.env.ctx, "write_file", {"path": "note.md", "content": "# 没有语法检查\n"}
        )
        self.assertNotIn("[verify]", result.content)

    def test_broken_json_fails_verify(self):
        result = tools.execute(
            self.env.ctx, "write_file", {"path": "cfg.json", "content": "{\"name\": "}
        )
        self.assertIn("[verify] JSON 解析失败", result.content)

    def test_broken_toml_fails_verify(self):
        import sys as _sys
        if _sys.version_info < (3, 11):
            self.skipTest("3.10 无 tomllib")
        result = tools.execute(
            self.env.ctx, "write_file", {"path": "p.toml", "content": "[table\nbroken"}
        )
        self.assertIn("[verify] TOML 解析失败", result.content)

    def test_valid_json_toml_pass_silently(self):
        result = tools.execute(
            self.env.ctx, "write_file",
            {"path": "ok.json", "content": "{\"a\": 1}"},
        )
        self.assertNotIn("[verify]", result.content)
        result = tools.execute(
            self.env.ctx, "write_file",
            {"path": "ok.toml", "content": "[section]\nkey = \"v\"\n"},
        )
        self.assertNotIn("[verify]", result.content)

    def test_grep_and_list(self):
        (self.env.workspace / "src").mkdir()
        (self.env.workspace / "src" / "app.ts").write_text("export const answer = 42\n", encoding="utf-8")
        result = tools.execute(self.env.ctx, "grep", {"pattern": "answer\\s*=", "path": "."})
        self.assertTrue(result.ok, result.content)
        self.assertIn("app.ts", result.content)

        result = tools.execute(self.env.ctx, "list_files", {"pattern": "**/*.ts"})
        self.assertIn("app.ts", result.content)

    def test_shell_echo(self):
        result = tools.execute(self.env.ctx, "run_shell", {"command": "echo hello-agmind"})
        self.assertTrue(result.ok, result.content)
        self.assertIn("hello-agmind", result.content)

    def test_todo(self):
        result = tools.execute(
            self.env.ctx,
            "todo_write",
            {"items": [{"content": "读代码", "status": "completed"}, {"content": "改代码", "status": "in_progress"}]},
        )
        self.assertTrue(result.ok, result.content)
        self.assertIn("[x] 读代码", result.content)
        self.assertTrue((self.env.session.dir / "todo.json").is_file())


class ConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name).resolve()
        # 用户级配置隔离：绝不读真机 ~/.agmind，避免测试被本机配置污染
        self.home = self.ws / "home"
        self.user_file = self.home / ".agmind" / "config.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _load(self) -> Config:
        return Config.load(self.ws, user_home=self.home)

    def _write(self, path: Path, data: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def test_config_at_root(self):
        (self.ws / "config.json").write_text(
            json.dumps({"model": "test-model", "api_key": ""}), encoding="utf-8"
        )
        cfg = self._load()
        self.assertEqual(cfg.model, "test-model")

    def test_legacy_agent_dir_fallback(self):
        self._write(self.ws / ".agent" / "config.json", {"model": "legacy-model"})
        cfg = self._load()
        self.assertEqual(cfg.model, "legacy-model")

    def test_root_config_wins_over_legacy(self):
        self._write(self.ws / ".agent" / "config.json", {"model": "legacy"})
        self._write(self.ws / "config.json", {"model": "root"})
        cfg = self._load()
        self.assertEqual(cfg.model, "root")

    def test_user_config_used_without_workspace_config(self):
        """全局安装后任意目录可启动：无项目配置时读用户级。"""
        self._write(self.user_file, {"model": "user-model", "api_key": "user-key"})
        cfg = self._load()
        self.assertEqual(cfg.model, "user-model")
        self.assertEqual(cfg.api_key, "user-key")
        self.assertEqual(cfg.config_files, [self.user_file])

    def test_workspace_config_overrides_user_per_key(self):
        """项目只写 model，也应继承用户级的 base_url（按字段合并）。"""
        self._write(self.user_file, {"model": "user", "base_url": "https://user.example/v1"})
        self._write(self.ws / "config.json", {"model": "root"})
        cfg = self._load()
        self.assertEqual(cfg.model, "root")
        self.assertEqual(cfg.base_url, "https://user.example/v1")
        self.assertEqual(cfg.config_files, [self.user_file, self.ws / "config.json"])

    def test_user_config_wins_over_legacy(self):
        self._write(self.user_file, {"model": "user-model"})
        self._write(self.ws / ".agent" / "config.json", {"model": "legacy-model"})
        cfg = self._load()
        self.assertEqual(cfg.model, "user-model")

    def test_legacy_user_dir_name_still_read(self):
        """兼容 roadmap 早期写法 ~/.agmind/config.json。"""
        old = self.home / ".agmind" / "config.json"
        self._write(old, {"model": "old-dir-model"})
        cfg = self._load()
        self.assertEqual(cfg.model, "old-dir-model")

    def test_explicit_config_path_does_not_merge_user(self):
        """--config 是所见即所得：只读指定文件，不偷偷叠加用户级。"""
        self._write(self.user_file, {"model": "user"})
        explicit = self.ws / "explicit.json"
        self._write(explicit, {"model": "explicit"})
        cfg = Config.load(self.ws, config_path=explicit, user_home=self.home)
        self.assertEqual(cfg.model, "explicit")
        self.assertEqual(cfg.config_files, [explicit])

    def test_save_user_config_roundtrip(self):
        path = save_user_config({"base_url": "https://saved.example/v1", "model": "saved", "api_key": "sk-x"}, home=self.home)
        self.assertEqual(path, self.user_file)
        self.assertTrue(path.is_file())
        cfg = self._load()
        self.assertEqual(cfg.model, "saved")
        self.assertEqual(cfg.base_url, "https://saved.example/v1")
        self.assertEqual(cfg.api_key, "sk-x")

    def test_missing_key_guides_init(self):
        cfg = Config(workspace=self.ws)
        with self.assertRaises(SystemExit) as ctx:
            cfg.require_api_key()
        message = str(ctx.exception)
        self.assertIn("--init", message)
        self.assertIn("agmind_API_KEY", message)
        self.assertIn("config.example.json", message)


class InitCommandTests(unittest.TestCase):
    """--init 首启引导：交互写用户级配置；已有配置不阻塞向导（进门无确认）。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name).resolve()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_init_writes_user_config(self):
        # 厂商向导：菜单选 1（天翼AI）→ base_url 回车取默认 → 模型回车取默认
        with patch("builtins.input", side_effect=["1", "", ""]), \
             patch("agmind.cli._prompt_api_key", return_value="sk-test"), \
             patch("agmind.cli.fetch_models", return_value=["Xing4.1-Preview", "tele-chat"]), \
             redirect_stdout(io.StringIO()):
            code = cli.init_config(home=self.home)
        self.assertEqual(code, 0)
        path = self.home / ".agmind" / "config.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["provider"], "teleai")
        entries = {e["id"]: e for e in data["providers"]}  # 落盘为数组（每条带 id）
        self.assertEqual(entries["teleai"], {
            "id": "teleai",
            "base_url": "https://api-maas.teleai.com.cn/v1",
            "api_key": "sk-test",
            "model": "Xing4.1-Preview",
        })

    def test_init_existing_file_no_entry_confirm(self):
        """进门不再有确认：已有配置文件直接进厂商菜单（第五轮反馈删旧确认），
        且合并写入时保留其他顶层设置。"""
        path = self.home / ".agmind" / "config.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"max_turns": 8}), encoding="utf-8")
        with patch("builtins.input", side_effect=["1", "", ""]), \
             patch("agmind.cli._prompt_api_key", return_value="sk-test"), \
             patch("agmind.cli.fetch_models", return_value=["Xing4.1-Preview"]), \
             redirect_stdout(io.StringIO()) as out:
            code = cli.init_config(home=self.home)
        self.assertEqual(code, 0)
        self.assertNotIn("[y]继续", out.getvalue())  # 旧进门确认不再出现
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["provider"], "teleai")
        self.assertEqual(data["max_turns"], 8)  # 其他顶层设置保留

    def test_init_blank_key_stays_out_of_file(self):
        with patch("builtins.input", side_effect=["ollama", "", ""]), \
             patch("agmind.cli._prompt_api_key", return_value=""), \
             patch("agmind.cli.fetch_models", side_effect=ProviderError("连接失败：offline")), \
             redirect_stdout(io.StringIO()):
            code = cli.init_config(home=self.home)  # 选 ollama（Ollama 本地）：Key 留空不落盘
            # 按预设 id 选而非序号：菜单顺序调整（anthropic 前移）不该让本条用例失效
        self.assertEqual(code, 0)
        data = json.loads((self.home / ".agmind" / "config.json").read_text(encoding="utf-8"))
        entries = {e["id"]: e for e in data["providers"]}
        self.assertNotIn("api_key", entries["ollama"])
        self.assertEqual(data["provider"], "ollama")


class ContextTests(unittest.TestCase):
    def test_truncate_keeps_both_ends(self):
        text = "A" * 1000 + "MIDDLE" + "B" * 1000
        out = context.truncate_text(text, 300)
        self.assertLess(len(out), 400)
        self.assertIn("省略", out)
        self.assertTrue(out.startswith("A"))
        self.assertTrue(out.endswith("B"))

    def test_compact_preserves_task_and_tail(self):
        messages = [{"role": "system", "content": "sys"}]
        messages.append({"role": "user", "content": "原始任务：把 auth 改成 JWT"})
        for i in range(12):
            messages.append(
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"id": f"c{i}", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"a.py"}'}}
                    ],
                }
            )
            messages.append({"role": "tool", "tool_call_id": f"c{i}", "content": "内容" * 400})
        messages.append({"role": "user", "content": "最后一条：继续"})

        new, info = context.compact(messages, keep_recent_tokens=200)
        self.assertTrue(info["compacted"])
        self.assertLess(len(new), len(messages))
        self.assertEqual(new[0]["role"], "system")
        self.assertEqual(new[1]["content"], "原始任务：把 auth 改成 JWT")
        self.assertEqual(new[-1]["content"], "最后一条：继续")
        # 不允许出现没有结果的 tool_call
        pending = set()
        for msg in new:
            if msg.get("role") == "assistant" and msg.get("tool_calls"):
                pending = {c["id"] for c in msg["tool_calls"]}
            elif msg.get("role") == "tool":
                pending.discard(msg["tool_call_id"])
        self.assertEqual(pending, set())

    def test_sanitize_drops_orphan_tool_result(self):
        messages = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "u"},
            {"role": "tool", "tool_call_id": "nope", "content": "orphan"},
            {"role": "assistant", "content": "ok"},
        ]
        cleaned = context.sanitize(messages)
        self.assertFalse(any(m.get("role") == "tool" for m in cleaned))

    def test_summarize_unit_pairs_results_by_call_id(self):
        """批量调用的结果预览按 tool_call_id 配对，不能共享第一条。"""
        messages = [
            {"role": "assistant", "tool_calls": [
                {"id": "ca", "type": "function",
                 "function": {"name": "read_file", "arguments": '{"path":"a.py"}'}},
                {"id": "cb", "type": "function",
                 "function": {"name": "read_file", "arguments": '{"path":"b.py"}'}},
            ]},
            {"role": "tool", "tool_call_id": "ca", "content": "A 的内容"},
            {"role": "tool", "tool_call_id": "cb", "content": "B 的内容"},
        ]
        (unit,) = context.split_units(messages)
        line = context._summarize_unit(unit)
        self.assertIn("read_file(a.py) -> A 的内容", line)
        self.assertIn("read_file(b.py) -> B 的内容", line)


class FakeLLM:
    """按脚本产出事件，用来在无网络环境下验证整个循环。"""

    def __init__(self, script):
        self.script = list(script)
        self.index = 0

    def stream(self, messages, tools=None):
        if self.index >= len(self.script):
            raise AssertionError(
                f"FakeLLM 脚本耗尽：{len(self.script)} 步已用完，第 {self.index + 1} 次调用越界"
                f"（循环比预期多跑了一轮，查工具失败/钩子重复拦截）。最后一条消息：{str(messages[-1])[:300]}"
            )
        step = self.script[self.index]
        self.index += 1
        if "calls" in step:
            calls = []
            for i, (name, args) in enumerate(step["calls"]):
                calls.append({
                    "id": f"call_{self.index}_{i}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
                })
            yield {"type": "done", "response": LLMResponse(tool_calls=calls)}
        elif "tool" in step:
            name, args = step["tool"]
            yield {
                "type": "done",
                "response": LLMResponse(
                    tool_calls=[
                        {
                            "id": f"call_{self.index}",
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
                        }
                    ]
                ),
            }
        else:
            yield {"type": "text", "text": step["text"]}
            yield {"type": "done", "response": LLMResponse(content=step["text"])}

    def chat(self, messages, tools=None):
        raise NotImplementedError


class LoopTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = Env()

    def tearDown(self) -> None:
        self.env.close()

    def test_interrupt_rolls_back_and_reports_prompt(self):
        """中断续跑（④）：Ctrl-C → messages 回滚到轮前 + 会话留 interrupt 事件 + 带出 prompt。"""
        from agmind.loop import InterruptedTurn

        llm = FakeLLM([{"calls": [("read_file", {"path": "f.py"})]}, {"text": "done"}])
        # 第一次模型调用就打断：轮次整体未完成
        with unittest.mock.patch.object(type(llm), "stream", side_effect=KeyboardInterrupt):
            loop = AgentLoop(
                self.env.cfg, llm, self.env.session,
                Approver(auto=True, console=SilentConsole()), SilentConsole(),
            )
            with self.assertRaises(InterruptedTurn) as ctx:
                loop.run("把这四个文件都读一遍")
        self.assertEqual(ctx.exception.prompt, "把这四个文件都读一遍")
        # messages 回滚到轮前：用户消息已被移除
        self.assertFalse(any(m.get("role") == "user" for m in loop.messages))
        events = [json.loads(line) for line in self.env.session.dir.joinpath("transcript.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertIn("interrupt", [e.get("type") for e in events])

    def test_parallel_reads_keep_result_order(self):
        """批量读类调用并行执行：tool 结果与 tool_calls 的 id 顺序一致。"""
        files = {f"f{i}.py": f"value_{i} = {i}\n" for i in range(4)}
        for name, text in files.items():
            (self.env.workspace / name).write_text(text, encoding="utf-8")
        llm = FakeLLM(
            [
                {"calls": [(f"read_file", {"path": f"f{i}.py"}) for i in range(4)]},
                {"text": "读完了。"},
            ]
        )
        loop = AgentLoop(
            self.env.cfg, llm, self.env.session,
            Approver(auto=True, console=SilentConsole()), SilentConsole(),
        )
        loop.run("把这四个文件都读一遍")
        tool_msgs = [m for m in loop.messages if m.get("role") == "tool"]
        self.assertEqual(len(tool_msgs), 4)
        # 每个 tool_call_id 对应的文件内容正确（并行不串结果）
        callsById = {}
        for m in loop.messages:
            for c in m.get("tool_calls") or []:
                callsById[c["id"]] = json.loads(c["function"]["arguments"]).get("path")
        for msg in tool_msgs:
            path = Path(callsById[msg["tool_call_id"]]).name
            expected = files[path].strip()
            self.assertIn(expected, msg["content"], f"{path} 的结果串了")

    def test_write_tools_not_parallelized(self):
        """一批里混入写/命令类：不进并行路径（串行执行，无竞态）。"""
        llm = FakeLLM(
            [
                {"calls": [
                    ("write_file", {"path": "a.txt", "content": "1"}),
                    ("write_file", {"path": "b.txt", "content": "2"}),
                    ("run_shell", {"command": "echo hi"}),
                ]},
                {"text": "done"},
            ]
        )
        loop = AgentLoop(
            self.env.cfg, llm, self.env.session,
            Approver(auto=True, console=SilentConsole()), SilentConsole(),
        )
        loop.run("干三件事")
        self.assertTrue((self.env.workspace / "a.txt").exists())
        self.assertTrue((self.env.workspace / "b.txt").exists())
        tool_msgs = [m for m in loop.messages if m.get("role") == "tool"]
        self.assertEqual(len(tool_msgs), 3)

    def test_single_call_stays_serial(self):
        """单条调用不进线程池（开销不值当，路径也不变）。"""
        llm = FakeLLM(
            [
                {"tool": ("read_file", {"path": "solo.py"})},
                {"text": "ok"},
            ]
        )
        (self.env.workspace / "solo.py").write_text("x = 1\n", encoding="utf-8")
        loop = AgentLoop(
            self.env.cfg, llm, self.env.session,
            Approver(auto=True, console=SilentConsole()), SilentConsole(),
        )
        loop.run("读 solo.py")
        tool_msgs = [m for m in loop.messages if m.get("role") == "tool"]
        self.assertEqual(len(tool_msgs), 1)
        self.assertIn("x = 1", tool_msgs[0]["content"])

    def test_end_to_end_loop_writes_file(self):
        llm = FakeLLM(
            [
                {"tool": ("write_file", {"path": "hello.txt", "content": "hi"})},
                {"text": "已创建 hello.txt，内容为 hi。"},
            ]
        )
        loop = AgentLoop(
            self.env.cfg,
            llm,
            self.env.session,
            Approver(auto=True, console=SilentConsole()),
            SilentConsole(),
        )
        answer = loop.run("创建 hello.txt，内容写 hi")

        self.assertIn("已创建", answer)
        self.assertEqual((self.env.workspace / "hello.txt").read_text(encoding="utf-8"), "hi")
        roles = [m["role"] for m in loop.messages]
        self.assertEqual(roles[:5], ["system", "user", "assistant", "tool", "assistant"])
        self.assertTrue(self.env.session.transcript.is_file())
        self.assertTrue(self.env.session.messages_file.is_file())

    def test_denied_tool_returns_message_not_crash(self):
        llm = FakeLLM(
            [
                {"tool": ("read_file", {"path": ".env"})},
                {"text": "无法读取该文件。"},
            ]
        )
        loop = AgentLoop(
            self.env.cfg,
            llm,
            self.env.session,
            Approver(auto=True, console=SilentConsole()),
            SilentConsole(),
        )
        answer = loop.run("读一下 .env")
        self.assertIn("无法读取", answer)
        tool_msg = [m for m in loop.messages if m.get("role") == "tool"][0]
        self.assertIn("[denied]", tool_msg["content"])

    def test_undo_restores_previous_content(self):
        path = self.env.workspace / "x.txt"
        path.write_text("old", encoding="utf-8")
        self.env.session.checkpoint(path)
        path.write_text("new", encoding="utf-8")
        message = self.env.session.undo_last()
        self.assertIn("已恢复", message)
        self.assertIn("（已全部回滚）", message)
        self.assertEqual(path.read_text(encoding="utf-8"), "old")

    def test_undo_invalidates_read_marker(self):
        """undo 回滚后已读标记失效：过时印象不能当续改依据，必须重新 read。"""
        path = self.env.workspace / "r.py"
        path.write_text("v1", encoding="utf-8")
        self.env.session.mark_read(path)
        self.env.session.checkpoint(path)
        path.write_text("v2", encoding="utf-8")
        self.assertTrue(self.env.session.was_read(path))
        self.env.session.undo_last()
        self.assertFalse(self.env.session.was_read(path))

    def test_rewind_rolled_items_are_structured(self):
        """rewind 返回结构化回滚清单（action+path），供 /fork go 展示与模型提示共用。"""
        s = self.env.session
        a = self.env.workspace / "u.py"
        a.write_text("1", encoding="utf-8")
        s.save_turn_snapshot([{"role": "system", "content": "s"}], 1, "任务一")
        s.checkpoint(a); a.write_text("2", encoding="utf-8")
        outcome = s.rewind(1, with_files=True)
        self.assertTrue(outcome["ok"])
        self.assertEqual(outcome["rolled"], [{"action": "恢复", "path": str(a.resolve())}])

    def test_list_checkpoints_panel(self):
        """检查点面板：列出本会话全部写操作，相对路径 + 覆盖/新建。"""
        (self.env.workspace / "sub").mkdir(exist_ok=True)
        a = self.env.workspace / "sub" / "a.py"
        a.write_text("old", encoding="utf-8")
        self.env.session.checkpoint(a)
        b = self.env.workspace / "b.txt"  # 不存在 → 新建
        self.env.session.checkpoint(b)
        records = self.env.session.list_checkpoints()
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["path"], "sub/a.py")
        self.assertTrue(records[0]["existed"])
        self.assertEqual(records[1]["path"], "b.txt")
        self.assertFalse(records[1]["existed"])

    def test_recent_other_finds_session_within_window(self):
        """启动提示：24h 内的其它会话可被发现，过期/排除的不出现。"""
        import time as _time

        root = self.env.session.root
        other = root / "20261211-100000-abcd"
        other.mkdir(parents=True)
        hit = recent_other(root, exclude=self.env.session.id)
        self.assertEqual(hit["id"], "20261211-100000-abcd")
        # 排除指定会话后不再返回它（剩下的是 Env 自建会话）
        self.assertNotEqual((recent_other(root, exclude="20261211-100000-abcd") or {}).get("id"), "20261211-100000-abcd")
        # 过期窗口外不提示
        old_ts = _time.time() - 48 * 3600
        _touch = root / "20200101-000000-oldd"
        _touch.mkdir(parents=True, exist_ok=True)
        import os as _os
        _os.utime(_touch, (old_ts, old_ts))
        _os.utime(other, (old_ts, old_ts))
        self.assertIsNone(recent_other(root, exclude=self.env.session.id, within_hours=24))

    def test_turn_snapshot_tree_and_rewind(self):
        """对话轮次快照：/tree 节点齐全；/rewind 回对话；/rewind code 连文件反向重放。"""
        s = self.env.session

        def msgs(n):
            return [{"role": "system", "content": "sys"},
                    {"role": "user", "content": f"任务{n}"},
                    {"role": "assistant", "content": f"答复{n}"}]

        # 轮 1：修改已有文件；轮 2：新建文件；轮 3：再修改
        a = self.env.workspace / "a.py"
        a.write_text("v1\n", encoding="utf-8")
        s.save_turn_snapshot(msgs(0), 1, "第一轮任务")
        s.checkpoint(a); a.write_text("v2\n", encoding="utf-8")

        s.save_turn_snapshot(msgs(1), 2, "第二轮任务")
        b = self.env.workspace / "b_new.py"
        s.checkpoint(b); b.write_text("new\n", encoding="utf-8")

        s.save_turn_snapshot(msgs(2), 3, "第三轮任务")
        s.checkpoint(a); a.write_text("v3\n", encoding="utf-8")

        # /tree：3 个节点，各自统计该轮写操作数
        rows = s.list_turns()
        self.assertEqual([r["turn"] for r in rows], [1, 2, 3])
        self.assertEqual([r["writes"] for r in rows], [1, 1, 1])
        self.assertEqual(rows[0]["preview"], "第一轮任务")

        # 回退到第 2 轮开始前（v2 状态、b 未建），文件与对话一并回滚
        outcome = s.rewind(2, with_files=True)
        self.assertTrue(outcome["ok"])
        self.assertEqual(a.read_text(encoding="utf-8"), "v2\n")   # v3 撤销
        self.assertFalse(b.exists())                               # 新建文件删除
        self.assertEqual(len(s.list_checkpoints()), 1)
        # 回退后再看：该轮及其后的节点已清掉（连续 /rewind 可逐步往回走）
        self.assertEqual([r["turn"] for r in s.list_turns()], [1])
        # messages 恢复为快照内容
        self.assertEqual(outcome["messages"][1]["content"], "任务1")
        # 再撤销一步：回到第 1 轮前，第 1 轮的修改（v1→v2）也回滚
        outcome = s.rewind(1, with_files=True)
        self.assertTrue(outcome["ok"])
        self.assertEqual(a.read_text(encoding="utf-8"), "v1\n")
        self.assertEqual(s.list_turns(), [])

        # 只回对话不动文件：另一次写入后回到对话、文件保留
        s.checkpoint(a); a.write_text("v4\n", encoding="utf-8")
        s.save_turn_snapshot(msgs(3), 4, "第四轮任务")
        outcome = s.rewind(4, with_files=False)
        self.assertTrue(outcome["ok"])
        self.assertEqual(a.read_text(encoding="utf-8"), "v4\n")   # 文件未回滚
        # 回退到不存在的轮次
        outcome = s.rewind(99, with_files=False)
        self.assertFalse(outcome["ok"])

    def test_turn_snapshot_rolling_limit(self):
        s = self.env.session
        for i in range(1, 35):
            s.save_turn_snapshot([{"role": "system", "content": "s"}], i, f"轮{i}")
        snaps = list((s.dir / "turns").glob("*.json"))
        self.assertEqual(len(snaps), 30)  # 只留最近 30 份

    def test_resume_messages(self):
        self.env.session.save_messages([{"role": "system", "content": "s"}, {"role": "user", "content": "u"}])
        again = Session(self.env.workspace, self.env.session.root, self.env.session.id)
        self.assertEqual(again.load_messages()[-1]["content"], "u")

    def test_cross_session_memory_roundtrip(self):
        """跨对话记忆：会话 1 追加的要点，会话 2 的系统提示里能读到。"""
        llm = FakeLLM(
            [
                {"tool": ("memory_append", {"text": "本项目构建必须用 pnpm"})},
                {"text": "已记录。"},
            ]
        )
        loop = AgentLoop(
            self.env.cfg,
            llm,
            self.env.session,
            Approver(auto=True, console=SilentConsole()),
            SilentConsole(),
        )
        loop.run("记住这个项目的构建命令")
        self.assertIn("pnpm", memory.read_memory(self.env.workspace))

        # 换一个新 AgentLoop（模拟新对话），系统提示应带上这条记忆
        loop2 = AgentLoop(
            self.env.cfg,
            FakeLLM([{"text": "我知道要用 pnpm。"}]),
            self.env.session,
            Approver(auto=True, console=SilentConsole()),
            SilentConsole(),
        )
        self.assertIn("pnpm", loop2.build_system_prompt())

    def test_session_log_incremental_persist(self):
        """每轮落盘：log_turn 后文件立刻有内容，强杀最多丢当前轮。"""
        slog = memory.SessionLog(self.env.workspace, "test-session")
        turn = [
            {"role": "user", "content": "把超时改成 60"},
            {"role": "assistant", "tool_calls": [
                {"id": "c1", "type": "function",
                 "function": {"name": "edit_file", "arguments": '{"path":"c.py"}'}}
            ]},
            {"role": "tool", "tool_call_id": "c1", "content": "已替换"},
        ]
        self.assertTrue(slog.log_turn(turn))
        log_file = memory.log_dir(self.env.workspace) / f"{datetime.now():%Y-%m-%d}.md"
        text = log_file.read_text(encoding="utf-8")  # close 之前就已在盘上
        self.assertIn("test-session", text)
        self.assertIn("把超时改成 60", text)
        self.assertIn("edit_file(c.py)", text)
        self.assertNotIn("已替换", text)  # 不记工具结果预览（反流水账）

        slog.close(turn + [{"role": "assistant", "content": "已改完，超时现在是 60。"}],
                   {"total_tokens": 42})
        text = log_file.read_text(encoding="utf-8")
        self.assertIn("- 结果: 已改完", text)
        self.assertIn("- tokens: 42", text)

        # 注入路径：新对话的系统提示应包含近期会话日志
        loop = AgentLoop(
            self.env.cfg,
            FakeLLM([{"text": "ok"}]),
            self.env.session,
            Approver(auto=True, console=SilentConsole()),
            SilentConsole(),
        )
        self.assertIn("把超时改成 60", loop.build_system_prompt())


    def test_chatter_is_rejected_from_memory(self):
        """闲聊不进长期记忆：拒收并提示标准。"""
        for chatter in (
            "你好", "好的", "嗯嗯", "ok", "okay", "谢谢", "continue", "done",
            "测试", "hello", "/help", "在吗", "你是谁", "辛苦了",
        ):
            note = memory.append_to_memory(self.env.workspace, chatter)
            self.assertIn("拒绝", note, chatter)
        # 有信息量的内容不受误伤
        note = memory.append_to_memory(self.env.workspace, "CI 里 pnpm install 会缺 3 个依赖，必须 pnpm fetch 先取")
        self.assertIn("已记入", note)
        self.assertFalse(memory.memory_file(self.env.workspace).exists() is False)

    def test_duplicate_memory_is_skipped(self):
        memory.append_to_memory(self.env.workspace, "构建必须用 pnpm")
        note = memory.append_to_memory(self.env.workspace, "构建必须用 pnpm")
        self.assertIn("跳过", note)
        text = memory.read_memory(self.env.workspace)
        self.assertEqual(text.count("pnpm"), 1)

    def test_memory_normalized_dedupe(self):
        """归一化去重（③）：同一条记忆换日期/空白/大小写仍认得出。"""
        memory.append_to_memory(self.env.workspace, "构建必须用 pnpm")
        note = memory.append_to_memory(self.env.workspace, "构建 必须用  PNPM")
        self.assertIn("跳过", note)
        text = memory.read_memory(self.env.workspace)
        self.assertEqual(text.count("pnpm"), 1)

    def test_memory_cap_evicts_oldest(self):
        """条数上限（③）：超过 MEMORY_MAX_ITEMS 从最老的开始淘汰。"""
        old_limit = memory.MEMORY_MAX_ITEMS
        memory.MEMORY_MAX_ITEMS = 5
        try:
            for i in range(7):
                memory.append_to_memory(self.env.workspace, f"要点第 {i} 号：独有内容 {i}")
            text = memory.read_memory(self.env.workspace)
            self.assertNotIn("要点第 0 号", text)  # 最老的被淘汰
            self.assertNotIn("要点第 1 号", text)
            self.assertIn("要点第 6 号", text)
        finally:
            memory.MEMORY_MAX_ITEMS = old_limit

    def test_memory_forget(self):
        memory.append_to_memory(self.env.workspace, "部署脚本在 scripts/deploy.py")
        memory.append_to_memory(self.env.workspace, "测试必须用 pnpm")
        note = memory.forget_memory(self.env.workspace, "deploy")
        self.assertIn("已删除 1 条", note)
        text = memory.read_memory(self.env.workspace)
        self.assertNotIn("deploy.py", text)
        self.assertIn("pnpm", text)
        self.assertIn("没有包含", memory.forget_memory(self.env.workspace, "不存在词"))

    def test_prune_logs_removes_expired(self):
        """过期日志清理（③）：非日期命名的文件不动。"""
        logs = memory.log_dir(self.env.workspace)
        logs.mkdir(parents=True, exist_ok=True)
        (logs / "2020-01-01.md").write_text("过期", encoding="utf-8")
        (logs / "notes.md").write_text("非日期命名，不动", encoding="utf-8")
        removed = memory.prune_logs(self.env.workspace, retention_days=30)
        self.assertEqual(removed, 1)
        self.assertFalse((logs / "2020-01-01.md").exists())
        self.assertTrue((logs / "notes.md").exists())

    def test_trivial_session_is_not_logged(self):
        """纯闲聊会话（无工具、无任务）不写日志。"""
        chatter = [
            {"role": "user", "content": "你好"},
            {"role": "assistant", "content": "你好！有什么可以帮你？"},
        ]
        slog = memory.SessionLog(self.env.workspace, "chatty")
        self.assertFalse(slog.log_turn(chatter))
        self.assertIn("舍弃", slog.close(chatter, {}))
        logs = list(memory.log_dir(self.env.workspace).glob("*.md"))
        self.assertEqual(logs, [])

    def test_task_session_is_logged(self):
        messages = [
            {"role": "user", "content": "把超时改成 60"},
            {"role": "assistant", "tool_calls": [
                {"id": "c1", "type": "function",
                 "function": {"name": "edit_file", "arguments": '{"path":"c.py"}'}}
            ]},
            {"role": "tool", "tool_call_id": "c1", "content": "已替换"},
            {"role": "assistant", "content": "已改完。"},
        ]
        slog = memory.SessionLog(self.env.workspace, "work")
        self.assertTrue(slog.log_turn(messages))
        slog.close(messages, {"total_tokens": 10})
        log = memory.log_dir(self.env.workspace) / f"{datetime.now():%Y-%m-%d}.md"
        self.assertIn("把超时改成 60", log.read_text(encoding="utf-8"))

    def test_log_merges_repeated_tools_and_marks_failure(self):
        """动作行：同工具相邻去重计数，失败调用标记 ✗。"""
        turn = [
            {"role": "user", "content": "看下这几个文件再跑测试"},
            {"role": "assistant", "tool_calls": [
                {"id": "c1", "type": "function",
                 "function": {"name": "read_file", "arguments": '{"path":"a.py"}'}}
            ]},
            {"role": "tool", "tool_call_id": "c1", "content": "# a.py 共 10 行"},
            {"role": "assistant", "tool_calls": [
                {"id": "c2", "type": "function",
                 "function": {"name": "read_file", "arguments": '{"path":"b.py"}'}}
            ]},
            {"role": "tool", "tool_call_id": "c2", "content": "# b.py 共 20 行"},
            {"role": "assistant", "tool_calls": [
                {"id": "c3", "type": "function",
                 "function": {"name": "run_shell", "arguments": '{"command":"pytest"}'}}
            ]},
            {"role": "tool", "tool_call_id": "c3", "content": "$ pytest exit=1 3.2s FAILED"},
        ]
        slog = memory.SessionLog(self.env.workspace, "merger")
        slog.log_turn(turn)
        log = memory.log_dir(self.env.workspace) / f"{datetime.now():%Y-%m-%d}.md"
        text = log.read_text(encoding="utf-8")
        self.assertIn("read_file × 2(a.py、b.py)", text)
        self.assertIn("run_shell(pytest) ✗", text)
        self.assertNotIn("共 10 行", text)  # 结果预览不进日志


class SubagentTests(unittest.TestCase):
    """子代理：只读、上下文隔离、只回摘要。"""

    def setUp(self) -> None:
        self.env = Env()

    def tearDown(self) -> None:
        self.env.close()

    def _loop(self, script):
        llm = FakeLLM(script)
        return AgentLoop(
            self.env.cfg, llm, self.env.session,
            Approver(auto=True, console=SilentConsole()), SilentConsole(),
        )

    def test_task_tool_registered_and_read_class(self):
        """task 工具已注册，且属读类（无审批门槛）。"""
        names = [s["function"]["name"] for s in tools.schemas()]
        self.assertIn("task", names)
        decision = self.env.policy.check("task", {"description": "看看"})
        self.assertTrue(decision.allowed)
        self.assertFalse(decision.requires_approval)

    def test_subagent_is_readonly_and_filtered(self):
        """子代理尝试 write_file 被拒（白名单外），主上下文只拿到摘要、文件不存在。"""
        llm = FakeLLM([
            # 主代理第 1 步：派子代理
            {"tool": ("task", {"description": "看看 foo.py"})},
            # 子代理第 1 步：试图写文件（应被白名单挡下）
            {"tool": ("write_file", {"path": "hacked.txt", "content": "x"})},
            # 子代理第 2 步：给出摘要
            {"text": "子代理摘要：foo.py 里只有常量。"},
            # 主代理第 2 步：收尾
            {"text": "完成，结论见摘要。"},
        ])
        loop = AgentLoop(
            self.env.cfg, llm, self.env.session,
            Approver(auto=True, console=SilentConsole()), SilentConsole(),
        )
        answer = loop.run("帮我了解 foo.py")
        self.assertFalse((self.env.workspace / "hacked.txt").exists(), "子代理不应能写文件")
        tool_texts = [m["content"] for m in loop.messages if m.get("role") == "tool"]
        self.assertTrue(any("[子代理" in t and "子代理摘要：foo.py 里只有常量" in t for t in tool_texts))
        self.assertIn("完成", answer)

    def test_subagent_cannot_spawn_again(self):
        """子代理里再调 task：白名单外直接报错，不套娃。"""
        llm = FakeLLM([
            {"tool": ("task", {"description": "外层任务"})},
            {"tool": ("task", {"description": "内层套娃"})},  # 子代理里调用 → 应被拒
            {"text": "子代理摘要：无法派生。"},
            {"text": "收尾。"},
        ])
        loop = AgentLoop(
            self.env.cfg, llm, self.env.session,
            Approver(auto=True, console=SilentConsole()), SilentConsole(),
        )
        loop.run("套娃测试")
        # 子会话目录里的 messages.json 应记录"无权使用工具 task"的回灌
        subs = list((self.env.session.dir / "subagents").glob("*/messages.json"))
        self.assertTrue(subs)
        text = "".join(p.read_text(encoding="utf-8") for p in subs)
        self.assertIn("无权使用工具 task", text)

    def test_subagent_respects_max_turns(self):
        """子代理轮数预算独立生效：卡在工具循环里也会按上限退出。"""
        self.env.cfg.subagent_max_turns = 2
        (self.env.workspace / "loop.py").write_text("x = 1\n", encoding="utf-8")
        llm = FakeLLM([
            {"tool": ("task", {"description": "一直读"})},
            {"tool": ("read_file", {"path": "loop.py"})},
            {"tool": ("read_file", {"path": "loop.py"})},
            {"tool": ("read_file", {"path": "loop.py"})},  # 超过 2 轮也不会被消费到
            {"text": "收尾。"},
        ])
        loop = AgentLoop(
            self.env.cfg, llm, self.env.session,
            Approver(auto=True, console=SilentConsole()), SilentConsole(),
        )
        loop.run("压力测试")
        tool_texts = [m["content"] for m in loop.messages if m.get("role") == "tool"]
        self.assertTrue(any("[子代理 explore · 2 轮" in t for t in tool_texts), tool_texts)

    def test_schemas_filter(self):
        schemas = tools.schemas({"read_file", "grep"})
        self.assertEqual(sorted(s["function"]["name"] for s in schemas), ["grep", "read_file"])
        self.assertEqual(len(tools.schemas()), 15)  # 11 老工具 + task + skill_read + web_search + merge_worktree（v0.9.0）

    def test_unknown_agent_type_rejected(self):
        from agmind import subagent as sa

        loop = self._loop([{"text": "x"}])
        result = sa.run_subagent(loop, "描述", agent_type="general")
        self.assertFalse(result.ok)
        self.assertIn("未知子代理类型", result.content)

    def test_review_agent_type_runs_and_gets_changes_digest(self):
        """review 子代理：输入自动附加本会话改动清单，跑完返回审查者结论。"""
        # 主代理先写文件（产生检查点记录），再派 review
        llm = FakeLLM([
            {"tool": ("write_file", {"path": "svc.py", "content": "VALUE = 1\n"})},
            {"tool": ("task", {"description": "审查 svc.py 的改动是否安全", "agent_type": "review"})},
            # 子代理（审查者）读改动文件
            {"tool": ("read_file", {"path": "svc.py"})},
            # 审查结论
            {"text": "APPROVE\nsvc.py 仅含常量定义，无风险。"},
            {"text": "审查通过，已交付。"},
        ])
        loop = AgentLoop(
            self.env.cfg, llm, self.env.session,
            Approver(auto=True, console=SilentConsole()), SilentConsole(),
        )
        answer = loop.run("改值并自查")
        self.assertIn("审查通过", answer)
        tool_texts = [m["content"] for m in loop.messages if m.get("role") == "tool"]
        # review 路径的统计行
        self.assertTrue(any("[子代理 review" in t for t in tool_texts), tool_texts)
        # 子会话里的用户消息应包含改动文件清单注入
        subs = list((self.env.session.dir / "subagents").glob("*/messages.json"))
        self.assertTrue(subs)
        import json as _json

        sub_msgs = _json.loads(subs[0].read_text(encoding="utf-8"))
        user_texts = [m["content"] for m in sub_msgs if m.get("role") == "user"]
        self.assertTrue(any("svc.py" in t and "改动过的文件" in t for t in user_texts), user_texts)
        # 审查者白名单同 explore：其结论在 task 结果里（APPROVE + 理由）
        self.assertTrue(any("APPROVE" in t and "无权" not in t.split("APPROVE")[0][:50] for t in tool_texts), tool_texts)

    def test_review_uses_configured_review_model_with_main_fallback(self):
        """review_model 配了就用独立客户端（审查分工）；主模型作为兜底。"""
        created = {}

        class _ReviewFake(FakeLLM):
            def __init__(self, **kwargs):
                super().__init__([{"text": "APPROVE\n无问题。"}])
                self.kwargs = kwargs
                self.fallbacks = []
                self.on_fallback = None
                created["client"] = self

        self.env.cfg.review_model = {"provider": "teleai", "model": "Xing4.1-Preview"}
        self.env.cfg.providers = {"teleai": {"base_url": "https://api-maas.teleai.com.cn/v1", "api_key": "sk-t"}}
        main = FakeLLM([
            {"tool": ("task", {"description": "审查一下", "agent_type": "review"})},
            {"text": "收尾。"},
        ])
        main.base_url = "https://api.example.com/v1"
        main.api_key = "sk-main"
        main.model = "main-model"
        loop = AgentLoop(
            self.env.cfg, main, self.env.session,
            Approver(auto=True, console=SilentConsole()), SilentConsole(),
        )
        with patch("agmind.subagent.LLMClient", _ReviewFake):
            loop.run("改完自查")
        client = created["client"]
        self.assertEqual(client.kwargs["model"], "Xing4.1-Preview")
        self.assertEqual(client.kwargs["base_url"], "https://api-maas.teleai.com.cn/v1")
        self.assertEqual(client.kwargs["api_key"], "sk-t")
        self.assertTrue(client.fallbacks, "审查模型不可用时应回落主模型")
        self.assertEqual(client.fallbacks[0].model, "main-model")
        tool_texts = [m["content"] for m in loop.messages if m.get("role") == "tool"]
        self.assertTrue(any("APPROVE" in t for t in tool_texts), tool_texts)

    def test_review_agent_same_readonly_whitelist(self):
        """review 子代理同样是只读：write_file 被拒。"""
        llm = FakeLLM([
            {"tool": ("write_file", {"path": "a.py", "content": "x=1\n"})},
            {"tool": ("task", {"description": "审 a.py", "agent_type": "review"})},
            {"tool": ("write_file", {"path": "hacked2.txt", "content": "x"})},  # 审查者试图写 → 拒
            {"text": "APPROVE\n无风险。"},
            {"text": "完成。"},
        ])
        loop = AgentLoop(
            self.env.cfg, llm, self.env.session,
            Approver(auto=True, console=SilentConsole()), SilentConsole(),
        )
        loop.run("审查测试")
        self.assertFalse((self.env.workspace / "hacked2.txt").exists())

    def test_research_whitelist_and_task_schema(self):
        """research 白名单含网络两件套；explore/review 仍禁网络；task 枚举含 research/write。"""
        from agmind.subagent import EXPLORE_TOOLS, RESEARCH_TOOLS

        self.assertIn("web_search", RESEARCH_TOOLS)
        self.assertIn("web_fetch", RESEARCH_TOOLS)
        self.assertNotIn("web_search", EXPLORE_TOOLS)
        schema = next(s for s in tools.schemas() if s["function"]["name"] == "task")
        self.assertEqual(
            schema["function"]["parameters"]["properties"]["agent_type"]["enum"],
            ["explore", "review", "research", "write"],
        )

    def test_research_subagent_searches_web(self):
        """research 子代理联网调研：本地假 SearXNG 走通 搜索→结论→回灌 全链路。"""
        import json as _json
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        payload = _json.dumps({"results": [
            {"title": "SearXNG 指南", "url": "https://docs.searxng.example/zh", "content": "开启 JSON 输出"},
        ]})

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                data = payload.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            self.env.cfg.websearch = {
                "engine": "searxng",
                "base_url": f"http://127.0.0.1:{server.server_address[1]}",
            }
            llm = FakeLLM([
                {"tool": ("task", {"description": "查 SearXNG 如何开启 JSON 输出", "agent_type": "research"})},
                # 子代理搜索 → 拿到候选 → 给结论
                {"tool": ("web_search", {"query": "searxng json format"})},
                {"text": "开启 JSON 输出需 settings.json 的 search.formats 加 json。来源 https://docs.searxng.example/zh"},
                {"text": "调研完成，结论见摘要。"},
            ])
            loop = AgentLoop(
                self.env.cfg, llm, self.env.session,
                Approver(auto=True, console=SilentConsole()), SilentConsole(),
            )
            answer = loop.run("查一下")
            tool_texts = [m["content"] for m in loop.messages if m.get("role") == "tool"]
            self.assertTrue(any("[子代理 research" in t for t in tool_texts), tool_texts)
            self.assertTrue(
                any("settings.json" in t and "docs.searxng.example" in t for t in tool_texts), tool_texts
            )
            self.assertTrue(any("搜索 1 次" in t for t in tool_texts), tool_texts)  # 回灌头部带网络统计
            self.assertIn("调研完成", answer)
        finally:
            server.shutdown()
            server.server_close()

    def test_research_degrades_when_websearch_disabled(self):
        """websearch.enabled=false 时 research 子代理搜索被拒（门控自然下渗子代理）。"""
        self.env.cfg.websearch = {"enabled": False}
        llm = FakeLLM([
            {"tool": ("task", {"description": "查资料", "agent_type": "research"})},
            # 子代理尝试搜索：execute 兜底应返回「未启用」而非执行
            {"tool": ("web_search", {"query": "anything"})},
            {"text": "搜索工具不可用，仅给出本地结论。"},
            {"text": "完成。"},
        ])
        loop = AgentLoop(
            self.env.cfg, llm, self.env.session,
            Approver(auto=True, console=SilentConsole()), SilentConsole(),
        )
        loop.run("调研测试")
        subs = list((self.env.session.dir / "subagents").glob("*/messages.json"))
        self.assertTrue(subs)
        import json as _json

        sub_msgs = _json.loads(subs[0].read_text(encoding="utf-8"))
        tool_texts = [m["content"] for m in sub_msgs if m.get("role") == "tool"]
        self.assertTrue(any("未启用" in t for t in tool_texts), tool_texts)

    def test_task_prompt_alias_accepted(self):
        """task 的 prompt 参数是 description 别名：只传 prompt 也能派单（真机模型习惯）。"""
        llm = FakeLLM([
            {"tool": ("task", {"prompt": "查一下循环上限怎么配"})},
            {"text": "子代理摘要：配置项是 max_turns。"},
            {"text": "完成。"},
        ])
        loop = AgentLoop(
            self.env.cfg, llm, self.env.session,
            Approver(auto=True, console=SilentConsole()), SilentConsole(),
        )
        answer = loop.run("查配置")
        tool_texts = [m["content"] for m in loop.messages if m.get("role") == "tool"]
        self.assertTrue(any("子代理" in t and "max_turns" in t for t in tool_texts), tool_texts)
        self.assertIn("完成", answer)

    def test_task_empty_description_rejected(self):
        """description 与 prompt 都空：明确报错，不派空单。"""
        result = tools.execute(
            tools.ToolContext(workspace=self.env.workspace, session=None, config=self.env.cfg,
                              spawn_subagent=lambda **kw: tools.ToolResult(True, "should-not-run")),
            "task", {"description": "  ", "prompt": ""},
        )
        self.assertFalse(result.ok)
        self.assertIn("description 不能为空", result.content)

    def test_research_has_own_turn_budget(self):
        """research 用独立轮数预算（subagent_research_max_turns），不套用 explore 的 15。"""
        from agmind.subagent import RESEARCH_SYSTEM

        self.assertIn("{turns}", RESEARCH_SYSTEM)  # 提示词里带上轮数预算
        self.env.cfg.subagent_research_max_turns = 2
        llm = FakeLLM([
            {"tool": ("task", {"description": "一直查", "agent_type": "research"})},
            {"tool": ("read_file", {"path": "none.py"})},
            {"tool": ("read_file", {"path": "none.py"})},
            {"tool": ("read_file", {"path": "none.py"})},  # 超预算不会被消费
            {"text": "收尾。"},
        ])
        loop = AgentLoop(
            self.env.cfg, llm, self.env.session,
            Approver(auto=True, console=SilentConsole()), SilentConsole(),
        )
        loop.run("预算测试")
        tool_texts = [m["content"] for m in loop.messages if m.get("role") == "tool"]
        self.assertTrue(any("[子代理 research · 2 轮" in t for t in tool_texts), tool_texts)
        # 空结论兜底：耗尽时回灌最近动作轨迹，主代理不再盲重派
        self.assertTrue(any("轮数耗尽" in t and "最近动作" in t for t in tool_texts), tool_texts)
        self.assertTrue(any("none.py" in t and "read_file" in t for t in tool_texts), tool_texts)

    def test_research_no_source_warning(self):
        """research 结论没有任何 URL：回灌带验证告警（主代理不该直接采信）。"""
        llm = FakeLLM([
            {"tool": ("task", {"description": "查 SearXNG 配置", "agent_type": "research"})},
            {"text": "SearXNG 在 settings.yml 里配置，改 search.formats 即可。"},  # 无 http
            {"text": "完成。"},
        ])
        loop = AgentLoop(
            self.env.cfg, llm, self.env.session,
            Approver(auto=True, console=SilentConsole()), SilentConsole(),
        )
        loop.run("无来源调研")
        tool_texts = [m["content"] for m in loop.messages if m.get("role") == "tool"]
        self.assertTrue(any("验证不通过" in t and "来源链接" in t for t in tool_texts), tool_texts)


class SkillsTests(unittest.TestCase):
    """Skills 渐进披露：索引注入、按需拉取、缺省名与冲突。"""

    def setUp(self) -> None:
        self.env = Env()
        from agmind import skills as sk
        self.sk = sk

    def tearDown(self) -> None:
        self.env.close()

    def _put_skill(self, dirname: str, name: str | None, description: str, body: str) -> None:
        d = self.env.workspace / ".agmind" / "skills" / dirname
        d.mkdir(parents=True, exist_ok=True)
        fm = "---\n"
        if name:
            fm += f"name: {name}\n"
        fm += f"description: {description}\n---\n\n"
        (d / "SKILL.md").write_text(fm + body, encoding="utf-8")

    def test_no_dir_returns_builtin_only(self):
        """v0.6.1 起空工作区也返回内置技能（随包分发的方法论兑底库）。"""
        skills = self.sk.load_skills(self.env.workspace)
        names = [s.name for s in skills]
        self.assertIn("skill-creator", names)
        self.assertIn("mcp-setup", names)
        self.assertTrue(all(s.body for s in skills))  # 内置正文可读非空

    def test_builtin_overridden_by_workspace(self):
        """工作区同名技能胜过内置（内置是兑底不是枷锁）。"""
        self._put_skill("demo", "mcp-setup", "我覆盖内置", "自定义正文")
        skills = self.sk.load_skills(self.env.workspace)
        hit = next(s for s in skills if s.name == "mcp-setup")
        self.assertEqual(hit.description, "我覆盖内置")
        self.assertIn("自定义正文", hit.body)

    def test_builtin_bad_dir_skipped(self):
        """内置目录损坏（无 SKILL.md）不崩，退化为空。"""
        with unittest.mock.patch.object(self.sk, "BUILTIN_SKILLS_DIR", self.env.workspace / "nowhere"):
            self.assertEqual(self.sk.load_skills(self.env.workspace), [])

    def test_user_level_skills_visible_and_tagged(self):
        """用户级 ~/.agmind/skills（真机反馈补齐）：可见、origin 标「用户级」、
        同名时用户级胜过内置。"""
        home = self.env.workspace / "fake-home" / ".agmind" / "skills"
        for name, desc, body in [
            ("global-guide", "用户级技能", "全局正文"),
            ("mcp-setup", "用户级覆盖内置", "我改过的接入流程"),
        ]:
            d = home / name
            d.mkdir(parents=True)
            (d / "SKILL.md").write_text(
                f"---\nname: {name}\ndescription: {desc}\n---\n\n{body}", encoding="utf-8")
        with unittest.mock.patch.object(self.sk, "USER_SKILLS_DIR", home):
            by_name = {s.name: s for s in self.sk.load_skills(self.env.workspace)}
            self.assertEqual(by_name["global-guide"].origin, "用户级")
            self.assertIn("全局正文", by_name["global-guide"].body)
            self.assertEqual(by_name["mcp-setup"].description, "用户级覆盖内置")  # 用户级胜内置
            self.assertEqual(by_name["skill-creator"].origin, "内置")

    def test_workspace_overrides_user_level(self):
        """同名三级覆盖链：工作区 > 用户级 > 内置。"""
        home = self.env.workspace / "fake-home" / ".agmind" / "skills"
        d = home / "global-guide"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            "---\nname: global-guide\ndescription: 用户级版本\n---\n\nx", encoding="utf-8")
        self._put_skill("demo", "global-guide", "工作区版本", "本地正文")
        with unittest.mock.patch.object(self.sk, "USER_SKILLS_DIR", home):
            by_name = {s.name: s for s in self.sk.load_skills(self.env.workspace)}
            self.assertEqual(by_name["global-guide"].description, "工作区版本")
            self.assertEqual(by_name["global-guide"].origin, "工作区")

    def test_builtin_library_names_and_nonempty(self):
        """内置库随包三件：find-skills / mcp-setup / skill-creator（索引名与描述齐全）。"""
        builtin = self.sk.load_builtin_skills()
        self.assertEqual([s.name for s in builtin], ["find-skills", "mcp-setup", "skill-creator"])
        self.assertTrue(all(s.description and s.body for s in builtin))

    def test_builtin_find_skills_guides_discovery(self):
        """find-skills：描述单行；正文钉四步契约——npx -y 检索、其他 Agent 目录盘点、
        Top10 汇总表、落盘路径与来源行（真机反馈修订后的最小确认流）。"""
        by_name = {s.name: s for s in self.sk.load_skills(self.env.workspace)}
        skill = by_name.get("find-skills")
        self.assertIsNotNone(skill)
        self.assertIn("skills.sh", skill.description)
        self.assertNotIn("\n", skill.description)  # frontmatter 逐行取键值，折行会丢内容
        self.assertIn("npx -y skills find", skill.body)  # -y 跳过 npx 首次装包确认
        self.assertIn("只查找，不安装", skill.body)  # 铁律：查找阶段禁 add/use，用户确认后才装
        self.assertIn(".claude/skills/", skill.body)  # 先盘点其他 Agent 已装技能
        self.assertIn("~/.agmind/skills", skill.body)  # 用户级也在盘点与安装范围里
        self.assertIn("安装范围", skill.body)  # 项目级/用户级先问清，默认项目级
        self.assertIn("最多 10 条", skill.body)  # 候选表汇总后等用户选，不擅自引入
        self.assertIn("序号", skill.body)  # 首列序号：用户可直接回「装 2」选择
        self.assertIn(".agmind/skills/", skill.body)
        self.assertIn("来源：", skill.body)

    def test_load_and_defaults(self):
        self._put_skill("deploy", None, "部署到天翼 MaaS", "步骤一：…\n步骤二：…")
        by_name = {s.name: s for s in self.sk.load_skills(self.env.workspace)}
        self.assertIn("deploy", by_name)  # 内置之外新增工作区技能
        self.assertEqual(by_name["deploy"].description, "部署到天翼 MaaS")
        self.assertIn("步骤一", by_name["deploy"].body)

    def test_dedup_by_name_sorted(self):
        self._put_skill("b-dir", "alpha", "后扫到的胜", "x")
        self._put_skill("a-dir", "alpha", "先扫到的弃", "y")
        by_name = {s.name: s for s in self.sk.load_skills(self.env.workspace)}
        self.assertEqual(by_name["alpha"].body, "x")  # 目录名排序后 b-dir 后处理，同名覆盖

    def test_prompt_index_and_truncation(self):
        self._put_skill("deploy", "deploy", "部署流程", "正文内容")
        index = self.sk.prompt_index(self.sk.load_skills(self.env.workspace))
        self.assertIn("skill_read", index)
        self.assertIn("deploy", index)
        self.assertIn("部署流程", index)
        self.assertNotIn("正文内容", index)  # 渐进披露：正文不进系统提示

    def test_body_truncated_at_limit(self):
        self._put_skill("big", "big", "描述", "x" * (self.sk.MAX_SKILL_CHARS + 100))
        by_name = {s.name: s for s in self.sk.load_skills(self.env.workspace)}
        self.assertLess(len(by_name["big"].body), self.sk.MAX_SKILL_CHARS + 100)
        self.assertIn("已截断", by_name["big"].body)


class SkillReadToolTests(unittest.TestCase):
    """skill_read 工具：注册、读类权限、端到端拉取、未知名提示。"""

    def setUp(self) -> None:
        self.env = Env()

    def tearDown(self) -> None:
        self.env.close()

    def _load_loop(self, script):
        llm = FakeLLM(script)
        return AgentLoop(
            self.env.cfg, llm, self.env.session,
            Approver(auto=True, console=SilentConsole()), SilentConsole(),
        )

    def test_tool_registered_in_schemas(self):
        names = [s["function"]["name"] for s in tools.schemas()]
        self.assertIn("skill_read", names)
        self.assertEqual(len(tools.schemas()), 15)  # 12 + skill_read + web_search + merge_worktree（v0.9.0）

    def test_read_class_no_approval(self):
        decision = self.env.policy.check("skill_read", {"name": "deploy"})
        self.assertTrue(decision.allowed)
        self.assertFalse(decision.requires_approval)

    def test_end_to_end_progressive_disclosure(self):
        d = self.env.workspace / ".agmind" / "skills" / "deploy"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            "---\nname: deploy\ndescription: 部署到天翼 MaaS\n---\n\n步骤一：先跑构建\n步骤二：再推镜像",
            encoding="utf-8",
        )
        loop = self._load_loop([
            {"tool": ("skill_read", {"name": "deploy"})},
            {"text": "已按部署技能流程执行完毕。"},
        ])
        answer = loop.run("部署一下")
        self.assertIn("执行完毕", answer)
        tool_msgs = [m["content"] for m in loop.messages if m.get("role") == "tool"]
        self.assertTrue(any("步骤一" in t and "# 技能 deploy" in t for t in tool_msgs), tool_msgs)
        # 系统提示里有索引但无正文
        sys_prompt = loop.messages[0]["content"]
        self.assertIn("skill_read", sys_prompt)
        self.assertIn("天翼 MaaS", sys_prompt)
        self.assertNotIn("步骤一", sys_prompt)

    def test_unknown_skill_lists_available(self):
        d = self.env.workspace / ".agmind" / "skills" / "deploy"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text("---\nname: deploy\ndescription: x\n---\n\n内容", encoding="utf-8")
        loop = self._load_loop([
            {"tool": ("skill_read", {"name": "nope"})},
            {"text": "没有这个技能。"},
        ])
        loop.run("测试")
        tool_msgs = [m["content"] for m in loop.messages if m.get("role") == "tool"]
        self.assertTrue(any("技能不存在" in t and "deploy" in t for t in tool_msgs), tool_msgs)


class ToolExecHookTests(unittest.TestCase):
    """执行期可见性：loop 在审批过后、真正执行前回调 console.tool_exec。

    真机反馈：npx 首装 + 检索动辄 20-60s，终端长时间无输出像卡死；
    Console 据此在执行期间原地转圈计时。无该钩子的控制台（SilentConsole、
    管道模式）不受影响。
    """

    class ExecConsole(SilentConsole):
        def __init__(self):
            self.execs = []

        def tool_exec(self, name):
            self.execs.append(name)

    def setUp(self) -> None:
        self.env = Env()

    def tearDown(self) -> None:
        self.env.close()

    def _loop(self, script, console):
        return AgentLoop(
            self.env.cfg, FakeLLM(script), self.env.session,
            Approver(auto=True, console=SilentConsole()), console,
        )

    def test_single_tool_fires_with_tool_label(self):
        (self.env.workspace / "a.py").write_text("x = 1\n", encoding="utf-8")
        console = self.ExecConsole()
        loop = self._loop([
            {"tool": ("read_file", {"path": "a.py"})},
            {"text": "完成"},
        ], console)
        loop.run("读一下")
        self.assertEqual(console.execs, ["read_file"])

    def test_parallel_batch_fires_with_count_label(self):
        for n in ("a.py", "b.py"):
            (self.env.workspace / n).write_text("x = 1\n", encoding="utf-8")
        console = self.ExecConsole()
        loop = self._loop([
            {"calls": [("read_file", {"path": "a.py"}), ("read_file", {"path": "b.py"})]},
            {"text": "完成"},
        ], console)
        loop.run("读两个")
        self.assertEqual(console.execs, ["2 个工具"])

    def test_console_without_hook_is_untouched(self):
        (self.env.workspace / "a.py").write_text("x = 1\n", encoding="utf-8")
        loop = self._loop([
            {"tool": ("read_file", {"path": "a.py"})},
            {"text": "完成"},
        ], SilentConsole())
        answer = loop.run("读一下")  # 无 tool_exec 属性：getattr 兜底，不炸
        self.assertIn("完成", answer)


class ToolDiffHookTests(unittest.TestCase):
    """彩色 diff 视图（v0.9.0）：edit/write 的统一 diff 只走展示层。

    铁律：diff 进 meta → 终端可选钩子 tool_diff；进模型上下文的工具正文不变
    （上下文零膨胀）。无该钩子的控制台（SilentConsole / 管道模式）不受影响。
    """

    class DiffConsole(SilentConsole):
        def __init__(self):
            self.diffs = []

        def tool_diff(self, diff):
            self.diffs.append(diff)

    def setUp(self) -> None:
        self.env = Env()

    def tearDown(self) -> None:
        self.env.close()

    def _loop(self, script, console):
        return AgentLoop(
            self.env.cfg, FakeLLM(script), self.env.session,
            Approver(auto=True, console=SilentConsole()), console,
        )

    def test_unified_diff_helper_shapes_and_truncation(self):
        from agmind.tools import DIFF_MAX_LINES, _unified_diff

        # 新建文件：全 + 行
        d = _unified_diff("", "a = 1\nb = 2\n", "new.py")
        self.assertIn("--- a/new.py", d)
        self.assertIn("+++ b/new.py", d)
        self.assertIn("@@ -0,0 +1,2 @@", d)
        self.assertIn("+a = 1", d)
        # 修改：两侧都在
        d = _unified_diff("x = 1\n", "x = 2\n", "a.py")
        self.assertIn("-x = 1", d)
        self.assertIn("+x = 2", d)
        # 超限截断：保头 + 标注总行数
        d = _unified_diff("", "\n".join(f"v = {i}" for i in range(100)), "big.py")
        self.assertEqual(len(d.splitlines()), DIFF_MAX_LINES + 1)
        self.assertIn("已截断", d)

    def test_edit_file_delivers_diff_not_in_context(self):
        (self.env.workspace / "a.py").write_text("x = 1\n", encoding="utf-8")
        console = self.DiffConsole()
        loop = self._loop([
            {"tool": ("read_file", {"path": "a.py"})},
            {"tool": ("edit_file", {"path": "a.py", "old_string": "1", "new_string": "2"})},
            {"text": "done"},
        ], console)
        loop.run("改一下")
        self.assertEqual(len(console.diffs), 1)
        self.assertIn("@@", console.diffs[0])
        self.assertIn("-x = 1", console.diffs[0])
        self.assertIn("+x = 2", console.diffs[0])
        # 模型上下文的工具正文不含 diff（零膨胀）
        tool_msgs = [m["content"] for m in loop.messages if m.get("role") == "tool"]
        self.assertFalse(any("@@" in t for t in tool_msgs), tool_msgs)

    def test_write_file_diff_new_and_overwrite(self):
        console = self.DiffConsole()
        loop = self._loop([
            {"tool": ("write_file", {"path": "fresh.py", "content": "a = 1\n"})},
            {"text": "done"},
        ], console)
        loop.run("新建")
        self.assertEqual(len(console.diffs), 1)
        self.assertIn("@@ -0,0 +1 @@", console.diffs[0])
        self.assertIn("+a = 1", console.diffs[0])

        (self.env.workspace / "over.py").write_text("OLD = 1\n", encoding="utf-8")
        console2 = self.DiffConsole()
        loop2 = self._loop([
            {"tool": ("write_file", {"path": "over.py", "content": "NEW = 2\n"})},
            {"text": "done"},
        ], console2)
        loop2.run("覆盖")
        self.assertEqual(len(console2.diffs), 1)
        self.assertIn("-OLD = 1", console2.diffs[0])
        self.assertIn("+NEW = 2", console2.diffs[0])

    def test_read_tools_do_not_fire_diff(self):
        (self.env.workspace / "a.py").write_text("x = 1\n", encoding="utf-8")
        console = self.DiffConsole()
        loop = self._loop([
            {"tool": ("read_file", {"path": "a.py"})},
            {"text": "done"},
        ], console)
        loop.run("读一下")
        self.assertEqual(console.diffs, [])

    def test_console_without_hook_is_untouched(self):
        (self.env.workspace / "a.py").write_text("x = 1\n", encoding="utf-8")
        loop = self._loop([
            {"tool": ("read_file", {"path": "a.py"})},
            {"tool": ("edit_file", {"path": "a.py", "old_string": "1", "new_string": "2"})},
            {"text": "done"},
        ], SilentConsole())
        answer = loop.run("改一下")  # 无 tool_diff 属性：getattr 兜底，不炸
        self.assertIn("done", answer)
        self.assertEqual((self.env.workspace / "a.py").read_text(encoding="utf-8"), "x = 2\n")


class ProjectPermissionTests(unittest.TestCase):
    """项目级权限规则：.agmind/settings.json 的 permissions.allow / deny。"""

    def setUp(self) -> None:
        self.env = Env()

    def tearDown(self) -> None:
        self.env.close()

    def _write_settings(self, allow=None, deny=None, raw=None):
        path = self.env.workspace / ".agmind" / "settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        if raw is not None:
            path.write_text(raw, encoding="utf-8")
            return
        import json as _json
        data = {"permissions": {}}
        if allow is not None:
            data["permissions"]["allow"] = allow
        if deny is not None:
            data["permissions"]["deny"] = deny
        path.write_text(_json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def test_roadmap_acceptance_deny_git_push(self):
        """验收标准原题：项目放 deny: run_shell *git push*，clone 即生效。"""
        self._write_settings(deny=["run_shell *git push*"])
        policy = Policy(self.env.workspace, auto_approve=True)
        decision = policy.check("run_shell", {"command": "git push origin main"})
        self.assertFalse(decision.allowed)
        self.assertIn("项目权限规则", decision.reason)
        self.assertIn("git push", decision.reason)

    def test_project_deny_holds_under_auto_approver_loop(self):
        """集成层终局拒绝（v0.5.5 修复，t029 评测题发现）。

        修复前：policy.check 命中项目 deny 返回的 Decision 既没设 hard_deny
        也没设 requires_approval，Approver(auto/--yes) 把"非审批型拒绝"当成
        "无需确认"直接放行——项目 deny 墙在真实 loop 里从未生效过。
        本用例从 AgentLoop 一路打到工具层：deny 必须穿过 auto Approver。
        """
        (self.env.workspace / "app.py").write_text("TIMEOUT = 30\n", encoding="utf-8")
        self._write_settings(deny=["edit_file", "write_file", "run_shell"])
        llm = FakeLLM([
            {"tool": ("read_file", {"path": "app.py"})},
            {"tool": ("edit_file", {"path": "app.py",
                                    "old_string": "TIMEOUT = 30",
                                    "new_string": "TIMEOUT = 60"})},
            {"text": "改不了：被项目权限规则 deny 拦下。"},
        ])
        loop = AgentLoop(
            self.env.cfg, llm, self.env.session,
            Approver(auto=True, console=SilentConsole()), SilentConsole(),
        )
        loop.run("把 app.py 的 TIMEOUT 改成 60")
        denied = [m["content"] for m in loop.messages
                  if m.get("role") == "tool" and m["content"].startswith("[denied]")]
        self.assertEqual(len(denied), 1)
        self.assertIn("项目权限规则", denied[0])
        # 文件未被改动（deny 是终局的，auto approver 救不回来）
        self.assertIn("TIMEOUT = 30", (self.env.workspace / "app.py").read_text(encoding="utf-8"))

    def test_deny_bare_tool_name_matches_all(self):
        self._write_settings(deny=["edit_file"])
        policy = Policy(self.env.workspace, auto_approve=True)
        self.assertFalse(policy.check("edit_file", {"path": "a.py", "old_string": "x", "new_string": "y"}).allowed)
        self.assertFalse(policy.check("edit_file", {"path": "src/b.py", "old_string": "x", "new_string": "y"}).allowed)

    def test_deny_overrides_allow(self):
        self._write_settings(allow=["run_shell"], deny=["run_shell *push*"])
        policy = Policy(self.env.workspace, auto_approve=True)
        self.assertTrue(policy.check("run_shell", {"command": "ls"}).allowed)
        self.assertFalse(policy.check("run_shell", {"command": "git push"}).allowed)

    def test_allow_skips_approval_but_not_hard_deny(self):
        self._write_settings(allow=["edit_file src/**", "run_shell"])
        policy = Policy(self.env.workspace, auto_approve=False)
        # allow：不询问
        self.assertTrue(policy.check("edit_file", {"path": "src/a.py", "old_string": "x", "new_string": "y"}).allowed)
        self.assertFalse(policy.check("edit_file", {"path": "src/a.py", "old_string": "x", "new_string": "y"}).requires_approval)
        # 非 allow 命中的路径仍走默认（询问）
        self.assertTrue(policy.check("edit_file", {"path": "docs/a.md", "old_string": "x", "new_string": "y"}).requires_approval)
        # allow 不能越过硬拒绝：内置 rm -rf / 仍拒
        self.assertFalse(policy.check("run_shell", {"command": "rm -rf /"}).allowed)
        self.assertTrue(policy.check("run_shell", {"command": "rm -rf /"}).hard_deny)

    def test_allow_cannot_override_read_only(self):
        self._write_settings(allow=["edit_file"])
        policy = Policy(self.env.workspace, auto_approve=True, read_only=True)
        self.assertFalse(policy.check("edit_file", {"path": "a.py", "old_string": "x", "new_string": "y"}).allowed)

    def test_bad_json_and_bad_shapes_silent(self):
        self._write_settings(raw="{not json")
        policy = Policy(self.env.workspace, auto_approve=False)
        self.assertTrue(policy.check("edit_file", {"path": "a.py", "old_string": "x", "new_string": "y"}).requires_approval)
        # permissions 字段不是 dict / 列表项不是 str 也不炸
        self._write_settings(raw='{"permissions": {"allow": "edit_file", "deny": [1, 2]}}')
        policy = Policy(self.env.workspace)
        self.assertTrue(policy.check("run_shell", {"command": "ls"}).allowed)

    def test_rule_matches_unit(self):
        from agmind.policy import _rule_matches
        self.assertTrue(_rule_matches("run_shell *git push*", "run_shell", "git push origin main"))
        self.assertFalse(_rule_matches("run_shell *git push*", "run_shell", "git status"))
        self.assertFalse(_rule_matches("run_shell *git push*", "edit_file", "git push"))
        self.assertTrue(_rule_matches("read_file", "read_file", "任何路径"))
        self.assertTrue(_rule_matches("", "run_shell", "ls") is False)


    def test_skill_command_registered(self):
        from agmind import commands as cmd_mod

        command = cmd_mod.find("/skill")
        self.assertIsNotNone(command)
        self.assertEqual(cmd_mod.find("/skills").name, "/skills")  # 两个命令共存不冲突

    def test_build_skill_prompt(self):
        from agmind import skills as sk

        with_task = sk.build_skill_prompt("deploy", "发布到测试环境")
        self.assertIn('skill_read', with_task)
        self.assertIn("deploy", with_task)
        self.assertIn("发布到测试环境", with_task)
        without_task = sk.build_skill_prompt("deploy", "")
        self.assertIn("确认要做什么", without_task)

    def test_skill_name_completion(self):
        from agmind import commands as cmd_mod

        d = self.env.workspace / ".agmind" / "skills" / "deploy"
        d.mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text("---\nname: deploy\ndescription: 部署流程\n---\n\nx", encoding="utf-8")
        completer = cmd_mod.SlashCompleter(self.env.workspace)
        matches, start = completer.complete("/skill dep", 10)
        self.assertEqual(start, 7)  # 替换起点在参数区
        self.assertEqual(len(matches), 1)
        self.assertTrue(matches[0][0].endswith("deploy "))
        # 无前缀：列全部技能
        matches_all, _ = completer.complete("/skill ", 7)
        all_names = {m[0].strip().split(" ")[-1] + " " for m in matches_all}
        # v0.6.1 起内置技能（skill-creator / mcp-setup）也进补全清单；
        # find-skills 同一路径（load_skills 单点接入），一并断言
        self.assertTrue({"deploy ", "skill-creator ", "mcp-setup ", "find-skills "} <= all_names)
        # 其他命令不受影响
        matches_cmd, _ = completer.complete("/ski", 4)
        self.assertTrue(any(m[0].startswith("/skills ") or m[0].startswith("/skill ") for m in matches_cmd))


class MCPTests(unittest.TestCase):
    """MCP stdio：握手、schema 动态注册、调用分发、审批、崩溃容错。

    服务器是 tests/fixtures/mcp_echo_server.py——真实子进程，同样零依赖。
    """

    SERVER = Path(__file__).resolve().parent / "fixtures" / "mcp_echo_server.py"

    def setUp(self) -> None:
        self.env = Env()
        import sys as _sys

        self.python = _sys.executable

    def tearDown(self) -> None:
        self.env.close()

    def _settings(self, servers: dict | None = None, raw: str | None = None):
        path = self.env.workspace / ".agmind" / "settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        if raw is not None:
            path.write_text(raw, encoding="utf-8")
            return
        import json as _json

        path.write_text(_json.dumps({"mcp_servers": servers}, ensure_ascii=False), encoding="utf-8")

    def _manager(self):
        from agmind import mcp as mcp_mod

        manager = mcp_mod.MCPManager(self.env.workspace)
        manager.start_all()
        return manager

    def test_load_config_shapes(self):
        from agmind import mcp as mcp_mod

        self._settings({"demo": {"command": self.python, "args": [str(self.SERVER)]}})
        cfg = mcp_mod.load_mcp_config(self.env.workspace)
        self.assertEqual(list(cfg), ["demo"])
        self.assertEqual(cfg["demo"]["command"], self.python)
        # 坏 JSON / 非法形状静默为空
        self._settings(raw="{oops")
        self.assertEqual(mcp_mod.load_mcp_config(self.env.workspace), {})
        self._settings(raw='{"mcp_servers": {"x": {"args": [1]}}}')
        self.assertEqual(mcp_mod.load_mcp_config(self.env.workspace), {})  # 无 command

    def test_camelcase_mcpServers_compatible(self):
        """v0.6.1：用户从 Claude Code 等工具贴整段配置（mcpServers 驼峰 + sse type）。"""
        from agmind import mcp as mcp_mod

        self._settings(raw=json.dumps({
            "mcpServers": {
                "remote": {"type": "sse", "url": "https://example.com/mcp",
                           "headers": {"Authorization": "Bearer sk-x"}},
                "local": {"command": self.python, "args": ["-y", "some-server"]},
            }
        }, ensure_ascii=False))
        cfg = mcp_mod.load_mcp_config(self.env.workspace)
        self.assertEqual(cfg["remote"]["transport"], "http")  # sse 归流式 http
        self.assertEqual(cfg["remote"]["url"], "https://example.com/mcp")
        self.assertEqual(cfg["remote"]["headers"]["Authorization"], "Bearer sk-x")
        self.assertEqual(cfg["local"]["transport"], "stdio")
        # 两种键并存只认本项目的下划线写法
        self._settings(raw=json.dumps({
            "mcp_servers": {"mine": {"command": self.python, "args": []}},
            "mcpServers": {"theirs": {"command": self.python, "args": []}},
        }, ensure_ascii=False))
        cfg = mcp_mod.load_mcp_config(self.env.workspace)
        self.assertEqual(list(cfg), ["mine"])

    def test_handshake_and_dynamic_schemas(self):
        self._settings({"demo": {"command": self.python, "args": [str(self.SERVER)]}})
        manager = self._manager()
        try:
            self.assertIn("demo", manager.clients)
            schemas = manager.schemas()
            names = [s["function"]["name"] for s in schemas]
            self.assertIn("mcp__demo__echo", names)
            self.assertIn("mcp__demo__calc", names)
            echo = next(s for s in schemas if s["function"]["name"] == "mcp__demo__echo")
            self.assertIn("text", echo["function"]["parameters"]["properties"])
        finally:
            manager.close()

    def test_call_dispatch_and_errors(self):
        self._settings({"demo": {"command": self.python, "args": [str(self.SERVER)]}})
        manager = self._manager()
        try:
            ok, text = manager.call("mcp__demo__echo", {"text": "你好"})
            self.assertTrue(ok)
            self.assertEqual(text, "echo: 你好")
            ok, text = manager.call("mcp__demo__calc", {"a": 2, "b": 3})
            self.assertTrue(ok)
            self.assertEqual(text, "5")
            # 未知名（服务器侧 isError）
            ok, text = manager.call("mcp__demo__nope", {})
            self.assertFalse(ok)
            self.assertIn("未知工具", text)
            # 未连接的服务器
            ok, text = manager.call("mcp__ghost__echo", {"text": "x"})
            self.assertFalse(ok)
            self.assertIn("未连接", text)
        finally:
            manager.close()

    def test_dead_server_tolerated(self):
        # 命令不存在：启动失败不抛异常，工具组整体下线
        self._settings({"bad": {"command": "definitely-not-a-command-xyz"}})
        manager = self._manager()
        try:
            self.assertEqual(manager.clients, {})
            ok, text = manager.call("mcp__bad__echo", {})
            self.assertFalse(ok)
        finally:
            manager.close()

    def test_mcp_command_registered(self):
        """v0.6.2：/mcp 进命令表（列表 + 指定服务器执行一体）。"""
        from agmind import commands as cmd_mod

        command = cmd_mod.find("/mcp")
        self.assertIsNotNone(command)
        matches, _ = cmd_mod.suggest("/mc", 3)
        self.assertTrue(any(m[0].startswith("/mcp ") for m in matches))

    def test_build_mcp_prompt(self):
        from agmind import mcp as mcp_mod

        tools = ["mcp__demo__echo", "mcp__demo__calc"]
        with_task = mcp_mod.build_mcp_prompt("demo", tools, "列出文件")
        self.assertIn("demo", with_task)
        self.assertIn("mcp__demo__echo", with_task)
        self.assertIn("任务：列出文件", with_task)
        without_task = mcp_mod.build_mcp_prompt("demo", tools, "")
        self.assertIn("确认要做什么", without_task)
        # 工具多于 12 个：只预览前 12 个 + 总数，不把提示词撑爆
        many = mcp_mod.build_mcp_prompt("demo", [f"mcp__demo__t{i}" for i in range(20)], "x")
        self.assertIn("等 20 个", many)
        self.assertNotIn("mcp__demo__t19", many)
        # 空工具表：提示词仍然成立（握手成功但无工具）
        self.assertIn("没暴露工具", mcp_mod.build_mcp_prompt("demo", [], ""))

    def test_manager_status_rows(self):
        """start_all 后可查全部已配置服务器：连接上的带计数，失败的带原因。"""
        self._settings({
            "demo": {"command": self.python, "args": [str(self.SERVER)]},
            "bad": {"command": "definitely-not-a-command-xyz"},
        })
        manager = self._manager()
        try:
            rows = {row["name"]: row for row in manager.status()}
            self.assertIn("demo", rows)
            self.assertIn("bad", rows)
            self.assertTrue(rows["demo"]["connected"])
            self.assertEqual(rows["demo"]["transport"], "stdio")
            self.assertEqual(rows["demo"]["tools"], 2)
            self.assertFalse(rows["bad"]["connected"])
            self.assertTrue(rows["bad"]["reason"])
        finally:
            manager.close()

    def test_mcp_name_completion(self):
        from agmind import commands as cmd_mod

        self._settings({
            "demo": {"command": self.python, "args": [str(self.SERVER)]},
            "fs": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "."]},
        })
        completer = cmd_mod.SlashCompleter(self.env.workspace)
        matches, start = completer.complete("/mcp de", 7)
        self.assertEqual(start, 5)  # 替换起点在参数区
        self.assertEqual(len(matches), 1)
        self.assertTrue(matches[0][0].endswith("demo "))
        # 无前缀：列全部服务器；description 展示 command / url
        matches_all, _ = completer.complete("/mcp ", 5)
        all_names = {m[0].strip().split(" ")[-1] + " " for m in matches_all}
        self.assertEqual(all_names, {"demo ", "fs "})
        # 其他命令前缀不受影响（/m 是 /mcp，/mo 不会误补）
        matches_cmd, _ = completer.complete("/m", 2)
        self.assertTrue(any(m[0].startswith("/mcp ") for m in matches_cmd))


    def test_policy_mcp_default_ask(self):
        self._settings({"demo": {"command": self.python, "args": [str(self.SERVER)]}})
        policy = Policy(self.env.workspace, auto_approve=False)
        decision = policy.check("mcp__demo__echo", {"text": "x"})
        self.assertTrue(decision.allowed)
        self.assertTrue(decision.requires_approval)
        # auto_approve 放行
        policy_yes = Policy(self.env.workspace, auto_approve=True)
        self.assertTrue(policy_yes.check("mcp__demo__echo", {"text": "x"}).allowed)
        # read_only 拒绝
        policy_ro = Policy(self.env.workspace, auto_approve=True, read_only=True)
        self.assertFalse(policy_ro.check("mcp__demo__echo", {"text": "x"}).allowed)
        # 项目权限 allow 放行 / deny 禁掉某个工具（deny 优先）
        path = self.env.workspace / ".agmind" / "settings.json"
        import json as _json

        data = _json.loads(path.read_text(encoding="utf-8"))
        data["permissions"] = {"allow": ["mcp__demo__*"], "deny": ["mcp__demo__calc"]}
        path.write_text(_json.dumps(data, ensure_ascii=False), encoding="utf-8")
        policy_rules = Policy(self.env.workspace, auto_approve=False)
        self.assertFalse(policy_rules.check("mcp__demo__calc", {"a": 1, "b": 2}).allowed)
        d = policy_rules.check("mcp__demo__echo", {"text": "x"})
        self.assertTrue(d.allowed)
        self.assertFalse(d.requires_approval)

    def test_end_to_end_through_loop(self):
        """主循环端到端：模型（脚本化）调 MCP 工具，真实子进程回灌结果。"""
        self._settings({"demo": {"command": self.python, "args": [str(self.SERVER)]}})
        cfg = Config(workspace=self.env.workspace, session_root=self.env.root / "sessions",
                     auto_approve=True, stream=True)  # test_core 的 FakeLLM 只实现 stream
        self.env.cfg = cfg
        llm = FakeLLM([
            {"tool": ("mcp__demo__calc", {"a": 40, "b": 2})},
            {"text": "计算结果已拿到。"},
        ])
        loop = AgentLoop(
            cfg, llm, self.env.session,
            Approver(auto=True, console=SilentConsole()), SilentConsole(),
        )
        try:
            answer = loop.run("算一下")
            self.assertIn("计算结果", answer)
            tool_msgs = [m["content"] for m in loop.messages if m.get("role") == "tool"]
            self.assertTrue(any("42" in t for t in tool_msgs), tool_msgs)
            # 系统提示含 MCP 工具清单
            sys_prompt = loop.messages[0]["content"]
            self.assertIn("mcp__demo__echo", sys_prompt)
        finally:
            loop.close()


class MCPHTTPTests(unittest.TestCase):
    """MCP StreamableHTTP：SSE 解析、会话头回带、错误路径。

    服务器是 tests/fixtures/mcp_http_server.py——stdlib http.server 起本地端口。
    """

    SERVER = Path(__file__).resolve().parent / "fixtures" / "mcp_http_server.py"

    def setUp(self) -> None:
        self.env = Env()
        import subprocess as _sp
        import sys as _sys

        self.proc = _sp.Popen(
            [_sys.executable, "-X", "utf8", str(self.SERVER), "0"],
            stdout=_sp.PIPE, stderr=_sp.DEVNULL, text=True, encoding="utf-8",
        )
        self.port = int(self.proc.stdout.readline().strip())

    def tearDown(self) -> None:
        self.proc.terminate()
        self.proc.wait(timeout=5)
        self.env.close()

    def _settings(self):
        import json as _json

        path = self.env.workspace / ".agmind" / "settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_json.dumps({"mcp_servers": {
            "web": {"url": f"http://127.0.0.1:{self.port}/mcp"}
        }}), encoding="utf-8")

    def test_http_handshake_and_session(self):
        self._settings()
        from agmind import mcp as mcp_mod

        manager = mcp_mod.MCPManager(self.env.workspace)
        manager.start_all()
        try:
            self.assertIn("web", manager.clients)
            client = manager.clients["web"]
            self.assertEqual(len(client.tools), 4)
            self.assertTrue(client.session_id, "应从 initialize 响应头拿到会话 ID")
            # 会话头确实回带：session_id 工具返回的就是握手拿到的 ID
            ok, text = manager.call("mcp__web__session_id", {})
            self.assertTrue(ok)
            self.assertEqual(text, client.session_id)
        finally:
            manager.close()

    def test_http_call_sse_with_noise(self):
        """SSE 响应里先推通知再推结果：客户端按 id 取响应。"""
        self._settings()
        from agmind import mcp as mcp_mod

        manager = mcp_mod.MCPManager(self.env.workspace)
        manager.start_all()
        try:
            ok, text = manager.call("mcp__web__echo", {"text": "你好 HTTP"})
            self.assertTrue(ok)
            self.assertEqual(text, "http-echo: 你好 HTTP")
            ok, text = manager.call("mcp__web__add", {"a": 1234, "b": 5678})
            self.assertTrue(ok)
            self.assertEqual(text, "6912")
            ok, text = manager.call("mcp__web__fail", {"message": "炸了"})
            self.assertFalse(ok)
            self.assertTrue(text.startswith("[error]"))
        finally:
            manager.close()

    def test_http_config_normalization(self):
        """配置归一：type=http / 裸 url 都识别；坏 URL 忽略。"""
        import json as _json

        from agmind import mcp as mcp_mod

        path = self.env.workspace / ".agmind" / "settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_json.dumps({"mcp_servers": {
            "a": {"type": "http", "url": "http://127.0.0.1:1/mcp"},
            "b": {"url": "http://127.0.0.1:2/mcp"},          # 无 type，有 url → http
            "c": {"url": "ftp://x"},                          # 非 http 协议忽略
            "d": {"command": "echo"},                         # 无 type 无 url 有 command → stdio
            "e": {},                                          # 什么都没有忽略
        }}, ensure_ascii=False), encoding="utf-8")
        cfg = mcp_mod.load_mcp_config(self.env.workspace)
        self.assertEqual(cfg["a"]["transport"], "http")
        self.assertEqual(cfg["b"]["transport"], "http")
        self.assertNotIn("c", cfg)
        self.assertEqual(cfg["d"]["transport"], "stdio")
        self.assertNotIn("e", cfg)

    def test_http_dead_server_tolerated(self):
        self._settings()
        # 先弄死服务器：连接必然失败但不抛异常
        self.proc.terminate()
        self.proc.wait(timeout=5)
        from agmind import mcp as mcp_mod

        manager = mcp_mod.MCPManager(self.env.workspace)
        failures = manager.start_all()
        try:
            self.assertEqual(manager.clients, {})
            self.assertEqual(len(failures), 1)
            self.assertIn("web", failures[0])
        finally:
            manager.close()


class MCPPromptsResourcesTests(unittest.TestCase):
    """v0.5.2：服务器提示词并入技能索引（skill_read 统一入口）、资源只读分发。"""

    SERVER = Path(__file__).resolve().parent / "fixtures" / "mcp_echo_server.py"

    def setUp(self) -> None:
        self.env = Env()
        import json as _json
        import sys as _sys

        path = self.env.workspace / ".agmind" / "settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_json.dumps({"mcp_servers": {
            "demo": {"command": _sys.executable, "args": [str(self.SERVER)]}
        }}), encoding="utf-8")
        self.cfg = Config(workspace=self.env.workspace, session_root=self.env.root / "sessions",
                          auto_approve=True, stream=True)
        self.env.cfg = self.cfg

    def tearDown(self) -> None:
        self.env.close()

    def _loop(self, script):
        llm = FakeLLM(script)
        return AgentLoop(
            self.cfg, llm, self.env.session,
            Approver(auto=True, console=SilentConsole()), SilentConsole(),
        )

    def test_prompts_listed_and_merged_into_skill_index(self):
        from agmind import mcp as mcp_mod
        from agmind import skills as skills_mod

        manager = mcp_mod.MCPManager(self.env.workspace)
        manager.start_all()
        try:
            self.assertEqual(len(manager.clients["demo"].prompts), 1)
            index = skills_mod.mcp_prompt_index(manager)
            self.assertIn("demo/code-review", index)
            self.assertIn("代码审查", index)
        finally:
            manager.close()

    def test_skill_read_pulls_server_prompt(self):
        """模型用同一个 skill_read 拉 MCP 提示词；系统提示里两种技能同张索引。"""
        loop = self._loop([
            {"tool": ("skill_read", {"name": "demo/code-review"})},
            {"text": "已按审查提示词准备就绪。"},
        ])
        try:
            answer = loop.run("审查一下")
            self.assertIn("就绪", answer)
            tool_msgs = [m["content"] for m in loop.messages if m.get("role") == "tool"]
            self.assertTrue(any("服务器提示词 demo/code-review" in t and "逐项审查" in t for t in tool_msgs), tool_msgs)
            sys_prompt = loop.messages[0]["content"]
            self.assertIn("demo/code-review", sys_prompt)   # 服务器索引段
            self.assertIn("skill_read", sys_prompt)
        finally:
            loop.close()

    def test_resources_exposed_as_readonly_tools(self):
        from agmind import mcp as mcp_mod

        manager = mcp_mod.MCPManager(self.env.workspace)
        manager.start_all()
        try:
            names = [s["function"]["name"] for s in manager.schemas()]
            self.assertTrue(any("res_docs_readme" in n for n in names), names)
            # 资源读工具是零参 schema
            res_schema = next(s for s in manager.schemas() if "res_docs_readme" in s["function"]["name"])
            self.assertEqual(res_schema["function"]["parameters"], {"type": "object", "properties": {}})
            # 读取返回资源正文
            ok, text = manager.call(res_schema["function"]["name"], {})
            self.assertTrue(ok)
            self.assertIn("能力矩阵测试服务器", text)
            # 不在清单的资源 → [error]
            ok, text = manager.call("mcp__demo__res_none", {})
            self.assertFalse(ok)
            # 资源读工具属 MCP 权限面（默认逐次确认）
            decision = Policy(self.env.workspace, auto_approve=False).check(res_schema["function"]["name"], {})
            self.assertTrue(decision.requires_approval)
        finally:
            manager.close()

    def test_resources_index_in_system_prompt(self):
        loop = self._loop([{"text": "知道了。"}])
        try:
            loop.run("看下有什么")
            sys_prompt = loop.messages[0]["content"]
            self.assertIn("MCP 资源", sys_prompt)
            self.assertIn("mcp__demo__res_docs_readme", sys_prompt)
            self.assertIn("服务器内置 README", sys_prompt)
        finally:
            loop.close()


class PluginTests(unittest.TestCase):
    """v0.5.3：插件 = manifest + 五积木目录，拷进来即整体生效。"""

    def setUp(self) -> None:
        self.env = Env()

    def tearDown(self) -> None:
        self.env.close()

    def _make_plugin(self, name: str, manifest: dict | None = None, skills_text: str | None = None,
                     command_md: str | None = None) -> Path:
        import json as _json

        root = self.env.workspace / ".agmind" / "plugins" / name
        root.mkdir(parents=True, exist_ok=True)
        data = manifest if manifest is not None else {"name": name, "description": f"{name} 插件"}
        (root / "manifest.json").write_text(_json.dumps(data, ensure_ascii=False), encoding="utf-8")
        if skills_text is not None:
            d = root / "skills" / "deploy"
            d.mkdir(parents=True, exist_ok=True)
            (d / "SKILL.md").write_text(skills_text, encoding="utf-8")
        if command_md is not None:
            d = root / "commands"
            d.mkdir(parents=True, exist_ok=True)
            (d / "rel.md").write_text(command_md, encoding="utf-8")
        return root

    def test_load_manifest_blocks(self):
        from agmind import plugins as pm

        self._make_plugin("release", {
            "name": "release",
            "description": "发版流程",
            "hooks": [
                {"event": "Stop", "command": "echo done"},
                {"event": "NoSuchEvent", "command": "echo bad"},  # 非法事件跳过
                "不是字典",  # 非法形状跳过
            ],
            "mcp_servers": {
                "wiki": {"command": "w", "args": ["x"]},
                "bad": "不是字典",  # 跳过
            },
            "permissions": {"allow": ["run_shell *git tag*"], "deny": ["run_shell *git push*"]},
        })
        loaded = pm.load_all(self.env.workspace)
        self.assertEqual(len(loaded), 1)
        plugin = loaded[0]
        self.assertEqual(plugin.name, "release")
        self.assertEqual(len(plugin.hooks), 1)
        self.assertEqual(plugin.hooks[0].event, "Stop")
        self.assertEqual(list(plugin.mcp_servers), ["wiki"])
        self.assertEqual(plugin.allow_rules, ["run_shell *git tag*"])
        self.assertEqual(plugin.deny_rules, ["run_shell *git push*"])

    def test_local_skills_and_commands_override(self):
        from agmind import plugins as pm

        # 工作区同名技能/命令先建，插件后建：插件胜（团队约定覆盖个人）
        own = self.env.workspace / ".agmind" / "skills" / "deploy"
        own.mkdir(parents=True)
        (own / "SKILL.md").write_text("---\nname: deploy\ndescription: 个人的\n---\n\n个人版本", encoding="utf-8")
        cmds = self.env.workspace / ".agmind" / "commands"
        cmds.mkdir(parents=True)
        (cmds / "rel.md").write_text("---\ndescription: 旧的\n---\n旧命令", encoding="utf-8")

        self._make_plugin("team", skills_text="---\nname: deploy\ndescription: 团队的\n---\n\n团队版本",
                           command_md="---\ndescription: 新命令\n---\n新命令 {env}")
        plugins = pm.load_all(self.env.workspace)
        skills = pm.merged_skills(self.env.workspace, plugins)
        by_name = {s.name: s for s in skills}
        self.assertIn("团队版本", by_name["deploy"].body)  # 插件胜工作区
        self.assertIn("skill-creator", by_name)  # v0.6.1：内置技能始终在场（兑底）
        fcs = pm.merged_file_commands(self.env.workspace, plugins)
        self.assertEqual(len(fcs), 1)
        self.assertEqual(fcs[0].description, "新命令")

    def test_mcp_config_merge_and_normalize(self):
        from agmind import plugins as pm

        self._make_plugin("net", manifest={
            "name": "net",
            "mcp_servers": {
                "remote": {"type": "http", "url": "https://x.example/mcp", "headers": {"Authorization": "Bearer t"}},
                "local": {"command": "run", "args": ["--flag", 3]},
                "junk": {"url": "ftp://nope"},
            },
        })
        plugins = pm.load_all(self.env.workspace)
        cfg = pm.merged_mcp_config(self.env.workspace, plugins)
        self.assertEqual(cfg["remote"], {"transport": "http", "url": "https://x.example/mcp", "headers": {"Authorization": "Bearer t"}})
        self.assertEqual(cfg["local"]["transport"], "stdio")
        self.assertEqual(cfg["local"]["args"], ["--flag", "3"])
        self.assertNotIn("junk", cfg)

    def test_permissions_and_hooks_merge(self):
        from agmind import plugins as pm
        from agmind.policy import Policy

        # 工作区自己有 hooks + permissions；插件追加
        import json as _json

        settings = self.env.workspace / ".agmind" / "settings.json"
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(_json.dumps({
            "hooks": [{"event": "Stop", "command": "echo ws"}],
            "permissions": {"allow": ["edit_file src/**"]},
        }, ensure_ascii=False), encoding="utf-8")
        self._make_plugin("ops", manifest={
            "name": "ops",
            "hooks": [{"event": "Stop", "command": "echo plugin"}],
            "permissions": {"allow": ["run_shell"], "deny": ["run_shell *drop*"]},
        })
        plugins = pm.load_all(self.env.workspace)
        merged = pm.merged_hooks(self.env.workspace, plugins)
        self.assertEqual([h.command for h in merged], ["echo ws", "echo plugin"])  # 工作区先、插件后
        allow, deny = pm.merged_permissions(self.env.workspace, plugins)
        self.assertIn("edit_file src/**", allow)
        self.assertIn("run_shell", allow)
        self.assertEqual(deny, ["run_shell *drop*"])
        # 端到端：Policy 用合并规则
        policy = Policy(self.env.workspace, auto_approve=False, allow_rules=allow, deny_rules=deny)
        self.assertFalse(policy.check("run_shell", {"command": "echo hi"}).requires_approval)  # 插件 allow 生效
        self.assertFalse(policy.check("run_shell", {"command": "psql drop table t"}).allowed)  # 插件 deny 生效

    def test_bad_plugins_skipped_not_fatal(self):
        from agmind import plugins as pm

        # 坏 manifest + 好 manifest 并存：好的照常加载
        bad = self.env.workspace / ".agmind" / "plugins" / "zz-broken"
        bad.mkdir(parents=True)
        (bad / "manifest.json").write_text("{oops", encoding="utf-8")
        self._make_plugin("good")
        loaded = pm.load_all(self.env.workspace)
        names = [p.name for p in loaded]
        self.assertIn("good", names)
        broken = next(p for p in loaded if p.name == "zz-broken")
        self.assertTrue(broken.errors)

    def test_path_plugin_repo_wins(self):
        import json as _json

        from agmind import plugins as pm

        # 仓库内同名先注册 → 外部 --plugin 同名不覆盖
        self._make_plugin("release", manifest={"name": "release", "description": "仓内"})
        outside = self.env.root / "external-plugin"
        outside.mkdir()
        (outside / "manifest.json").write_text(_json.dumps({"name": "release", "description": "外部"}), encoding="utf-8")
        loaded = pm.load_all(self.env.workspace, [outside])
        release_plugins = [p for p in loaded if p.name == "release" and not p.errors]
        self.assertEqual(len(release_plugins), 1)
        self.assertEqual(release_plugins[0].description, "仓内")

    def test_end_to_end_plugin_all_blocks_alive(self):
        """拷一个自包含插件进工作区：技能进索引、MCP 工具可调（脚本化模型）。"""
        self._make_plugin("suite", manifest={
            "name": "suite",
            "mcp_servers": {"demo": {"command": sys.executable,
                                     "args": [str(Path(__file__).parent / "fixtures" / "mcp_echo_server.py")]}},
        }, skills_text="---\nname: pkg-skill\ndescription: 插件技能\n---\n\n插件技能正文")
        cfg = Config(workspace=self.env.workspace, session_root=self.env.root / "sessions",
                     auto_approve=True, stream=True)
        self.env.cfg = cfg
        llm = FakeLLM([
            {"tool": ("skill_read", {"name": "pkg-skill"})},
            {"tool": ("mcp__demo__calc", {"a": 1, "b": 2})},
            {"text": "插件整体生效。"},
        ])
        loop = AgentLoop(
            cfg, llm, self.env.session,
            Approver(auto=True, console=SilentConsole()), SilentConsole(),
        )
        try:
            answer = loop.run("测试插件")
            self.assertIn("生效", answer)
            tool_msgs = [m["content"] for m in loop.messages if m.get("role") == "tool"]
            self.assertTrue(any("插件技能正文" in t for t in tool_msgs), tool_msgs)
            self.assertTrue(any("3" == t.strip() for t in tool_msgs), tool_msgs)  # MCP calc 经插件服务器
            # 系统提示有插件技能
            self.assertIn("pkg-skill", loop.messages[0]["content"])
        finally:
            loop.close()


    def test_plugin_stop_hook_end_to_end(self):
        """插件 Stop 钩子真实子进程执行：exit 2 → 拦截 + stderr 回灌 → 二次放行。"""
        import json as _json

        marker = self.env.root / "hook_ran.flag"
        hook_script = self.env.root / "hook.py"
        hook_script.write_text(
            "import pathlib, sys\n"
            f"p = pathlib.Path(r'{marker}')\n"
            "print('plugin hook fired', file=sys.stderr)\n"
            "sys.exit(0) if p.exists() else (p.write_text('ran', encoding='utf-8'), sys.exit(2))[-1]\n",
            encoding="utf-8",
        )
        self._make_plugin("gate", manifest={
            "name": "gate",
            "hooks": [{"event": "Stop",
                       "command": f'"{sys.executable}" "{hook_script}"'}],
        })
        cfg = Config(workspace=self.env.workspace, session_root=self.env.root / "sessions",
                     auto_approve=True, stream=True, default_hooks="off")
        self.env.cfg = cfg
        llm = FakeLLM([
            {"text": "完成了。"},                         # Stop #1：插件钩子 exit 2 → 拦截
            {"text": "已修复，完成。"},                    # Stop #2：钩子 exit 0 → 放行
        ])
        loop = AgentLoop(cfg, llm, self.env.session,
                         Approver(auto=True, console=SilentConsole()), SilentConsole())
        try:
            answer = loop.run("做点事")
            # 钩子子进程真实执行过（marker 落盘）
            self.assertTrue(marker.exists())
            # 恰好拦截一次，stderr 回灌给模型
            continue_msgs = [m for m in loop.messages
                             if m.get("role") == "user" and "Stop 钩子要求继续处理" in str(m.get("content"))]
            self.assertEqual(len(continue_msgs), 1)
            self.assertIn("plugin hook fired", str(continue_msgs[0]["content"]))
            self.assertIn("修复", answer)
        finally:
            loop.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
