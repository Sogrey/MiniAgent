"""可写子代理 + worktree 并行（v0.9.0）专项：副本生命周期 / 合并与冲突 / 并行编排 / 端到端。

git 环境缺 git 时整案跳过（CI runner 均预装 git；本地 Windows 开发机恒有）。
端到端用 FakeLLM（线程安全版：parallel 路径两个子循环会并发拉剧本）。
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agmind import subagent, tools, worktree
from agmind.config import Config
from agmind.llm import LLMResponse
from agmind.loop import AgentLoop, Approver
from agmind.policy import Policy
from agmind.session import Session

GIT = shutil.which("git")

needs_git = unittest.skipUnless(GIT, "环境无 git")


class _SilentConsole:
    def text(self, chunk): pass
    def reasoning(self, chunk): pass
    def tool_call(self, name, desc): pass
    def tool_result(self, ok, summary): pass
    def info(self, text): pass
    def error(self, text): pass
    def hook_hint(self, text): pass


class FakeLLM:
    """按脚本产出事件；加锁保证 parallel 路径多线程拉剧本不跳步。"""

    def __init__(self, script):
        self.script = list(script)
        self.index = 0
        self._lock = threading.Lock()

    def stream(self, messages, tools=None):
        with self._lock:
            if self.index >= len(self.script):
                raise AssertionError(
                    f"FakeLLM 脚本耗尽：{len(self.script)} 步已用完（循环比预期多跑了一轮）。"
                    f"最后一条消息：{str(messages[-1])[:300]}"
                )
            step = self.script[self.index]
            self.index += 1
        if "tool" in step:
            name, args = step["tool"]
            yield {
                "type": "done",
                "response": LLMResponse(tool_calls=[{
                    "id": f"call_{self.index}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
                }]),
            }
        else:
            yield {"type": "text", "text": step["text"]}
            yield {"type": "done", "response": LLMResponse(content=step["text"])}

    def chat(self, messages, tools=None):
        raise NotImplementedError


def _git(ws: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=str(ws), capture_output=True, text=True, check=True)


class GitTempDir:
    """TemporaryDirectory 替身：git 仓库进 temp 后 .git/objects 有只读文件，
    Windows 原生 cleanup 会炸（WinError 145/拒绝访问），加 chmod 重试。"""

    def __init__(self) -> None:
        self.name = tempfile.mkdtemp()

    def cleanup(self) -> None:
        def _chmod_retry(func, path, _exc):
            try:
                os.chmod(path, stat.S_IWRITE)
                func(path)
            except OSError:
                pass  # 残留在系统 temp，不影响测试判定

        shutil.rmtree(self.name, onexc=_chmod_retry)


def _make_git_ws(root: Path) -> Path:
    """初始化一个带基线提交的 git 工作区（a.txt + src/b.py）。

    autocrlf 显式关掉：测试环境 eol 行为不随用户全局 git 配置漂移；
    产品代码本身用 git diff 判定冲突、对 autocrlf 鲁棒。"""
    ws = root / "ws"
    ws.mkdir()
    _git(ws, "init", "-q")
    _git(ws, "config", "user.email", "t@example.com")
    _git(ws, "config", "user.name", "tester")
    _git(ws, "config", "core.autocrlf", "false")
    (ws / "a.txt").write_text("base-a\n", encoding="utf-8", newline="\n")
    (ws / "src").mkdir()
    (ws / "src" / "b.py").write_text("x = 1\n", encoding="utf-8", newline="\n")
    _git(ws, "add", "-A")
    _git(ws, "commit", "-qm", "init")
    return ws


class GitEnv:
    """端到端环境：git 工作区 + 主循环（子代理派工注入就绪）。"""

    def __init__(self, git: bool = True) -> None:
        self.tmp = GitTempDir()
        self.root = Path(self.tmp.name).resolve()
        self.workspace = _make_git_ws(self.root) if git else self._plain_ws(self.root)
        self.session_root = self.root / "sessions"
        self.session = Session(self.workspace, self.session_root)
        self.cfg = Config(workspace=self.workspace, session_root=self.session_root, auto_approve=True)
        self.session.policy = Policy(self.workspace, auto_approve=True)

    @staticmethod
    def _plain_ws(root: Path) -> Path:
        ws = root / "plain"
        ws.mkdir()
        (ws / "a.txt").write_text("base-a\n", encoding="utf-8", newline="\n")
        return ws

    def loop(self, script) -> AgentLoop:
        return AgentLoop(
            self.cfg, FakeLLM(script), self.session,
            Approver(auto=True, console=_SilentConsole()), _SilentConsole(),
        )

    def close(self) -> None:
        self.tmp.cleanup()


# --------------------------------------------------------------------------
# worktree 模块单元
# --------------------------------------------------------------------------


@needs_git
class WorktreeLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = GitTempDir()
        self.root = Path(self.tmp.name).resolve()
        self.ws = _make_git_ws(self.root)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_is_parallel_ready(self):
        self.assertTrue(worktree.is_parallel_ready(self.ws))
        plain = self.root / "plain"
        plain.mkdir()
        self.assertFalse(worktree.is_parallel_ready(plain))  # 非 git
        # 无提交的新仓库：worktree 无 HEAD 可挂
        bare = self.root / "norev"
        bare.mkdir()
        _git(bare, "init", "-q")
        self.assertFalse(worktree.is_parallel_ready(bare))
        # 仓库子目录：路径无法映射回工作区，不并行
        sub = self.ws / "src"
        self.assertFalse(worktree.is_parallel_ready(sub))

    def test_create_and_remove_worktree(self):
        path, branch, base = worktree.create_worktree(self.ws, "wt1")
        self.assertTrue(path.is_dir())
        self.assertEqual((path / "a.txt").read_text(encoding="utf-8"), "base-a\n")
        # 副本里可见主仓库历史，但互相独立：副本改动不进主工作区
        (path / "a.txt").write_text("changed\n", encoding="utf-8")
        self.assertEqual((self.ws / "a.txt").read_text(encoding="utf-8"), "base-a\n")
        report = worktree.remove_worktree(self.ws, path, branch)
        self.assertIn("已清理", report)
        self.assertFalse(path.exists())

    def test_collect_changes_classification(self):
        path, _branch, _base = worktree.create_worktree(self.ws, "wt1")
        (path / "a.txt").write_text("modified-a\n", encoding="utf-8", newline="\n")
        (path / "src" / "b.py").unlink()
        (path / "new.txt").write_text("brand-new\n", encoding="utf-8", newline="\n")
        (path / "deeper").mkdir()
        (path / "deeper" / "n2.py").write_text("n = 2\n", encoding="utf-8", newline="\n")
        by_rel = {c.rel: c for c in worktree.collect_changes(path)}
        self.assertEqual(by_rel["a.txt"].kind, "modify")
        self.assertEqual(by_rel["a.txt"].content, b"modified-a\n")
        self.assertEqual(by_rel["src/b.py"].kind, "delete")
        self.assertEqual(by_rel["new.txt"].kind, "add")
        self.assertEqual(by_rel["deeper/n2.py"].kind, "add")
        # 未动过的文件不在清单里
        self.assertNotIn("c.txt", by_rel)

    def test_merge_clean_apply_and_undo(self):
        # 主工作区保持基线状态，副本改动应全部应用且经主会话检查点
        session = Session(self.ws, self.root / "sessions")
        path, _branch, _base = worktree.create_worktree(self.ws, "wt1")
        (path / "a.txt").write_text("merged-a\n", encoding="utf-8", newline="\n")
        (path / "new.txt").write_text("brand-new\n", encoding="utf-8", newline="\n")
        changes = worktree.collect_changes(path)
        outcome = worktree.merge_changes(changes, self.ws, session)
        self.assertEqual(outcome["conflicts"], [])
        self.assertEqual(len(outcome["applied"]), 2)
        self.assertEqual((self.ws / "a.txt").read_text(encoding="utf-8"), "merged-a\n")
        self.assertEqual((self.ws / "new.txt").read_text(encoding="utf-8"), "brand-new\n")
        # 检查点可回滚（/undo 依赖）
        records = session.list_checkpoints()
        self.assertTrue(any(r["path"] == "a.txt" for r in records))
        session.undo_last()
        session.undo_last()
        self.assertEqual((self.ws / "a.txt").read_text(encoding="utf-8"), "base-a\n")
        self.assertFalse((self.ws / "new.txt").exists())

    def test_merge_conflict_when_main_changed_after_base(self):
        path, _branch, _base = worktree.create_worktree(self.ws, "wt1")
        (path / "a.txt").write_text("subagent-a\n", encoding="utf-8", newline="\n")
        (path / "new.txt").write_text("brand-new\n", encoding="utf-8", newline="\n")
        # 基线之后主工作区也动了 a.txt：冲突，不自动 rebase；无关文件照常应用
        (self.ws / "a.txt").write_text("main-local-a\n", encoding="utf-8", newline="\n")
        session = Session(self.ws, self.root / "sessions")
        outcome = worktree.merge_changes(worktree.collect_changes(path), self.ws, session)
        self.assertEqual(len(outcome["conflicts"]), 1)
        self.assertIn("a.txt", outcome["conflicts"][0])
        self.assertIn("主工作区", outcome["conflicts"][0])
        self.assertIn("副本内容预览", outcome["conflicts"][0])
        self.assertEqual((self.ws / "a.txt").read_text(encoding="utf-8"), "main-local-a\n")
        self.assertEqual((self.ws / "new.txt").read_text(encoding="utf-8"), "brand-new\n")

    def test_merge_delete_semantics(self):
        path, _branch, _base = worktree.create_worktree(self.ws, "wt1")
        (path / "src" / "b.py").unlink()
        changes = worktree.collect_changes(path)
        session = Session(self.ws, self.root / "sessions")
        # 主工作区 b.py 基线后被改过 → 删除不自动应用，文件保留
        (self.ws / "src" / "b.py").write_text("y = 2\n", encoding="utf-8", newline="\n")
        outcome = worktree.merge_changes(changes, self.ws, session)
        self.assertEqual(len(outcome["conflicts"]), 1)
        self.assertTrue((self.ws / "src" / "b.py").exists())
        # 主工作区恢复基线 → 删除应用（重建基线内容让 git diff 归零），且可 undo 恢复
        (self.ws / "src" / "b.py").write_text("x = 1\n", encoding="utf-8", newline="\n")
        outcome = worktree.merge_changes(changes, self.ws, session)
        self.assertEqual(outcome["conflicts"], [])
        self.assertFalse((self.ws / "src" / "b.py").exists())
        session.undo_last()
        self.assertEqual((self.ws / "src" / "b.py").read_text(encoding="utf-8"), "x = 1\n")

    def test_merge_add_conflict_when_target_exists(self):
        session = Session(self.ws, self.root / "sessions")
        (self.ws / "new.txt").write_text("main-version\n", encoding="utf-8", newline="\n")
        outcome = worktree.merge_changes(
            [worktree.FileChange("new.txt", "add", b"sub-version\n")], self.ws, session)
        self.assertEqual(len(outcome["conflicts"]), 1)
        self.assertEqual((self.ws / "new.txt").read_text(encoding="utf-8"), "main-version\n")


# --------------------------------------------------------------------------
# 工具/权限/编排接线
# --------------------------------------------------------------------------


class WiringTests(unittest.TestCase):
    """不需要 git 的接线断言：schema / 白名单 / 审批 / 参数校验。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name).resolve() / "ws"
        self.ws.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_task_schema_and_registry(self):
        schema = next(s for s in tools.schemas() if s["function"]["name"] == "task")
        self.assertEqual(
            schema["function"]["parameters"]["properties"]["agent_type"]["enum"],
            ["explore", "review", "research", "write"],
        )
        self.assertIn("parallel", schema["function"]["parameters"]["properties"])
        names = [s["function"]["name"] for s in tools.schemas()]
        self.assertIn("merge_worktree", names)
        self.assertEqual(len(names), 15)  # v0.9.0 新增 merge_worktree

    def test_write_tools_whitelist_boundaries(self):
        for name in ("write_file", "edit_file", "run_shell", "todo_write"):
            self.assertIn(name, subagent.WRITE_TOOLS)
        for name in ("web_search", "web_fetch", "task", "merge_worktree", "memory_append"):
            self.assertNotIn(name, subagent.WRITE_TOOLS)  # 禁网络 / 禁套娃 / 禁合并（合并权在主代理）

    def test_merge_worktree_policy_gate(self):
        # 默认：允许但要逐次确认（与写文件同级门禁）
        policy = Policy(self.ws)
        decision = policy.check("merge_worktree", {"id": "wt1"})
        self.assertTrue(decision.allowed)
        self.assertTrue(decision.requires_approval)
        # --yes / 项目规则：免逐次
        decision = Policy(self.ws, auto_approve=True).check("merge_worktree", {"id": "wt1"})
        self.assertTrue(decision.allowed)
        self.assertFalse(decision.requires_approval)
        # 只读模式：硬拒（沙箱合并也是写）
        decision = Policy(self.ws, read_only=True).check("merge_worktree", {"id": "wt1"})
        self.assertFalse(decision.allowed)
        self.assertTrue(decision.hard_deny)

    def test_task_parallel_validation(self):
        cfg = Config(workspace=self.ws, auto_approve=True)
        session = Session(self.ws, self.ws / ".agmind" / "sessions")
        ctx = tools.ToolContext(
            workspace=self.ws, session=session, config=cfg,
            spawn_subagent=lambda **kw: tools.ToolResult(True, "should-not-run"),
        )
        # 空数组 / 非数组：工具层直接拒
        result = tools.execute(ctx, "task", {"description": "x", "parallel": []})
        self.assertFalse(result.ok)
        result = tools.execute(ctx, "task", {"description": "x", "parallel": "不是数组"})
        self.assertFalse(result.ok)

    def test_parallel_job_validation_in_orchestrator(self):
        """条目级校验在编排层：缺 description 报错、任务数超上限报错（均不碰 git）。"""
        from agmind import subagent as sa

        cfg = Config(workspace=self.ws, auto_approve=True)
        session = Session(self.ws, self.ws / ".agmind" / "sessions")
        loop = AgentLoop(
            cfg, FakeLLM([]), session,
            Approver(auto=True, console=_SilentConsole()), _SilentConsole(),
        )
        result = sa.run_parallel_subagents(loop, [{"agent_type": "write"}])
        self.assertFalse(result.ok)
        self.assertIn("缺少 description", result.content)
        result = sa.run_parallel_subagents(loop, [{"description": str(i)} for i in range(5)])
        self.assertFalse(result.ok)
        self.assertIn("超过上限", result.content)
        self.assertEqual(loop.parallel_worktrees, {})

    def test_merge_worktree_tool_requires_injection(self):
        cfg = Config(workspace=self.ws)
        session = Session(self.ws, self.ws / ".agmind" / "sessions")
        ctx = tools.ToolContext(workspace=self.ws, session=session, config=cfg)
        result = tools.execute(ctx, "merge_worktree", {"id": "wt1"})
        self.assertFalse(result.ok)
        self.assertIn("不可用", result.content)


# --------------------------------------------------------------------------
# 端到端（FakeLLM 剧本贯通主循环 + 子循环）
# --------------------------------------------------------------------------


@needs_git
class WriteSubagentE2ETests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = GitEnv(git=True)

    def tearDown(self) -> None:
        self.env.close()

    def test_write_single_task_merge_flow(self):
        """单任务 write：副本里改文件 → 主代理拿 diff → merge 后主工作区才有内容。"""
        loop = self.env.loop([
            {"tool": ("task", {"description": "把 a.txt 改成 done", "agent_type": "write"})},
            # 可写子代理（在 worktree 副本里）：改文件 + 总结
            {"tool": ("write_file", {"path": "a.txt", "content": "done-write\n"})},
            {"text": "已在副本中修改 a.txt。"},
            # 主代理：审查 diff 后合并
            {"tool": ("merge_worktree", {"id": "wt1"})},
            {"text": "已合并完成。"},
        ])
        answer = loop.run("改 a.txt")
        self.assertIn("已合并完成", answer)
        # 合并前主工作区从未被写（子代理改动都在副本）
        self.assertEqual((self.env.workspace / "a.txt").read_text(encoding="utf-8"), "done-write\n")
        # worktree 登记表已清理，副本目录已删，检查点记账可回滚
        self.assertEqual(loop.parallel_worktrees, {})
        self.assertFalse((self.env.workspace / ".agmind/tmp/worktrees/wt1").exists())
        records = self.env.session.list_checkpoints()
        self.assertTrue(any(r["path"] == "a.txt" for r in records))
        # 子会话审计面存在
        self.assertTrue(list((self.env.session.dir / "subagents").glob("*/transcript.jsonl")))

    def test_write_merge_conflict_keeps_worktree(self):
        """主工作区在基线后动了同一文件：合并报冲突，本地内容不动，副本保留。"""
        loop = self.env.loop([
            {"tool": ("task", {"description": "改 a.txt", "agent_type": "write"})},
            {"tool": ("write_file", {"path": "a.txt", "content": "subagent-a\n"})},
            {"text": "副本内已修改。"},
            # 主代理抢先在主工作区写了 a.txt（基线后本地改动）
            {"tool": ("write_file", {"path": "a.txt", "content": "main-local-a\n"})},
            {"tool": ("merge_worktree", {"id": "wt1"})},
            {"text": "冲突已知晓。"},
        ])
        loop.run("改 a.txt")
        self.assertEqual((self.env.workspace / "a.txt").read_text(encoding="utf-8"), "main-local-a\n")
        tool_texts = [m["content"] for m in loop.messages if m.get("role") == "tool"]
        self.assertTrue(any("冲突" in t and "未应用" in t for t in tool_texts), tool_texts)
        # 有冲突：副本保留（主代理还能继续处理）
        self.assertIn("wt1", loop.parallel_worktrees)

    def test_write_discard(self):
        loop = self.env.loop([
            {"tool": ("task", {"description": "改 a.txt", "agent_type": "write"})},
            {"tool": ("write_file", {"path": "a.txt", "content": "throwaway\n"})},
            {"text": "已修改。"},
            {"tool": ("merge_worktree", {"id": "wt1", "action": "discard"})},
            {"text": "已丢弃。"},
        ])
        loop.run("改 a.txt")
        self.assertEqual((self.env.workspace / "a.txt").read_text(encoding="utf-8"), "base-a\n")
        self.assertEqual(loop.parallel_worktrees, {})

    def test_write_subagent_sandbox_boundaries(self):
        """可写子代理：出副本写被拒（沙箱）、高危 shell 不再等输入直接拒、套娃仍禁。"""
        loop = self.env.loop([
            {"tool": ("task", {"description": "边界测试", "agent_type": "write"})},
            # 出副本写：policy 拒（allow_outside_workspace=False）
            {"tool": ("write_file", {"path": "../escape.txt", "content": "x"})},
            # 高危命令：子代理无人值守 Approver 直接拒（不挂起）
            {"tool": ("run_shell", {"command": "git push --force origin main"})},
            # 试图派子代理：白名单外
            {"tool": ("task", {"description": "套娃"})},
            {"text": "边界测试完成。"},
            # 主代理收尾
            {"text": "边界已确认。"},
        ])
        loop.run("边界")
        subs_dir = self.env.session.dir / "subagents"
        texts = []
        for msg_file in subs_dir.glob("*/messages.json"):
            texts += [m.get("content", "") for m in json.loads(msg_file.read_text(encoding="utf-8"))]
        self.assertTrue(any("工作区外" in t for t in texts), texts)          # 出副本写被拒
        self.assertTrue(any("高风险" in t and "git" in t for t in texts), texts)  # 高危命令被拒（回灌含规则字样）
        self.assertTrue(any("无权使用工具 task" in t for t in texts), texts)  # 套娃被拒
        # 主工作区与副本外都无越权产物
        self.assertFalse((self.env.root / "escape.txt").exists())

    def test_parallel_two_jobs_and_merge(self):
        """并行两任务：各一份副本、互不干扰；逐个 discard 收尾。"""
        loop = self.env.loop([
            {"tool": ("task", {"parallel": [
                {"description": "任务一：优化 A"},
                {"description": "任务二：优化 B"},
            ]})},
            # 两个子代理各一步文本结论（并发拉剧本，顺序不定，内容可互换）
            {"text": "任务一在副本 wt1 完成。"},
            {"text": "任务二在副本 wt2 完成。"},
            {"tool": ("merge_worktree", {"id": "wt1", "action": "discard"})},
            {"tool": ("merge_worktree", {"id": "wt2", "action": "discard"})},
            {"text": "两任务已处理完毕。"},
        ])
        answer = loop.run("并行优化")
        self.assertIn("两任务已处理完毕", answer)
        tool_texts = [m["content"] for m in loop.messages if m.get("role") == "tool"]
        self.assertTrue(any("[parallel · 2 个可写子代理" in t for t in tool_texts), tool_texts)
        self.assertTrue(any("任务一在副本" in t for t in tool_texts))
        self.assertTrue(any("任务二在副本" in t for t in tool_texts))
        # 两份独立副本都建过、都清理了
        self.assertEqual(loop.parallel_worktrees, {})
        wt_root = self.env.workspace / ".agmind/tmp/worktrees"
        self.assertEqual([p.name for p in wt_root.iterdir()] if wt_root.exists() else [], [])

    def test_parallel_changes_lands_via_merge(self):
        """并行子代理的真改动经 merge 落到主工作区（write→diff→merge 全链路一次打通）。"""
        loop = self.env.loop([
            {"tool": ("task", {"parallel": [{"description": "给 src/b.py 加常量"}]})},
            # 可写子代理：先读后改（编辑前必读是工具层铁律），再总结
            {"tool": ("read_file", {"path": "src/b.py"})},
            {"tool": ("edit_file", {"path": "src/b.py", "old_string": "x = 1", "new_string": "x = 1\nK = 42"})},
            {"text": "已在副本里给 b.py 增加 K=42。"},
            {"tool": ("merge_worktree", {"id": "wt1"})},
            {"text": "合并完成。"},
        ])
        loop.run("加常量")
        self.assertIn("K = 42", (self.env.workspace / "src" / "b.py").read_text(encoding="utf-8"))
        self.assertEqual((self.env.workspace / "a.txt").read_text(encoding="utf-8"), "base-a\n")

    def test_parallel_too_many_jobs_rejected(self):
        loop = self.env.loop([
            {"tool": ("task", {"parallel": [{"description": f"任务{i}"} for i in range(5)]})},
            {"text": "任务数超限，已知晓。"},
        ])
        loop.run("超限测试")
        tool_texts = [m["content"] for m in loop.messages if m.get("role") == "tool"]
        self.assertTrue(any("超过上限" in t for t in tool_texts), tool_texts)
        self.assertEqual(loop.parallel_worktrees, {})

    def test_write_requires_git_workspace(self):
        env = self._plain_env()
        try:
            loop = env.loop([
                {"tool": ("task", {"description": "改 a.txt", "agent_type": "write"})},
                {"text": "非 git 工作区，不能派可写子代理。"},
            ])
            loop.run("改文件")
            tool_texts = [m["content"] for m in loop.messages if m.get("role") == "tool"]
            self.assertTrue(any("需要 git 工作区" in t for t in tool_texts), tool_texts)
            self.assertEqual((env.workspace / "a.txt").read_text(encoding="utf-8"), "base-a\n")
        finally:
            env.close()

    @staticmethod
    def _plain_env() -> "GitEnv":
        return GitEnv(git=False)

    def test_parallel_degrades_to_serial_readonly_without_git(self):
        """非 git 工作区 parallel：降级串行只读子代理，头部明确标注。"""
        env = self._plain_env()
        try:
            loop = env.loop([
                {"tool": ("task", {"parallel": [
                    {"description": "任务一：看看 a.txt"}, {"description": "任务二：再看看 a.txt"},
                ]})},
                # 串行派两个只读子代理，各一步结论
                {"text": "任务一结论：a.txt 是基线。"},
                {"text": "任务二结论：确认是基线。"},
                {"text": "降级执行完毕。"},
            ])
            answer = loop.run("并行探索")
            self.assertIn("降级执行完毕", answer)
            tool_texts = [m["content"] for m in loop.messages if m.get("role") == "tool"]
            self.assertTrue(any("parallel 降级" in t and "串行" in t for t in tool_texts), tool_texts)
            self.assertTrue(any("任务一结论" in t for t in tool_texts))
            self.assertEqual(loop.parallel_worktrees, {})
            # 主工作区文件从未被改
            self.assertEqual((env.workspace / "a.txt").read_text(encoding="utf-8"), "base-a\n")
        finally:
            env.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
