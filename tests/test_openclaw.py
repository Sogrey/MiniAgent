"""OpenClaw 配置导入（v0.10.0 攒批）专项：JSON5 解析 / 字段映射 / env 探测 / 合并写入。

实现口径：按 OpenClaw 公开文档与教程构造 fixture（无真实样例，字段口径
已在模块注释声明——如有出入以报错提示为准）。测试注入临时 home 隔离用户级配置。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agmind import openclaw as oc

# 官方文档口径的完整 fixture（JSON5 带注释/尾逗号/单引号；双协议；env 探测；cost）
FIXTURE = """{
  // OpenClaw 模板口径（来源：官方与公开教程，2026-12）
  "models": {
    "mode": "merge",
    "providers": {
      "TaoToken": {
        "baseUrl": "https://taotoken.net/api/v1",
        "apiKey": "sk-test",
        "api": "openai-completions",
        "authHeader": false,
        "models": [
          {
            "id": "gpt-4.1", "name": "GPT-4.1",
            "reasoning": false, "input": ["text"],
            "cost": { "input": 2, "output": 8, "cacheRead": 0, "cacheWrite": 0 },
            "contextWindow": 400000, "maxTokens": 40000,
          },
          {
            "id": "gpt-5.2", "name": "GPT-5.2",
            "reasoning": true, "input": ["text", "image"],
            "cost": { "input": 0, "output": 0 },
            "contextWindow": 400000, "maxTokens": 40000,
          },
        ],
      },
      "TaoToken_Claude": {
        "baseUrl": "https://taotoken.net/api",
        "api": "anthropic-messages",
        "providerAuthEnvVars": ["MISSING_X", "CLAUDE_KEY"],
        "models": [
          { "id": "claude-sonnet-4-5-x", "contextWindow": 200000, "maxTokens": 64000 },
        ],
      },
    },
  },
  "agents": {
    "defaults": {
      "model": { "primary": "TaoToken/gpt-5.2" },
      "models": { "TaoToken/gpt-4.1": { "alias": "GPT4" } },
    },
  },
}
"""


class Json5Tests(unittest.TestCase):
    def test_comments_trailing_commas_and_quotes(self):
        text = """{
  // 行注释
  /* 块
     注释 */
  'single': 'quo\\'ted',
  "url": "https://x/y", // 注释里可能有 ,} ] 这类字符 /* 也一样
  "arr": ['a,]', "b,",],   // 字符串内的 ,] ,} 不许被误伤
  "n": 1,
}"""
        data = oc.parse_json5(text)
        self.assertEqual(data["single"], "quo'ted")
        self.assertEqual(data["url"], "https://x/y")
        self.assertEqual(data["arr"], ["a,]", "b,"])
        self.assertEqual(data["n"], 1)

    def test_block_comment_containing_quotes_and_slashes(self):
        data = oc.parse_json5('{"a": 1 /* "b", ' + "'c' */ , 'd': 2,}")
        self.assertEqual(data, {"a": 1, "d": 2})

    def test_bad_json5_raises_valueerror(self):
        with self.assertRaises(ValueError):
            oc.parse_json5("{not json at all")
        with self.assertRaises(ValueError):
            oc.parse_json5("[1, 2]")  # 顶层数组


class ConvertTests(unittest.TestCase):
    def setUp(self) -> None:
        self.result = oc.convert(oc.parse_json5(FIXTURE), environ={"CLAUDE_KEY": "sk-env"})

    def test_provider_mapping(self):
        by_id = {p["id"]: p for p in self.result.providers}
        token = by_id["TaoToken"]
        self.assertEqual(token["base_url"], "https://taotoken.net/api/v1")
        self.assertEqual(token["api_key"], "sk-test")
        self.assertEqual(token["model"], "gpt-5.2")  # primary 指向本厂商，非首个模型
        self.assertNotIn("compatibility", token)  # openai 是默认，不写
        claude = by_id["TaoToken_Claude"]
        self.assertEqual(claude["compatibility"], "anthropic")
        self.assertEqual(claude["api_key"], "sk-env")  # providerAuthEnvVars 探测
        self.assertEqual(claude["model"], "claude-sonnet-4-5-x")  # 无 primary 指向，取首个

    def test_primary(self):
        self.assertEqual(self.result.primary_provider, "TaoToken")
        self.assertEqual(self.result.primary_model, "gpt-5.2")

    def test_model_meta(self):
        meta = self.result.model_meta
        self.assertEqual(meta["gpt-4.1"]["context_window"], 400_000)
        self.assertEqual(meta["gpt-4.1"]["max_output"], 40_000)
        self.assertEqual(meta["gpt-4.1"]["cost_in"], 2.0)
        self.assertEqual(meta["gpt-4.1"]["cost_out"], 8.0)
        self.assertFalse(meta["gpt-4.1"]["reasoning"])
        self.assertTrue(meta["gpt-5.2"]["reasoning"])
        self.assertTrue(meta["gpt-5.2"]["vision"])  # input 含 image
        self.assertNotIn("cost_in", meta["gpt-5.2"])  # cost=0 不导入
        self.assertEqual(meta["claude-sonnet-4-5-x"]["context_window"], 200_000)

    def test_warnings(self):
        text = "\n".join(self.result.warnings)
        self.assertIn("美元 / 1M tokens", text)  # cost 单位口径提醒
        self.assertIn("别名", text)              # alias 不支持
        self.assertIn("providerAuthEnvVars", text)

    def test_missing_providers_block_raises(self):
        with self.assertRaises(ValueError):
            oc.convert({"models": {}})

    def test_unknown_api_falls_back_openai(self):
        r = oc.convert(
            {"models": {"providers": {"x": {"baseUrl": "https://x/v1", "api": "gemini"}}}}
        )
        self.assertNotIn("compatibility", r.providers[0])
        self.assertTrue(any("gemini" in w for w in r.warnings))

    def test_primary_provider_missing_warns(self):
        r = oc.convert(
            {"models": {"providers": {"a": {"baseUrl": "https://a/v1",
                                            "models": [{"id": "m1", "contextWindow": 100}]}},
             },
             "agents": {"defaults": {"model": {"primary": "ghost/m1"}}}}
        )
        self.assertEqual(r.primary_provider, "")
        self.assertTrue(any("ghost" in w for w in r.warnings))

    def test_empty_api_key_warns_but_imports(self):
        r = oc.convert({"models": {"providers": {"local1": {"baseUrl": "http://localhost:11434/v1"}}}})
        self.assertEqual(r.providers[0]["id"], "local1")
        self.assertTrue(any("apiKey 为空" in w for w in r.warnings))
        self.assertEqual(r.providers[0]["model"], "gpt-4o-mini")  # 无模型清单的兜底
        self.assertEqual(r.model_meta, {})  # 无模型条目则无元数据


class ImportTests(unittest.TestCase):
    """合并写入：providers 按 id 覆盖、model_meta 合并、备份 .bak、坏原配置不阻塞。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.src = self.root / "openclaw.json"
        self.src.write_text(FIXTURE, encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _read_user_config(self) -> dict:
        return json.loads((self.home / ".agmind" / "config.json").read_text(encoding="utf-8"))

    def test_import_into_clean_home(self):
        result, written = oc.import_openclaw(
            self.src, home=self.home, environ={"CLAUDE_KEY": "k"}
        )
        self.assertEqual(written, self.home / ".agmind" / "config.json")
        cfg = self._read_user_config()
        ids = [p["id"] for p in cfg["providers"]]
        self.assertEqual(ids, ["TaoToken", "TaoToken_Claude"])
        self.assertEqual(cfg["provider"], "TaoToken")
        self.assertEqual(cfg["model"], "gpt-5.2")
        self.assertEqual(cfg["model_meta"]["gpt-4.1"]["cost_in"], 2.0)

    def test_merge_preserves_existing_and_overrides_same_id(self):
        user_cfg = self.home / ".agmind" / "config.json"
        user_cfg.parent.mkdir(parents=True)
        user_cfg.write_text(json.dumps({
            "providers": [
                {"id": "deepseek", "base_url": "https://api.deepseek.com/v1", "api_key": "old"},
                {"id": "TaoToken", "base_url": "https://old.example/v1", "model": "old-model"},
            ],
            "model_meta": {"deepseek-chat": {"cost_in": 0.27, "cost_out": 1.1}},
            "temperature": 0.7,
        }), encoding="utf-8")
        oc.import_openclaw(self.src, home=self.home, environ={})
        cfg = self._read_user_config()
        by_id = {p["id"]: p for p in cfg["providers"]}
        self.assertIn("deepseek", by_id)                       # 既有厂商保留
        self.assertEqual(by_id["TaoToken"]["base_url"], "https://taotoken.net/api/v1")  # 同 id 导入覆盖
        self.assertEqual(by_id["TaoToken"]["model"], "gpt-5.2")
        self.assertEqual(cfg["temperature"], 0.7)              # 其他字段不动
        self.assertEqual(cfg["model_meta"]["deepseek-chat"]["cost_in"], 0.27)  # 既存元数据保留
        self.assertIn("gpt-5.2", cfg["model_meta"])            # 导入元数据并入
        self.assertEqual(cfg["provider"], "TaoToken")
        # 备份存在且内容是导入前的原配置
        bak = user_cfg.with_suffix(".json.bak")
        self.assertTrue(bak.is_file())
        self.assertEqual(json.loads(bak.read_text(encoding="utf-8"))["provider"] if "provider" in
                         json.loads(bak.read_text(encoding="utf-8")) else None, None)  # 原配置无 provider

    def test_bad_user_config_does_not_block(self):
        user_cfg = self.home / ".agmind" / "config.json"
        user_cfg.parent.mkdir(parents=True)
        user_cfg.write_text("{broken json", encoding="utf-8")
        result, _written = oc.import_openclaw(self.src, home=self.home, environ={})
        cfg = self._read_user_config()
        self.assertEqual(len(cfg["providers"]), 2)  # 坏原配置从空合并（备份保留现场）
        self.assertTrue(user_cfg.with_suffix(".json.bak").is_file())

    def test_missing_source_raises(self):
        with self.assertRaises(FileNotFoundError):
            oc.import_openclaw(self.root / "nope.json", home=self.home)

    def test_default_path_is_dot_openclaw(self):
        src = self.home / ".openclaw" / "openclaw.json"
        src.parent.mkdir(parents=True)
        src.write_text(json.dumps(
            {"models": {"providers": {
                "a": {"baseUrl": "https://a/v1", "models": [{"id": "m"}]},
             },
             },
             "agents": {"defaults": {"model": {"primary": "a/m"}}}}
        ), encoding="utf-8")
        result, _ = oc.import_openclaw(None, home=self.home)  # path=None → 默认位置
        self.assertEqual(result.primary_provider, "a")


if __name__ == "__main__":
    unittest.main(verbosity=2)
