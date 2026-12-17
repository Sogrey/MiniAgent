"""发版半自动脚本 tools/release.py：版本同步/回滚/前置检查的纯函数与流程测试。"""
from __future__ import annotations

import importlib.util
import io
import os
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

_RELEASE = Path(__file__).resolve().parents[1] / "tools" / "release.py"
_spec = importlib.util.spec_from_file_location("release_tools", _RELEASE)
release_tools = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(release_tools)


def _make_root(tmp: Path) -> Path:
    root = tmp / "repo"
    root.mkdir()
    # v0.8.2 起 pyproject dynamic 化（version 从 __init__.py 动态取，不再手写静态字段）
    (root / "pyproject.toml").write_text('name = "agmind"\n', encoding="utf-8")
    (root / "agmind").mkdir()
    (root / "agmind" / "__init__.py").write_text('__version__ = "0.6.7"\n', encoding="utf-8")
    (root / "agmind" / "mcp.py").write_text('CLIENT_INFO = {"name": "agmind", "version": "0.6.7"}\n', encoding="utf-8")
    tests_dir = root / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_smoke.py").write_text(
        "import unittest\n\nclass T(unittest.TestCase):\n    def test_ok(self): pass\n", encoding="utf-8")
    return root


def _rmtree_force(path: Path) -> None:
    """Windows 下 .git 只读对象 + 句柄延迟释放会让单次 rmtree 失败：\n    清只读属性后带间隔重试三次，最后兑底 ignore_errors（漏删留系统清）。"""
    for attempt in range(3):
        try:
            shutil.rmtree(path)
            return
        except OSError:
            for child in path.rglob("*"):
                try:
                    os.chmod(child, stat.S_IWRITE)
                except OSError:
                    pass
            try:
                os.chmod(path, stat.S_IWRITE)
            except OSError:
                pass
            time.sleep(0.3 * (attempt + 1))  # 等杀毒/索引器释放句柄
    shutil.rmtree(path, ignore_errors=True)  # 最后兜底：漏删留系统清，不让 tearDown 崩


class ReleaseVersionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = _make_root(Path(self.tmp.name))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _bump(self, root, version, skip_tests=True):
        with redirect_stdout(io.StringIO()):
            return release_tools.bump(root=root, version=version, skip_tests=skip_tests)

    def test_read_versions_and_consistency(self):
        ok, versions = release_tools.versions_consistent(self.root)
        self.assertTrue(ok)
        self.assertEqual(set(versions.values()), {"0.6.7"})

    def test_consistency_detects_mismatch(self):
        path = self.root / "agmind" / "mcp.py"
        path.write_text('CLIENT_INFO = {"name": "agmind", "version": "0.6.6"}\n', encoding="utf-8")
        ok, _ = release_tools.versions_consistent(self.root)
        self.assertFalse(ok)

    def test_bump_replaces_version_sources(self):
        self.assertEqual(self._bump(self.root, "9.9.9"), 0)
        ok, versions = release_tools.versions_consistent(self.root)
        self.assertTrue(ok)
        self.assertEqual(set(versions.values()), {"9.9.9"})
        # pyproject 已 dynamic 化：不再在 VERSION_PATTERNS 里（只读写两处代码）
        self.assertNotIn("pyproject.toml", versions)

    def test_bump_rejects_bad_version_format(self):
        self.assertEqual(self._bump(self.root, "abc"), 1)
        self.assertEqual(release_tools.read_versions(self.root)["agmind/__init__.py"], "0.6.7")

    def test_bump_rolls_back_on_pattern_miss(self):
        # mcp.py 没有版本号模式（命中 0 次）→ 中止并回滚已改的 __init__.py
        (self.root / "agmind" / "mcp.py").write_text("CLIENT_INFO = {}\n", encoding="utf-8")
        self.assertEqual(self._bump(self.root, "9.9.9"), 1)
        self.assertEqual(release_tools.read_versions(self.root)["agmind/__init__.py"], "0.6.7")

    def test_check_blocked_outside_git(self):
        # 非工作目录：分支拿不到 → 判 dev 阻塞；临时目录无 git → 视为干净但不满足 dev
        with redirect_stdout(io.StringIO()):
            self.assertEqual(release_tools.check(root=self.root), 1)


class ReleaseGitGuardTests(unittest.TestCase):
    """需要真实 git 的守卫：工作区脏 → bump/tag 前置拒绝。"""

    def setUp(self) -> None:
        # ignore_cleanup_errors：Windows 下 .git 只读对象偶发锁住清理（GC 噪音，不影响判定）
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = _make_root(Path(self.tmp.name))
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "-C", str(self.root), "add", "-A"], check=True)
        subprocess.run(
            ["git", "-C", str(self.root), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init"],
            check=True,
        )

    def tearDown(self) -> None:
        _rmtree_force(self.root)
        try:
            self.tmp.cleanup()
        except OSError:
            pass  # Windows 句柄延迟释放：漏删留系统清，不让 tearDown 偶发崩

    def test_bump_aborts_on_dirty_worktree(self):
        (self.root / "scratch.txt").write_text("dirty", encoding="utf-8")
        with redirect_stdout(io.StringIO()):
            code = release_tools.bump(root=self.root, version="9.9.9", skip_tests=True)
        self.assertEqual(code, 1)
        self.assertEqual(release_tools.read_versions(self.root)["agmind/__init__.py"], "0.6.7")

    def test_bump_full_flow_updates_badges(self):
        """skip_tests=False 走真测试（假仓库 1 例）→ README 双语 badge 同步顺带验证。"""
        for name in ("README.md", "README.en.md"):
            (self.root / name).write_text(
                "[![version](https://img.shields.io/badge/version-0.6.7-olive.svg)](#x)\n"
                "[![tests](https://img.shields.io/badge/tests-100%20passing-brightgreen.svg)](#x)\n",
                encoding="utf-8",
            )
        subprocess.run(["git", "-C", str(self.root), "add", "-A"], check=True)
        subprocess.run(
            ["git", "-C", str(self.root), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "docs"],
            check=True,
        )
        with redirect_stdout(io.StringIO()):
            code = release_tools.bump(root=self.root, version="9.9.9")
        self.assertEqual(code, 0)
        for name in ("README.md", "README.en.md"):
            text = (self.root / name).read_text(encoding="utf-8")
            self.assertIn("version-9.9.9-olive.svg", text)
            self.assertIn("tests-1%20passing-brightgreen.svg", text)  # 假仓库只有 1 例 smoke

    def test_tag_aborts_when_version_mismatch(self):
        with redirect_stdout(io.StringIO()):
            code = release_tools.tag(root=self.root, version="9.9.9")
        self.assertEqual(code, 1)  # 版本三处 0.6.7 ≠ 9.9.9，且测试命令在假仓库跑不绿

    def test_push_requires_local_tag(self):
        with redirect_stdout(io.StringIO()):
            code = release_tools.push(root=self.root, version="9.9.9")
        self.assertEqual(code, 1)  # 版本不一致先挡住；即使一致也要求本地 tag 存在


class ReleaseHelpersTests(unittest.TestCase):
    """badge 自动化 / 全绿指纹复用 / 行数表整块生成（v0.6.8 发版复盘优化）。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = _make_root(Path(self.tmp.name))
        for name in ("README.md", "README.en.md"):
            (self.root / name).write_text(
                "[![version](https://img.shields.io/badge/version-0.6.7-olive.svg)](#x)\n"
                "[![tests](https://img.shields.io/badge/tests-100%20passing-brightgreen.svg)](#x)\n",
                encoding="utf-8",
            )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_replace_badges_updates_both_readmes(self):
        updated = release_tools.replace_badges(self.root, "9.9.9", 376)
        self.assertEqual(updated, 2)
        for name in ("README.md", "README.en.md"):
            text = (self.root / name).read_text(encoding="utf-8")
            self.assertIn("version-9.9.9-olive.svg", text)
            self.assertIn("tests-376%20passing-brightgreen.svg", text)

    def test_fingerprint_changes_with_code(self):
        fp1 = release_tools.code_fingerprint(self.root)
        (self.root / "agmind" / "newmod.py").write_text("x = 1\n", encoding="utf-8")
        fp2 = release_tools.code_fingerprint(self.root)
        self.assertNotEqual(fp1, fp2)
        self.assertEqual(fp2, release_tools.code_fingerprint(self.root))  # 同内容稳定

    def test_green_marker_reuse_and_invalidation(self):
        calls = []

        def fake_run(cmd, cwd=None):
            calls.append(1)
            return 0, "Ran 5 tests\nOK"
        # 首次：无标记 → 跑真测试（假仓库 1 例 smoke）并写标记
        with redirect_stdout(io.StringIO()):
            ok, total = release_tools.run_full_tests(self.root, "9.9.9")
        self.assertTrue(ok)
        self.assertEqual(total, 1)
        # 代码未变 → 复用，不再跑
        with patch.object(release_tools, "run", side_effect=fake_run), redirect_stdout(io.StringIO()):
            ok2, _ = release_tools.run_full_tests(self.root, "9.9.9")
        self.assertTrue(ok2)
        self.assertEqual(calls, [])  # 0 次子进程
        # 代码变了 → 失效重跑
        (self.root / "agmind" / "newmod.py").write_text("x = 2\n", encoding="utf-8")
        with patch.object(release_tools, "run", side_effect=fake_run), redirect_stdout(io.StringIO()):
            ok3, _ = release_tools.run_full_tests(self.root, "9.9.9")
        self.assertTrue(ok3)
        self.assertEqual(len(calls), 1)

    def test_full_tests_failure_prints_output_tail(self):
        """bump 失败时直接看到哪个用例炸了，不用再花一轮全量重跑去定位。"""
        def fake_run(cmd, cwd=None):
            return 1, "Ran 5 tests\nFAILED (failures=1)\nAssertionError: boom in test_x"
        with patch.object(release_tools, "run", side_effect=fake_run), \
                redirect_stdout(io.StringIO()) as buf:
            ok, _ = release_tools.run_full_tests(self.root, "9.9.9")
        self.assertFalse(ok)
        self.assertIn("boom in test_x", buf.getvalue())

    def test_fingerprint_covers_eval_fixtures(self):
        """fixtures 是回放测试的直接输入，必须进指纹；报告/traces 不进。"""
        fp1 = release_tools.code_fingerprint(self.root)
        fx = self.root / "evals" / "fixtures"
        fx.mkdir(parents=True)
        (fx / "t001.llm.json").write_text("[]", encoding="utf-8")
        self.assertNotEqual(fp1, release_tools.code_fingerprint(self.root))
        # 同一内容稳定
        self.assertEqual(release_tools.code_fingerprint(self.root), release_tools.code_fingerprint(self.root))

    def test_module_table_covers_known_and_flags_unknown(self):
        text = release_tools.module_table(self.root)
        self.assertIn("agmind/", text)
        self.assertIn("__init__.py", text)
        self.assertNotIn("新模块", text)
        # 真仓库：所有模块都应已登记（不出现「新模块」提醒）
        real = release_tools.module_table()
        self.assertNotIn("新模块", real)
        self.assertIn("编排心脏", real)

    def test_merge_step_uses_no_ff(self):
        # 直接读源码钉死：--push 的 merge 步必须 --no-ff（main 每版本一个 merge 节点）
        source = Path(release_tools.__file__).read_text(encoding="utf-8")
        self.assertIn('"--no-ff", "dev"', source)


if __name__ == "__main__":
    unittest.main()
