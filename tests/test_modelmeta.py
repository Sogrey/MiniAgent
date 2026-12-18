"""模型元数据（v0.10.0）专项：双层解析优先级 / 预算自动推导 / 终端展示面。

数据源定稿：内置表只收经典规格（不收价格），config.model_meta 是主渠道
（字段级覆盖、精确键 + 前缀* 通配）；端点探测不做（见 modelmeta 模块注释）。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agmind import cli, modelmeta
from agmind.config import Config


class ResolveTests(unittest.TestCase):
    def test_builtin_exact(self):
        meta = modelmeta.resolve("gpt-4o")
        self.assertEqual(meta.context_window, 128_000)
        self.assertTrue(meta.vision)
        self.assertEqual(meta.source, "builtin")
        self.assertFalse(modelmeta.has_price(meta))  # 内置表刻意不收价格

    def test_builtin_prefix_chain(self):
        # 内置表没有的同类新变体走族前缀
        meta = modelmeta.resolve("claude-opus-4-7")
        self.assertEqual(meta.context_window, 200_000)
        self.assertEqual(meta.source, "builtin-prefix")
        # moonshot-v1 变体名自带窗口后缀
        self.assertEqual(modelmeta.resolve("moonshot-v1-32k").context_window, 32_768)
        self.assertEqual(modelmeta.resolve("moonshot-v1-8k").context_window, 8_192)
        # 推理族
        self.assertTrue(modelmeta.resolve("deepseek-r1-0528").reasoning)

    def test_unknown_model_is_honest(self):
        meta = modelmeta.resolve("my-private-llm-9000")
        self.assertIsNone(meta.context_window)
        self.assertEqual(meta.source, "unknown")

    def test_config_exact_overrides_builtin_field_level(self):
        # 只声明 cost：窗口等字段仍回落内置表
        meta = modelmeta.resolve("gpt-4o", {"gpt-4o": {"cost_in": 1.0, "cost_out": 3.0}})
        self.assertEqual(meta.context_window, 128_000)  # 来自内置
        self.assertEqual(meta.cost_in, 1.0)
        self.assertTrue(modelmeta.has_price(meta))
        self.assertEqual(meta.source, "config")

    def test_config_wildcard_then_exact_merge(self):
        """通配打底 + 精确键字段级覆盖（配置轨内部的合并）。"""
        meta = modelmeta.resolve(
            "deepseek-v4",
            {"deepseek-*": {"context_window": 200_000}, "deepseek-v4": {"cost_in": 0.5}},
        )
        self.assertEqual(meta.context_window, 200_000)
        self.assertEqual(meta.cost_in, 0.5)
        self.assertEqual(meta.source, "config")

    def test_config_wildcard_best_prefix_wins(self):
        meta = modelmeta.resolve(
            "deepseek-v4", {"deep*": {"context_window": 10}, "deepseek-*": {"context_window": 20}}
        )
        self.assertEqual(meta.context_window, 20)  # 最长前缀优先

    def test_invalid_entries_are_ignored(self):
        self.assertIsNone(modelmeta.resolve("gpt-4o", {"gpt-4o": "not-a-dict"}).cost_in)
        self.assertEqual(modelmeta.resolve("gpt-4o", {"gpt-4o": {"context_window": "abc"}}).context_window, 128_000)
        self.assertEqual(modelmeta.resolve("plain-x", None).source, "unknown")

    def test_estimate_cost(self):
        meta = modelmeta.ModelMeta(cost_in=1.0, cost_out=2.0)
        self.assertAlmostEqual(modelmeta.estimate_cost(meta, 1_000_000, 500_000), 2.0)
        self.assertIsNone(modelmeta.estimate_cost(modelmeta.ModelMeta(cost_in=1.0), 100, 100))  # 半价目拒算


class BudgetTests(unittest.TestCase):
    """上下文预算自动推导：只在用户未显式配置时生效，且只收缩不扩张。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.workspace = self.root / "ws"
        self.workspace.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _load(self, **fields) -> Config:
        (self.workspace / "config.json").write_text(
            json.dumps(fields, ensure_ascii=False), encoding="utf-8"
        )
        return Config.load(self.workspace, user_home=self.home)

    def test_budget_auto_for_small_window(self):
        cfg = self._load(
            model="tiny-32k",
            model_meta={"tiny-32k": {"context_window": 32_000}},
        )
        self.assertEqual(cfg.context_budget_tokens, 27_200)  # 32000*85%
        self.assertTrue(cfg.context_budget_auto)
        self.assertEqual(cfg.keep_recent_tokens, 10_880)  # clamp 到 budget*40%

    def test_budget_untouched_for_unknown_model(self):
        cfg = self._load(model="mystery-model-x")
        self.assertEqual(cfg.context_budget_tokens, 96_000)
        self.assertFalse(cfg.context_budget_auto)

    def test_budget_wide_window_capped(self):
        cfg = self._load(model="gpt-4.1")  # 1M 窗口
        self.assertEqual(cfg.context_budget_tokens, 96_000)  # 上限不扩张
        self.assertTrue(cfg.context_budget_auto)  # 但来源标注自动推导
        self.assertEqual(cfg.keep_recent_tokens, 24_000)  # 未收缩，keep_recent 不动

    def test_explicit_budget_wins(self):
        cfg = self._load(
            model="tiny-32k",
            context_budget_tokens=50_000,
            model_meta={"tiny-32k": {"context_window": 32_000}},
        )
        self.assertEqual(cfg.context_budget_tokens, 50_000)
        self.assertFalse(cfg.context_budget_auto)

    def test_explicit_keep_recent_not_clamped(self):
        cfg = self._load(
            model="tiny-32k",
            keep_recent_tokens=20_000,
            model_meta={"tiny-32k": {"context_window": 32_000}},
        )
        self.assertEqual(cfg.context_budget_tokens, 27_200)
        self.assertEqual(cfg.keep_recent_tokens, 20_000)  # 显式保留最近窗口不被联动

    def test_apply_on_model_switch(self):
        cfg = self._load(model="tiny-32k", model_meta={"tiny-32k": {"context_window": 32_000}})
        self.assertEqual(cfg.context_budget_tokens, 27_200)
        cfg.model = "gpt-4o"  # 会话内 /model 切换后的等效动作
        cfg.apply_model_meta()
        self.assertEqual(cfg.context_budget_tokens, 96_000)  # 128k 模型 → 回到上限
        self.assertEqual(cfg.model_meta_resolved.source, "builtin")


class SurfaceTests(unittest.TestCase):
    """终端展示面：/model status 元数据行与 /cost 计价行。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.ws = self.root / "ws"
        self.ws.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _cfg(self, **fields) -> Config:
        (self.ws / "config.json").write_text(json.dumps(fields), encoding="utf-8")
        return Config.load(self.ws, user_home=self.home)

    class _LLM:
        last_latency_ms = None
        last_model = ""
        last_error = ""

    def test_status_line_shows_meta_and_source(self):
        cfg = self._cfg(model="gpt-4o")
        lines = "\n".join(cli._model_status_lines(cfg, self._LLM(), probe=False))
        self.assertIn("元数据", lines)
        self.assertIn("窗口 128,000", lines)
        self.assertIn("多模态", lines)
        self.assertIn("内置", lines)

    def test_status_line_config_source(self):
        cfg = self._cfg(
            model="my-local", model_meta={"my-local": {"context_window": 65_536}}
        )
        lines = "\n".join(cli._model_status_lines(cfg, self._LLM(), probe=False))
        self.assertIn("配置覆盖", lines)
        self.assertIn("窗口 65,536", lines)

    def test_cost_line_without_price_guides(self):
        cfg = self._cfg(model="gpt-4o")
        line = cli._usage_cost_line(cfg, {"prompt_tokens": 1000, "completion_tokens": 500})
        self.assertIn("未配置价目", line)
        self.assertIn("cost_in", line)

    def test_cost_line_with_price(self):
        cfg = self._cfg(model="my-local", model_meta={"my-local": {"cost_in": 1.0, "cost_out": 2.0}})
        line = cli._usage_cost_line(cfg, {"prompt_tokens": 1_000_000, "completion_tokens": 500_000})
        self.assertIn("≈ $2.0000", line)


if __name__ == "__main__":
    unittest.main(verbosity=2)
