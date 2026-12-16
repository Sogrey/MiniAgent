"""厂商预设与模型列表拉取（v0.6.6）：预设、配置解析、--init 落盘、CLI 临时参数。"""
from __future__ import annotations

import io
import json
import tempfile
import time
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from miniagent import cli
from miniagent.config import Config
from miniagent.providers import (
    ProviderError,
    cached_models,
    fetch_models,
    fetch_models_cached,
    get_provider,
    load_models_cache,
    merge_model_choices,
    merge_provider_block,
    resolve_provider_defaults,
    save_models_cache,
)

CLEAN_ENV = {
    "MINIAGENT_API_KEY": "",
    "OPENAI_API_KEY": "",
    "MINIAGENT_BASE_URL": "",
    "MINIAGENT_MODEL": "",
    "TELEAI_API_KEY": "",
    "DEEPSEEK_API_KEY": "",
}


def _entries(data: dict) -> dict:
    """--init 落盘断言辅助：数组形式 providers → {id: block}（兼容旧对象形式）。"""
    providers = data["providers"]
    if isinstance(providers, list):
        return {e["id"]: e for e in providers}
    return providers


class PresetTests(unittest.TestCase):
    def test_teleai_preset_present(self):
        preset = get_provider("teleai")
        self.assertIsNotNone(preset)
        self.assertEqual(preset.base_url, "https://api-maas.teleai.com.cn/v1")
        self.assertIn("Xing4.1-Preview", preset.models)
        self.assertEqual(preset.env_key, "TELEAI_API_KEY")

    def test_unknown_provider_returns_none(self):
        self.assertIsNone(get_provider("no-such-vendor"))

    def test_resolve_defaults_block_first_then_env(self):
        import os

        with patch.dict(os.environ, {"TELEAI_API_KEY": "sk-env", "MINIAGENT_API_KEY": "sk-generic"}, clear=False):
            block = {"base_url": "https://block.example/v1", "api_key": "sk-block", "model": "m-block"}
            got = resolve_provider_defaults("teleai", block, os.environ)
            self.assertEqual(got, {"base_url": "https://block.example/v1", "api_key": "sk-block", "model": "m-block"})
            got = resolve_provider_defaults("teleai", {}, os.environ)
            self.assertEqual(got["base_url"], "https://api-maas.teleai.com.cn/v1")
            self.assertEqual(got["api_key"], "sk-env")
            self.assertEqual(got["model"], "Xing4.1-Preview")

    def test_merge_provider_block_keeps_others_and_drops_legacy_top_level(self):
        existing = {
            "temperature": 0.3,
            "base_url": "https://legacy.example/v1",
            "model": "legacy-model",
            "api_key": "legacy-key",
            "providers": {"deepseek": {"base_url": "https://api.deepseek.com/v1", "api_key": "sk-d"}},
        }
        merged = merge_provider_block(existing, "teleai", "https://api-maas.teleai.com.cn/v1", "sk-t", "Xing4.1-Preview")
        self.assertEqual(merged["provider"], "teleai")
        self.assertNotIn("base_url", merged)  # 顶层旧字段移除，避免压住 provider 选择
        self.assertEqual(merged["temperature"], 0.3)  # 其他设置保留
        # 落盘格式是数组（每条带 id），旧对象形式自动迁移
        self.assertIsInstance(merged["providers"], list)
        entries = {e["id"]: e for e in merged["providers"]}
        self.assertIn("deepseek", entries)
        self.assertEqual(entries["deepseek"]["api_key"], "sk-d")
        self.assertEqual(entries["teleai"]["model"], "Xing4.1-Preview")
        self.assertEqual(sorted(entries["teleai"].keys()), ["api_key", "base_url", "id", "model"])

    def test_merge_provider_block_array_input_stays_array(self):
        """新数组形式输入：保持数组、顺序不变，新厂商追加到末尾。"""
        existing = {
            "provider": "deepseek",
            "providers": [
                {"id": "deepseek", "base_url": "https://api.deepseek.com/v1", "api_key": "sk-d", "model": "deepseek-chat"},
            ],
        }
        merged = merge_provider_block(existing, "teleai", "https://api-maas.teleai.com.cn/v1", "sk-t", "Xing4.1-Preview")
        self.assertEqual(merged["provider"], "teleai")
        self.assertIsInstance(merged["providers"], list)
        self.assertEqual([e["id"] for e in merged["providers"]], ["deepseek", "teleai"])  # 先配置的在前

    def test_merge_provider_block_blank_key_not_stored(self):
        merged = merge_provider_block({}, "ollama", "http://localhost:11434/v1", "", "qwen3-coder")
        entries = {e["id"]: e for e in merged["providers"]}
        self.assertNotIn("api_key", entries["ollama"])

    def test_providers_to_map_forms(self):
        from miniagent.providers import providers_to_list, providers_to_map

        array_form = [
            {"id": "teleai", "base_url": "https://api-maas.teleai.com.cn/v1"},
            {"id": "deepseek", "base_url": "https://api.deepseek.com/v1"},
            "垃圾条目",
            {"no_id": True},  # 无 id 的条目跳过
        ]
        mapping = providers_to_map(array_form)
        self.assertEqual(sorted(mapping), ["deepseek", "teleai"])
        self.assertNotIn("id", mapping["teleai"])  # id 剥离
        # 旧对象形式兼容
        legacy = providers_to_map({"teleai": {"base_url": "u"}, "bad": 1})
        self.assertEqual(legacy, {"teleai": {"base_url": "u"}})
        # 往返：map → list 带 id；顺序保留
        self.assertEqual([e["id"] for e in providers_to_list(mapping)], ["teleai", "deepseek"])
        self.assertEqual(providers_to_map(None), {})  # 缺字段不炸


class _FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self) -> bytes:
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FetchModelsTests(unittest.TestCase):
    def test_openai_shape_dedup_and_sort(self):
        payload = json.dumps({"data": [{"id": "zeta"}, {"id": "alpha"}, {"id": "alpha"}]}).encode("utf-8")
        with patch("miniagent.providers.urllib.request.urlopen", return_value=_FakeResponse(payload)):
            self.assertEqual(fetch_models("https://api.example.com/v1", "k"), ["alpha", "zeta"])

    def test_ollama_models_shape_and_bare_ids(self):
        payload = json.dumps({"models": [{"name": "qwen3-coder"}, {"name": "llama3.1"}]}).encode("utf-8")
        with patch("miniagent.providers.urllib.request.urlopen", return_value=_FakeResponse(payload)):
            self.assertEqual(fetch_models("http://localhost:11434/v1"), ["llama3.1", "qwen3-coder"])

    def test_auth_header_sent_and_401_hint(self):
        captured = {}

        def fake_urlopen(req, timeout=15.0):
            captured["auth"] = req.headers.get("Authorization")
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)

        with patch("miniagent.providers.urllib.request.urlopen", side_effect=fake_urlopen):
            with self.assertRaises(ProviderError) as ctx:
                fetch_models("https://api.example.com/v1", "sk-x")
        self.assertEqual(captured["auth"], "Bearer sk-x")
        self.assertIn("鉴权", str(ctx.exception))

    def test_bad_scheme_rejected(self):
        with self.assertRaises(ProviderError):
            fetch_models("ftp://example.com")


class ProviderConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name).resolve()
        self.home = self.ws / "home"
        self.user_file = self.home / ".mini-agent" / "config.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write_user(self, data: dict) -> None:
        self.user_file.parent.mkdir(parents=True, exist_ok=True)
        self.user_file.write_text(json.dumps(data), encoding="utf-8")

    def _load(self, **overrides) -> Config:
        merged = {"stream": False}
        merged.update(overrides)
        return Config.load(self.ws, {k: v for k, v in merged.items() if v is not None}, user_home=self.home)

    def test_provider_block_supplies_endpoint_and_model(self):
        self._write_user({
            "provider": "teleai",
            "providers": {"teleai": {"api_key": "sk-t"}},  # 旧对象形式：兼容读取
        })
        with patch.dict("os.environ", CLEAN_ENV, clear=False):
            cfg = self._load()
        self.assertEqual(cfg.provider, "teleai")
        self.assertEqual(cfg.base_url, "https://api-maas.teleai.com.cn/v1")
        self.assertEqual(cfg.model, "Xing4.1-Preview")
        self.assertEqual(cfg.api_key, "sk-t")

    def test_provider_array_form_loads(self):
        """落盘主格式：数组（每条带 id），多厂商预留、provider 选当前生效的一个。"""
        self._write_user({
            "provider": "deepseek",
            "providers": [
                {"id": "teleai", "base_url": "https://api-maas.teleai.com.cn/v1", "api_key": "sk-t", "model": "Xing4.1-Preview"},
                {"id": "deepseek", "base_url": "https://api.deepseek.com/v1", "api_key": "sk-d", "model": "deepseek-chat"},
            ],
        })
        with patch.dict("os.environ", CLEAN_ENV, clear=False):
            cfg = self._load()
        self.assertEqual(cfg.provider, "deepseek")
        self.assertEqual(cfg.base_url, "https://api.deepseek.com/v1")
        self.assertEqual(cfg.model, "deepseek-chat")
        self.assertEqual(cfg.api_key, "sk-d")
        # 会话内切换到数组里另一家：端点/模型/key 一起换
        cfg.select_provider("teleai")
        self.assertEqual(cfg.base_url, "https://api-maas.teleai.com.cn/v1")
        self.assertEqual(cfg.api_key, "sk-t")
        self.assertEqual(cfg.provider, "teleai")
        with self.assertRaises(ValueError):
            cfg.select_provider("nope")  # 数组外的未知 id 拒绝

    def test_toplevel_explicit_fields_beat_provider_block(self):
        self._write_user({
            "provider": "teleai",
            "providers": {"teleai": {"model": "Xing4.1-Preview", "api_key": "sk-block"}},
            "model": "my-model",
        })
        with patch.dict("os.environ", CLEAN_ENV, clear=False):
            cfg = self._load()
        self.assertEqual(cfg.model, "my-model")
        self.assertEqual(cfg.api_key, "sk-block")

    def test_unknown_provider_falls_back_with_warning(self):
        self._write_user({"provider": "no-such-vendor", "base_url": "https://fallback.example/v1", "model": "m"})
        with patch.dict("os.environ", CLEAN_ENV, clear=False), redirect_stdout(io.StringIO()):
            cfg = self._load()
        self.assertEqual(cfg.provider, "")
        self.assertEqual(cfg.base_url, "https://fallback.example/v1")
        self.assertEqual(cfg.model, "m")

    def test_select_provider_switches_endpoint_model_key(self):
        cfg = Config(workspace=self.ws)
        cfg.providers = {
            "custom": {"base_url": "https://gw.internal/v1", "model": "glm-internal", "api_key": "sk-gw"},
            "deepseek": {"base_url": "https://api.deepseek.com/v1"},
        }
        cfg.base_url = "https://old.example/v1"
        cfg.model = "old"
        cfg.api_key = "sk-old"
        with patch.dict("os.environ", CLEAN_ENV, clear=False):
            name = cfg.select_provider("custom")
            self.assertIn("自定义", name)
            self.assertEqual(cfg.base_url, "https://gw.internal/v1")
            self.assertEqual(cfg.model, "glm-internal")
            self.assertEqual(cfg.api_key, "sk-gw")
            # 预设厂商无块时用预设端点；key 解析不到就清空，避免拿旧厂 key 打新厂
            cfg.select_provider("deepseek")
            self.assertEqual(cfg.base_url, "https://api.deepseek.com/v1")
            self.assertEqual(cfg.model, "deepseek-chat")
            self.assertEqual(cfg.api_key, "")
            # 同厂商再选一次：沿用现有 key（顶层字段/环境变量来的），不清空
            cfg.api_key = "sk-toplevel"
            cfg.select_provider("deepseek")
            self.assertEqual(cfg.api_key, "sk-toplevel")

    def test_select_provider_rejects_unknown_and_keyless_custom(self):
        cfg = Config(workspace=self.ws)
        with self.assertRaises(ValueError):
            cfg.select_provider("no-such-vendor")
        cfg.providers = {"custom-only": {}}
        with self.assertRaises(ValueError):
            cfg.select_provider("custom-only")  # 自定义厂商缺 base_url


class ProviderCLITests(unittest.TestCase):
    def test_openclaw_style_flags_parse(self):
        args = cli.build_parser().parse_args([
            "--custom-provider-id", "teleai",
            "--custom-base-url", "http://localhost:8000/v1",
            "--custom-model-id", "deepseek-coder-v2",
            "--custom-api-key", "your-api-key",
            "--custom-compatibility", "openai",
            "--list-models",
        ])
        self.assertEqual(args.provider, "teleai")
        self.assertEqual(args.base_url, "http://localhost:8000/v1")
        self.assertEqual(args.model, "deepseek-coder-v2")
        self.assertEqual(args.api_key, "your-api-key")
        self.assertEqual(args.compatibility, "openai")
        self.assertTrue(args.list_models)

    def test_compatibility_accepts_anthropic(self):
        args = cli.build_parser().parse_args(["--compatibility", "anthropic"])
        self.assertEqual(args.compatibility, "anthropic")

    def test_compatibility_rejects_unknown_protocol(self):
        with self.assertRaises(SystemExit):
            cli.build_parser().parse_args(["--compatibility", "grpc"])

    def test_print_models_lists_and_hints(self):
        cfg = Config(workspace=Path("."), base_url="https://api.example.com/v1", api_key="sk", model="m1")
        with tempfile.TemporaryDirectory() as tmp, \
             patch("miniagent.cli.fetch_models", return_value=["m1", "m2"]) as fake, \
             redirect_stdout(io.StringIO()) as out:
            code = cli._print_models(cfg, cache_path=Path(tmp) / "models-cache.json")
        fake.assert_called_once()
        self.assertEqual(code, 0)
        self.assertIn("m2", out.getvalue())
        self.assertIn("端点实时", out.getvalue())

    def test_transient_custom_provider_openclaw_style(self):
        """--custom-provider-id + --custom-base-url：未登记的 id 也能临时成厂（不落盘）。"""
        cfg = Config(workspace=Path("."))
        registered = cli._register_transient_provider(cfg, "my-local-model", "http://localhost:8000/v1", "deepseek-coder-v2", "your-api-key")
        self.assertTrue(registered)
        name = cfg.select_provider("my-local-model")
        self.assertEqual(name, "my-local-model")
        self.assertEqual(cfg.base_url, "http://localhost:8000/v1")
        self.assertEqual(cfg.model, "deepseek-coder-v2")
        self.assertEqual(cfg.api_key, "your-api-key")

    def test_transient_provider_requires_base_url(self):
        cfg = Config(workspace=Path("."))
        self.assertFalse(cli._register_transient_provider(cfg, "my-local", "", "m", "k"))
        self.assertFalse(cli._register_transient_provider(cfg, "teleai", "http://x/v1", "m", "k"))  # 预设 id 不覆盖
        self.assertNotIn("my-local", cfg.providers)

    def test_print_models_failure_returns_one(self):
        cfg = Config(workspace=Path("."), base_url="https://api.example.com/v1", api_key="", model="m1")
        with tempfile.TemporaryDirectory() as tmp, \
             patch("miniagent.cli.fetch_models", side_effect=ProviderError("连接失败：boom")), \
             redirect_stdout(io.StringIO()) as out:
            code = cli._print_models(cfg, cache_path=Path(tmp) / "models-cache.json")
        self.assertEqual(code, 1)
        self.assertIn("拉取失败", out.getvalue())

    def test_print_models_failure_falls_back_to_preset(self):
        """无缓存且网络失败：退回厂商预设建议，明确标注未经端点验证。"""
        cfg = Config(workspace=Path("."), base_url="https://api.deepseek.com/v1",
                     api_key="", model="deepseek-chat", provider="deepseek")
        with tempfile.TemporaryDirectory() as tmp, \
             patch("miniagent.cli.fetch_models", side_effect=ProviderError("连接失败：boom")), \
             redirect_stdout(io.StringIO()) as out:
            code = cli._print_models(cfg, cache_path=Path(tmp) / "models-cache.json")
        text = out.getvalue()
        self.assertEqual(code, 1)
        self.assertIn("deepseek-reasoner", text)
        self.assertIn("未经端点验证", text)

    def test_refresh_flag_parses(self):
        args = cli.build_parser().parse_args(["--list-models", "--refresh"])
        self.assertTrue(args.list_models)
        self.assertTrue(args.refresh)




class InitProviderTests(unittest.TestCase):
    """--init 厂商向导：选预设、保留其他厂商、Key 保留/清除。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name).resolve()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_init_teleai_by_menu_number(self):
        with patch("builtins.input", side_effect=["1", "", ""]), \
             patch("miniagent.cli._prompt_api_key", return_value="sk-teleai"), \
             patch("miniagent.cli.fetch_models", return_value=["Xing4.1-Preview", "tele-chat"]) as fake, \
             redirect_stdout(io.StringIO()):
            code = cli.init_config(home=self.home)
        self.assertEqual(code, 0)
        fake.assert_called_once()
        data = json.loads((self.home / ".mini-agent" / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(data["provider"], "teleai")
        entries = _entries(data)
        self.assertIsInstance(data["providers"], list)  # 落盘是数组
        self.assertEqual(entries["teleai"], {
            "id": "teleai",
            "base_url": "https://api-maas.teleai.com.cn/v1",
            "api_key": "sk-teleai",
            "model": "Xing4.1-Preview",
        })

    def test_init_update_preserves_other_providers(self):
        path = self.home / ".mini-agent" / "config.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({
            "provider": "deepseek",
            "providers": {
                "deepseek": {"base_url": "https://api.deepseek.com/v1", "api_key": "sk-d", "model": "deepseek-chat"},
                "zhipu": {"base_url": "https://open.bigmodel.cn/api/paas/v4"},
            },
        }), encoding="utf-8")
        with patch("builtins.input", side_effect=["", ""]), \
             patch("miniagent.cli._prompt_api_key", return_value="sk-new"), \
             patch("miniagent.cli.fetch_models", return_value=["Xing4.1-Preview"]), \
             redirect_stdout(io.StringIO()):
            code = cli.init_config(provider_hint="teleai", home=self.home)
        self.assertEqual(code, 0)
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["provider"], "teleai")
        entries = _entries(data)
        self.assertIn("deepseek", entries)  # 其他厂商保留（旧对象形式已迁移成数组）
        self.assertIn("zhipu", entries)
        self.assertEqual(entries["teleai"]["api_key"], "sk-new")
        self.assertIsInstance(data["providers"], list)  # 更新时自动迁移成数组

    def test_init_keeps_saved_key_on_enter(self):
        path = self.home / ".mini-agent" / "config.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({
            "provider": "deepseek",
            "providers": {"deepseek": {"base_url": "https://api.deepseek.com/v1", "api_key": "sk-old", "model": "deepseek-chat"}},
        }), encoding="utf-8")
        with patch("builtins.input", side_effect=["", ""]), \
             patch("miniagent.cli._prompt_api_key", return_value=""), \
             patch("miniagent.cli.fetch_models", return_value=["deepseek-chat", "deepseek-reasoner"]), \
             redirect_stdout(io.StringIO()):
            code = cli.init_config(provider_hint="deepseek", home=self.home)
        self.assertEqual(code, 0)
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(_entries(data)["deepseek"]["api_key"], "sk-old")  # 回车保留

    def test_init_dash_clears_saved_key(self):
        path = self.home / ".mini-agent" / "config.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({
            "provider": "deepseek",
            "providers": {"deepseek": {"base_url": "https://api.deepseek.com/v1", "api_key": "sk-old", "model": "deepseek-chat"}},
        }), encoding="utf-8")
        with patch("builtins.input", side_effect=["", ""]), \
             patch("miniagent.cli._prompt_api_key", return_value="-"), \
             patch("miniagent.cli.fetch_models", return_value=["deepseek-chat"]), \
             redirect_stdout(io.StringIO()):
            code = cli.init_config(provider_hint="deepseek", home=self.home)
        self.assertEqual(code, 0)
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertNotIn("api_key", _entries(data)["deepseek"])  # "-" 清除

    def test_init_dash_clears_key_and_verifies_with_env_var(self):
        """- 清除落盘 Key 后，验证一步必须真的用环境变量（2026-12-13 真机反馈：之前拿空 Key 连云端必 401）。"""
        path = self.home / ".mini-agent" / "config.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({
            "provider": "deepseek",
            "providers": {"deepseek": {"base_url": "https://api.deepseek.com/v1", "api_key": "sk-old", "model": "deepseek-chat"}},
        }), encoding="utf-8")
        with patch.dict("os.environ", {"DEEPSEEK_API_KEY": "sk-env"}, clear=False), \
             patch("builtins.input", side_effect=["", "-", ""]), \
             patch("miniagent.cli.fetch_models", return_value=["deepseek-chat"]) as fake, \
             redirect_stdout(io.StringIO()) as out:
            code = cli.init_config(provider_hint="deepseek", home=self.home)
        self.assertEqual(code, 0)
        self.assertEqual(fake.call_args.args[1], "sk-env")  # 验证用环境变量，不是落盘的 sk-old
        self.assertIn("用环境变量 DEEPSEEK_API_KEY 验证", out.getvalue())
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertNotIn("api_key", _entries(data)["deepseek"])  # 环境变量值不落盘（运行时解析）

    def test_init_blank_key_verifies_with_env_var(self):
        """留空 Key 同样兑底环境变量（提示承诺「留空则用环境变量」就要兑现）。"""
        with patch.dict("os.environ", {"DEEPSEEK_API_KEY": "sk-env"}, clear=False), \
             patch("builtins.input", side_effect=["", "", ""]), \
             patch("miniagent.cli.fetch_models", return_value=["deepseek-chat"]) as fake, \
             redirect_stdout(io.StringIO()):
            code = cli.init_config(provider_hint="deepseek", home=self.home)
        self.assertEqual(code, 0)
        self.assertEqual(fake.call_args.args[1], "sk-env")
        data = json.loads((self.home / ".mini-agent" / "config.json").read_text(encoding="utf-8"))
        self.assertNotIn("api_key", _entries(data)["deepseek"])

    def test_init_fetch_failure_falls_back_to_preset_models(self):
        with patch("builtins.input", side_effect=["2", "", ""]), \
             patch("miniagent.cli._prompt_api_key", return_value="sk-ds"), \
             patch("miniagent.cli.fetch_models", side_effect=ProviderError("连接失败：refused")), \
             redirect_stdout(io.StringIO()) as out:
            code = cli.init_config(home=self.home)  # 菜单选 2 = DeepSeek；拉取失败退回预设模型
        self.assertEqual(code, 0)
        self.assertIn("拉取失败", out.getvalue())
        data = json.loads((self.home / ".mini-agent" / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(data["provider"], "deepseek")
        self.assertEqual(_entries(data)["deepseek"]["model"], "deepseek-chat")


class ProviderSwitchInteractiveTests(unittest.TestCase):
    """/provider 无参：交互菜单切换（第七轮真机反馈：要能像 --init 一样选）。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name).resolve()
        self.ws = self.home / "ws"
        self.ws.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _cfg(self, providers: dict, provider: str = "") -> Config:
        cfg = Config(workspace=self.ws)
        cfg.providers = providers
        cfg.provider = provider
        return cfg

    def _read_user(self) -> dict:
        return json.loads((self.home / ".mini-agent" / "config.json").read_text(encoding="utf-8"))

    def test_switch_configured_selects_model_and_persists(self):
        """已配置厂商：拉清单验证旧 Key → 选默认模型（回车保留当前）→ 切换并落盘。"""
        cfg = self._cfg({"deepseek": {"base_url": "https://api.deepseek.com/v1", "api_key": "sk-old", "model": "deepseek-chat"}})
        with patch.dict("os.environ", CLEAN_ENV, clear=False), \
             patch("builtins.input", side_effect=["2", ""]), \
             patch("miniagent.cli.fetch_models", return_value=["deepseek-chat", "deepseek-reasoner"]), \
             redirect_stdout(io.StringIO()) as out:
            code = cli._provider_switch_interactive(cfg, home=self.home)
        self.assertEqual(code, 0)
        self.assertEqual(cfg.provider, "deepseek")
        self.assertEqual(cfg.model, "deepseek-chat")  # 光标停在已配置模型上，回车保留
        self.assertEqual(cfg.api_key, "sk-old")
        self.assertIn("已切换厂商", out.getvalue())
        entries = _entries(self._read_user())
        self.assertEqual(entries["deepseek"]["model"], "deepseek-chat")
        self.assertEqual(entries["deepseek"]["api_key"], "sk-old")  # 落盘保留原 Key

    def test_switch_unconfigured_configures_on_the_spot(self):
        """未配置厂商：现场走 --init 同套向导（端点/Key/模型），配置后本会话直接生效。"""
        cfg = self._cfg({})
        with patch.dict("os.environ", CLEAN_ENV, clear=False), \
             patch("builtins.input", side_effect=["1", "", ""]), \
             patch("miniagent.cli._prompt_api_key", return_value="sk-t"), \
             patch("miniagent.cli.fetch_models", return_value=["Xing4.1-Preview"]), \
             redirect_stdout(io.StringIO()) as out:
            code = cli._provider_switch_interactive(cfg, home=self.home)
        self.assertEqual(code, 0)
        self.assertEqual(cfg.provider, "teleai")
        self.assertEqual(cfg.api_key, "sk-t")
        self.assertEqual(cfg.model, "Xing4.1-Preview")
        self.assertIn("[provider] 验证通过", out.getvalue())  # 提示前缀不串台成 [init]
        entries = _entries(self._read_user())
        self.assertEqual(entries["teleai"]["api_key"], "sk-t")

    def test_switch_configured_bad_key_offers_reconfigure(self):
        """旧 Key 鉴权失败（如真机残留的 "123"）：给转现场重配出口；选 n 干净退出。"""
        cfg = self._cfg({"deepseek": {"base_url": "https://api.deepseek.com/v1", "api_key": "123", "model": "deepseek-chat"}}, provider="deepseek")
        with patch.dict("os.environ", CLEAN_ENV, clear=False), \
             patch("builtins.input", side_effect=["2", "n"]), \
             patch("miniagent.cli.fetch_models", side_effect=ProviderError("HTTP 401（鉴权失败）", code=401)), \
             redirect_stdout(io.StringIO()) as out:
            code = cli._provider_switch_interactive(cfg, home=self.home)
        self.assertEqual(code, 1)
        self.assertIn("旧配置鉴权失败", out.getvalue())
        self.assertIn("已取消，未改动", out.getvalue())  # 「转现场重新配置？」是 input 提示词，不进 stdout
        self.assertFalse((self.home / ".mini-agent" / "config.json").exists())  # 什么都没写

    def test_switch_configured_network_failure_keeps_model(self):
        """网络失败但有默认模型：不卡死，沿用已配置模型直接切换。"""
        cfg = self._cfg({"deepseek": {"base_url": "https://api.deepseek.com/v1", "api_key": "sk-old", "model": "deepseek-chat"}})
        with patch.dict("os.environ", CLEAN_ENV, clear=False), \
             patch("builtins.input", side_effect=["2"]), \
             patch("miniagent.cli.fetch_models", side_effect=ProviderError("连接失败：refused", code=None)), \
             redirect_stdout(io.StringIO()) as out:
            code = cli._provider_switch_interactive(cfg, home=self.home)
        self.assertEqual(code, 0)
        self.assertEqual(cfg.provider, "deepseek")
        self.assertEqual(cfg.model, "deepseek-chat")
        self.assertIn("沿用已配置的默认模型", out.getvalue())

    def test_switch_cancelled_at_menu_changes_nothing(self):
        """菜单取消（EOF/退路）：不改配置、不写文件。"""
        cfg = self._cfg({"deepseek": {"base_url": "https://api.deepseek.com/v1", "api_key": "sk-old", "model": "deepseek-chat"}}, provider="deepseek")
        with patch.dict("os.environ", CLEAN_ENV, clear=False), \
             patch("builtins.input", side_effect=[EOFError]), \
             redirect_stdout(io.StringIO()) as out:
            code = cli._provider_switch_interactive(cfg, home=self.home)
        self.assertEqual(code, 1)
        self.assertIn("已取消，未改动", out.getvalue())
        self.assertEqual(cfg.provider, "deepseek")
        self.assertFalse((self.home / ".mini-agent" / "config.json").exists())


class ConfigValidationTests(unittest.TestCase):
    """--config 显式指定：开对话前先验证配置有效性（第八轮真机反馈）。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name).resolve()
        self.ws = self.home / "ws"
        self.ws.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _cfg(self, **overrides) -> Config:
        cfg = Config(workspace=self.ws)
        cfg.provider = overrides.get("provider", "deepseek")
        cfg.base_url = overrides.get("base_url", "https://api.deepseek.com/v1")
        cfg.api_key = overrides.get("api_key", "sk-old")
        cfg.model = overrides.get("model", "deepseek-chat")
        return cfg

    def test_valid_config_passes_and_echoes_models(self):
        with patch("miniagent.cli.fetch_models", return_value=["deepseek-chat", "deepseek-reasoner"]), \
             redirect_stdout(io.StringIO()) as out:
            code = cli._validate_config(self._cfg())
        self.assertEqual(code, 0)
        self.assertIn("验证通过：2 个模型可用", out.getvalue())

    def test_missing_key_remote_refuses_without_network(self):
        with patch("miniagent.cli.fetch_models") as fake, \
             redirect_stdout(io.StringIO()) as out:
            code = cli._validate_config(self._cfg(api_key=""))
        self.assertEqual(code, 1)
        self.assertIn("没有 API Key", out.getvalue())
        self.assertIn("DEEPSEEK_API_KEY", out.getvalue())  # 修复指引给厂商专属变量名
        fake.assert_not_called()  # 缺 Key 不用发网络请求

    def test_auth_failure_refuses_startup(self):
        with patch("miniagent.cli.fetch_models", side_effect=ProviderError("HTTP 401（鉴权失败）", code=401)), \
             redirect_stdout(io.StringIO()) as out:
            code = cli._validate_config(self._cfg())
        self.assertEqual(code, 1)
        self.assertIn("拒绝以该配置启动", out.getvalue())
        self.assertIn("HTTP 401", out.getvalue())

    def test_network_failure_warns_but_allows(self):
        """网络类失败不阻塞启动（可能是有意离线/本地调试），警告后放行。"""
        with patch("miniagent.cli.fetch_models", side_effect=ProviderError("连接失败：refused", code=None)), \
             redirect_stdout(io.StringIO()) as out:
            code = cli._validate_config(self._cfg())
        self.assertEqual(code, 0)
        self.assertIn("不阻塞启动", out.getvalue())

    def test_local_endpoint_without_key_passes(self):
        """本地端点（Ollama）不要求 Key，直接拉清单验证。"""
        cfg = self._cfg(base_url="http://localhost:11434/v1", api_key="")
        with patch("miniagent.cli.fetch_models", return_value=["qwen3-coder"]), \
             redirect_stdout(io.StringIO()) as out:
            code = cli._validate_config(cfg)
        self.assertEqual(code, 0)
        self.assertIn("验证通过：1 个模型可用", out.getvalue())

    def test_model_not_in_list_gets_hint(self):
        with patch("miniagent.cli.fetch_models", return_value=["other-model"]), \
             redirect_stdout(io.StringIO()) as out:
            code = cli._validate_config(self._cfg())
        self.assertEqual(code, 0)
        self.assertIn("默认模型 deepseek-chat（不在端点清单里", out.getvalue())


class ModelsCacheTests(unittest.TestCase):
    """模型清单缓存（v0.6.13）：落盘复用、--refresh 强拉、过期/失败退回、坏文件免疫。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "models-cache.json"
        self.base = "https://api.example.com/v1"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_cache_roundtrip_avoids_second_request(self):
        calls: list[str] = []

        def fake(base, key="", timeout=0, **kwargs):
            calls.append(base)
            return ["b-model", "a-model"]

        first = fetch_models_cached(self.base + "/", "sk", cache_path=self.path, fetch=fake)
        self.assertEqual(first.source, "network")
        self.assertEqual(first.models, ["b-model", "a-model"])

        second = fetch_models_cached(self.base, "sk", cache_path=self.path, fetch=fake)
        self.assertEqual(second.source, "cache")
        self.assertEqual(second.models, ["b-model", "a-model"])
        self.assertEqual(len(calls), 1, "第二次应命中缓存，不再打端点")

    def test_refresh_forces_network(self):
        save_models_cache(self.path, self.base, ["old-model"])
        result = fetch_models_cached(self.base, "sk", cache_path=self.path, refresh=True,
                                     fetch=lambda *a, **k: ["new-model"])
        self.assertEqual(result.source, "network")
        self.assertEqual(result.models, ["new-model"])
        cached = cached_models(self.path, self.base)
        self.assertEqual(cached[0], ["new-model"], "强拉结果应覆盖缓存")

    def test_stale_cache_refetches(self):
        payload = {
            "version": 1,
            "entries": {self.base: {"fetched_at": time.time() - 90000, "models": ["old"]}},
        }
        self.path.write_text(json.dumps(payload), encoding="utf-8")
        result = fetch_models_cached(self.base, "sk", cache_path=self.path,
                                     fetch=lambda *a, **k: ["fresh"])
        self.assertEqual(result.source, "network")
        self.assertEqual(result.models, ["fresh"])

    def test_network_failure_returns_stale_cache(self):
        save_models_cache(self.path, self.base, ["cached"])

        def boom(*a, **k):
            raise ProviderError("连接失败：refused")

        result = fetch_models_cached(self.base, "sk", cache_path=self.path, ttl=0, fetch=boom)
        self.assertEqual(result.source, "cache-fallback")
        self.assertEqual(result.models, ["cached"])
        self.assertIn("refused", result.error)

    def test_network_failure_without_cache_raises(self):
        def boom(*a, **k):
            raise ProviderError("连接失败：refused")

        with self.assertRaises(ProviderError):
            fetch_models_cached(self.base, "sk", cache_path=self.path, fetch=boom)

    def test_bad_cache_file_is_ignored(self):
        self.path.write_text("{ not json", encoding="utf-8")
        self.assertEqual(load_models_cache(self.path)["entries"], {})
        self.assertIsNone(cached_models(self.path, self.base))

    def test_entry_cap_keeps_recent(self):
        for i in range(25):
            save_models_cache(self.path, f"https://host{i}.example.com/v1", [f"m{i}"])
        entries = load_models_cache(self.path)["entries"]
        self.assertEqual(len(entries), 20)
        self.assertIn("https://host24.example.com/v1", entries, "最新写入的端点应保留")
        self.assertNotIn("https://host0.example.com/v1", entries)

    def test_merge_model_choices_marks_preset_extras(self):
        merged, extras = merge_model_choices(["a", "b"], ("b", "c"))
        self.assertEqual(merged, ["a", "b", "c"])
        self.assertEqual(extras, {"c"})

    def test_merge_model_choices_dedupes_case_insensitively(self):
        """端点小写 id 与预设官方大小写是同一模型，不能当预设补充重复列出。"""
        merged, extras = merge_model_choices(["xing4.1-preview"], ("Xing4.1-Preview",))
        self.assertEqual(merged, ["xing4.1-preview"])
        self.assertEqual(extras, set())


class ModelCacheCLITests(unittest.TestCase):
    """--list-models 走缓存：第二次不再联网，--refresh 强制重拉。"""

    def _cfg(self) -> Config:
        return Config(workspace=Path("."), base_url="https://api.example.com/v1",
                      api_key="sk", model="m1", provider="")

    def test_second_print_models_uses_cache(self):
        cfg = self._cfg()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "models-cache.json"
            with patch("miniagent.cli.fetch_models", return_value=["m1", "m2"]), \
                 redirect_stdout(io.StringIO()) as first:
                cli._print_models(cfg, cache_path=path)
            self.assertIn("端点实时", first.getvalue())
            with patch("miniagent.cli.fetch_models", side_effect=AssertionError("不应联网")), \
                 redirect_stdout(io.StringIO()) as second:
                code = cli._print_models(cfg, cache_path=path)
        self.assertEqual(code, 0)
        self.assertIn("m2", second.getvalue())
        self.assertIn("本地缓存", second.getvalue())

    def test_refresh_reprints_from_network(self):
        cfg = self._cfg()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "models-cache.json"
            with patch("miniagent.cli.fetch_models", return_value=["old-model"]), \
                 redirect_stdout(io.StringIO()):
                cli._print_models(cfg, cache_path=path)
            with patch("miniagent.cli.fetch_models", return_value=["new-model"]) as fake, \
                 redirect_stdout(io.StringIO()) as out:
                cli._print_models(cfg, refresh=True, cache_path=path)
        fake.assert_called_once()
        self.assertIn("new-model", out.getvalue())


class ModelStatusTests(unittest.TestCase):
    """/model status：主备链路、分工模型、延迟、连通性与缓存状态一屏可见。"""

    def _cfg(self) -> Config:
        cfg = Config(
            workspace=Path("."),
            base_url="https://api.deepseek.com/v1",
            api_key="sk-primary",
            model="deepseek-chat",
            provider="deepseek",
        )
        cfg.fallbacks = ["deepseek-reasoner"]
        cfg.summary_model = "deepseek-chat"
        cfg.review_model = {"provider": "teleai", "model": "Xing4.1-Preview"}
        cfg.providers = {"teleai": {"base_url": "https://api-maas.teleai.com.cn/v1",
                                    "api_key": "sk-t", "model": "Xing4.1-Preview"}}
        return cfg

    def _llm(self, latency=321.0):
        return SimpleNamespace(
            last_latency_ms=latency,
            last_model="deepseek-chat @ api.deepseek.com",
            last_error="",
        )

    def test_status_shows_chain_and_connectivity(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict("os.environ", CLEAN_ENV, clear=False), \
             patch("miniagent.cli.fetch_models", return_value=["deepseek-chat", "deepseek-reasoner"]):
            lines = cli._model_status_lines(self._cfg(), self._llm(),
                                            cache_path=Path(tmp) / "models-cache.json")
        text = "\n".join(lines)
        self.assertIn("deepseek-chat", text)
        self.assertIn("deepseek-reasoner", text)
        self.assertIn("摘要模型", text)
        self.assertIn("Xing4.1-Preview", text)
        self.assertIn("321 ms", text)
        self.assertIn("2 个模型", text)
        self.assertIn("清单缓存", text)

    def test_status_offline_reports_failure_but_still_lists_config(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict("os.environ", CLEAN_ENV, clear=False), \
             patch("miniagent.cli.fetch_models", side_effect=ProviderError("连接失败：refused")):
            lines = cli._model_status_lines(self._cfg(), self._llm(latency=None),
                                            cache_path=Path(tmp) / "models-cache.json")
        text = "\n".join(lines)
        self.assertIn("主模型", text)
        self.assertIn("连接失败：refused", text)
        self.assertIn("本会话还没有调用", text)

    def test_key_note_uses_env_without_exposing_value(self):
        cfg = self._cfg()
        cfg.api_key = ""
        with patch.dict("os.environ", {**CLEAN_ENV, "DEEPSEEK_API_KEY": "sk-secret-value"}, clear=False):
            note = cli._key_status_note(cfg)
        self.assertIn("DEEPSEEK_API_KEY", note)
        self.assertNotIn("sk-secret-value", note)
