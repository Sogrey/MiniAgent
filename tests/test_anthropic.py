"""anthropic-messages 协议适配层（v0.6.14）：消息/工具转换、响应解析、SSE 归一、配置链。

离线策略：协议细节全部用本地假 HTTP 服务器覆盖（POST /v1/messages，
非流式 JSON 与 SSE 事件流两种），不依赖真 key；真机冒烟有 ANTHROPIC_API_KEY
时另行补一轮（见 DEV-STATUS）。
"""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from miniagent.config import Config
from miniagent.llm import (
    ANTHROPIC_DEFAULT_MAX_TOKENS,
    ANTHROPIC_VERSION,
    FallbackTarget,
    LLMClient,
    anthropic_system,
    llm_response_from_anthropic,
    to_anthropic_messages,
    to_anthropic_tools,
)
from miniagent.providers import fetch_models

OPENAI_SCHEMA = {
    "type": "function",
    "function": {
        "name": "read_file",
        "description": "读文件",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
    },
}

# 一段完整的 Anthropic SSE：文本增量 + 工具块（参数分两个 delta 到齐）+ 用量/停止原因
SSE_EVENTS = [
    {"type": "message_start", "message": {"usage": {"input_tokens": 12, "cache_read_input_tokens": 4}}},
    {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "你好"}},
    {"type": "content_block_start", "index": 1, "content_block": {"type": "tool_use", "id": "toolu_1", "name": "read_file"}},
    {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": '{"path":'}},
    {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": '"a.py"}'}},
    {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 7}},
    {"type": "message_stop"},
]

MESSAGE_JSON = {
    "id": "msg_1",
    "type": "message",
    "role": "assistant",
    "content": [
        {"type": "text", "text": "我来读一下这个文件。"},
        {"type": "tool_use", "id": "toolu_9", "name": "read_file", "input": {"path": "svc.py"}},
    ],
    "stop_reason": "tool_use",
    "usage": {"input_tokens": 20, "output_tokens": 9, "cache_read_input_tokens": 5},
}


def _sse_body(events) -> bytes:
    lines = []
    for event in events:
        lines.append(f"event: {event['type']}")
        lines.append(f"data: {json.dumps(event, ensure_ascii=False)}")
        lines.append("")
    return ("\n".join(lines) + "\n").encode("utf-8")


class _LocalAnthropic:
    """本地假 Anthropic 端点：记录请求头/体，按 responder 回包（非流式 JSON 或 SSE）。"""

    def __init__(self, responder) -> None:
        captured: dict = {}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # noqa: N802
                pass

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length)
                captured["path"] = self.path
                captured["headers"] = {k.lower(): v for k, v in self.headers.items()}
                captured["body"] = json.loads(raw.decode("utf-8")) if raw else {}
                status, ctype, payload = responder()
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        self.captured = captured

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class ConversionTests(unittest.TestCase):
    """OpenAI 内部消息/工具 → Anthropic content blocks 的双向转换。"""

    def test_system_extracted_and_users_text(self):
        messages = [
            {"role": "system", "content": "规则一"},
            {"role": "system", "content": "规则二"},
            {"role": "user", "content": "帮我看看"},
        ]
        self.assertEqual(anthropic_system(messages), "规则一\n\n规则二")
        out = to_anthropic_messages(messages)
        self.assertEqual(out, [{"role": "user", "content": [{"type": "text", "text": "帮我看看"}]}])

    def test_tool_calls_and_tool_results_roundtrip(self):
        messages = [
            {"role": "user", "content": "读 svc.py"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "call_1", "type": "function",
                                "function": {"name": "read_file", "arguments": '{"path": "svc.py"}'}}],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": "[error] 文件不存在"},
            {"role": "user", "content": "换个思路"},
        ]
        out = to_anthropic_messages(messages)
        self.assertEqual(out[0]["role"], "user")
        self.assertEqual(out[1]["role"], "assistant")
        self.assertEqual(out[1]["content"], [
            {"type": "tool_use", "id": "call_1", "name": "read_file", "input": {"path": "svc.py"}},
        ])
        # 工具结果与紧随的用户文本合并进同一条 user 消息（Anthropic 交替要求）
        self.assertEqual(out[2]["role"], "user")
        self.assertEqual(out[2]["content"][0], {
            "type": "tool_result", "tool_use_id": "call_1", "content": "[error] 文件不存在", "is_error": True,
        })
        self.assertEqual(out[2]["content"][1], {"type": "text", "text": "换个思路"})

    def test_empty_text_blocks_skipped(self):
        out = to_anthropic_messages([{"role": "assistant", "content": ""}])
        self.assertEqual(out, [])

    def test_tools_schema_conversion(self):
        converted = to_anthropic_tools([OPENAI_SCHEMA, {"type": "function", "function": {"name": ""}}])
        self.assertEqual(len(converted), 1)
        self.assertEqual(converted[0]["name"], "read_file")
        self.assertEqual(converted[0]["input_schema"]["required"], ["path"])

    def test_response_parse_usage_and_finish(self):
        resp = llm_response_from_anthropic(MESSAGE_JSON)
        self.assertEqual(resp.content, "我来读一下这个文件。")
        self.assertEqual(resp.finish_reason, "tool_calls")
        self.assertEqual(resp.tool_calls[0]["function"]["name"], "read_file")
        self.assertEqual(json.loads(resp.tool_calls[0]["function"]["arguments"]), {"path": "svc.py"})
        self.assertEqual(resp.usage, {
            "prompt_tokens": 20, "completion_tokens": 9, "total_tokens": 29, "cache_read_input_tokens": 5,
        })

    def test_payload_shape(self):
        client = LLMClient("https://api.anthropic.com/v1", "sk", "claude-sonnet-4-5", compatibility="anthropic")
        body = json.loads(client._anthropic_payload(
            [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
            [OPENAI_SCHEMA], stream=True, model="claude-sonnet-4-5",
        ))
        self.assertEqual(body["system"], "sys")
        self.assertEqual(body["max_tokens"], ANTHROPIC_DEFAULT_MAX_TOKENS)
        self.assertTrue(body["stream"])
        self.assertEqual(body["tools"][0]["input_schema"]["required"], ["path"])
        self.assertNotIn("tool_choice", body)  # anthropic 默认 auto，无需下发

    def test_headers_use_x_api_key(self):
        headers = LLMClient("https://api.anthropic.com/v1", "sk-x", "m", compatibility="anthropic")._headers("sk-x", "anthropic")
        self.assertEqual(headers["x-api-key"], "sk-x")
        self.assertEqual(headers["anthropic-version"], ANTHROPIC_VERSION)
        self.assertNotIn("Authorization", headers)

    def test_invalid_compatibility_rejected(self):
        with self.assertRaises(ValueError):
            LLMClient("https://x/v1", "k", "m", compatibility="badproto")

    def test_fallback_target_bad_compat_defaults_openai(self):
        self.assertEqual(FallbackTarget("https://x/v1", "k", "m", compatibility="grpc").compatibility, "openai")


class EndToEndTests(unittest.TestCase):
    """本地假 /v1/messages：非流式与 SSE 两种路径走真客户端。"""

    def setUp(self) -> None:
        self._servers = []

    def tearDown(self) -> None:
        for server in self._servers:
            server.close()

    def _start(self, responder) -> _LocalAnthropic:
        server = _LocalAnthropic(responder)
        self._servers.append(server)
        return server

    def test_chat_non_stream(self):
        server = self._start(lambda: (200, "application/json", json.dumps(MESSAGE_JSON, ensure_ascii=False).encode("utf-8")))
        client = LLMClient(server.base_url, "sk-test", "claude-sonnet-4-5", compatibility="anthropic")
        resp = client.chat(
            [{"role": "system", "content": "sys"}, {"role": "user", "content": "读 svc.py"}],
            tools=[OPENAI_SCHEMA],
        )
        self.assertEqual(resp.content, "我来读一下这个文件。")
        self.assertEqual(resp.finish_reason, "tool_calls")
        self.assertEqual(server.captured["path"], "/v1/messages")
        self.assertEqual(server.captured["headers"].get("x-api-key"), "sk-test")
        self.assertEqual(server.captured["headers"].get("anthropic-version"), ANTHROPIC_VERSION)
        self.assertNotIn("authorization", server.captured["headers"])
        self.assertEqual(server.captured["body"]["system"], "sys")
        self.assertEqual(server.captured["body"]["messages"][0]["content"][0]["text"], "读 svc.py")

    def test_stream_events_normalize(self):
        server = self._start(lambda: (200, "text/event-stream", _sse_body(SSE_EVENTS)))
        client = LLMClient(server.base_url, "sk-test", "claude-sonnet-4-5", compatibility="anthropic")
        events = list(client.stream([{"role": "user", "content": "hi"}]))
        kinds = [e["type"] for e in events]
        self.assertIn("text", kinds)
        self.assertIn("tool_call_delta", kinds)
        done = events[-1]
        self.assertEqual(done["type"], "done")
        response = done["response"]
        self.assertEqual(response.content, "你好")
        self.assertEqual(response.finish_reason, "tool_calls")
        self.assertEqual(response.tool_calls[0]["function"]["name"], "read_file")
        self.assertEqual(json.loads(response.tool_calls[0]["function"]["arguments"]), {"path": "a.py"})
        self.assertEqual(response.usage["prompt_tokens"], 12)
        self.assertEqual(response.usage["completion_tokens"], 7)
        self.assertEqual(response.usage["total_tokens"], 19)
        self.assertEqual(response.usage["cache_read_input_tokens"], 4)
        self.assertEqual(server.captured["body"]["stream"], True)

    def test_sse_error_event_raises(self):
        events = [{"type": "error", "error": {"type": "overloaded_error", "message": "overloaded"}}]
        server = self._start(lambda: (200, "text/event-stream", _sse_body(events)))
        client = LLMClient(server.base_url, "sk-test", "m", compatibility="anthropic")
        with self.assertRaises(Exception):
            list(client.stream([{"role": "user", "content": "hi"}]))


class ConfigChainTests(unittest.TestCase):
    """compatibility 配置链：预设声明 / 顶层显式 / /provider 切换 / fallbacks 解析。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name) / "ws"
        self.ws.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_anthropic_preset_declares_protocol(self):
        cfg = Config.load(self.ws, config_path=None, user_home=Path(self.tmp.name))
        cfg.select_provider("anthropic")
        self.assertEqual(cfg.compatibility, "anthropic")
        self.assertEqual(cfg.base_url, "https://api.anthropic.com/v1")
        self.assertEqual(cfg.model, "claude-sonnet-4-5")
        # 切回 OpenAI 兼容厂商：协议跟着换回去
        cfg.select_provider("teleai")
        self.assertEqual(cfg.compatibility, "openai")

    def test_config_file_provider_anthropic(self):
        cfg_file = Path(self.tmp.name) / "config.json"
        cfg_file.write_text(json.dumps({"provider": "anthropic"}), encoding="utf-8")
        cfg = Config.load(self.ws, config_path=cfg_file)
        self.assertEqual(cfg.compatibility, "anthropic")

    def test_toplevel_explicit_compatibility_wins(self):
        cfg_file = Path(self.tmp.name) / "config.json"
        cfg_file.write_text(json.dumps({"provider": "anthropic", "compatibility": "openai"}), encoding="utf-8")
        cfg = Config.load(self.ws, config_path=cfg_file)
        self.assertEqual(cfg.compatibility, "openai")

    def test_invalid_compatibility_rejected(self):
        cfg_file = Path(self.tmp.name) / "config.json"
        cfg_file.write_text(json.dumps({"compatibility": "grpc"}), encoding="utf-8")
        with self.assertRaises(SystemExit):
            Config.load(self.ws, config_path=cfg_file)

    def test_fallback_entry_inherits_protocol(self):
        cfg_file = Path(self.tmp.name) / "config.json"
        cfg_file.write_text(json.dumps({
            "provider": "anthropic",
            "fallbacks": ["claude-haiku-4-5"],
        }), encoding="utf-8")
        cfg = Config.load(self.ws, config_path=cfg_file)
        targets = cfg.resolved_fallbacks()
        self.assertEqual(targets[0]["model"], "claude-haiku-4-5")
        self.assertEqual(targets[0]["compatibility"], "anthropic")

    def test_fallback_cross_provider_uses_preset_protocol(self):
        cfg = Config(workspace=self.ws, base_url="https://api.anthropic.com/v1",
                     api_key="sk", model="claude-sonnet-4-5", provider="anthropic")
        cfg.fallbacks = [{"provider": "deepseek", "model": "deepseek-chat"}]
        targets = cfg.resolved_fallbacks()
        self.assertEqual(targets[0]["compatibility"], "openai")

    def test_parser_accepts_anthropic(self):
        from miniagent import cli

        args = cli.build_parser().parse_args(["--compatibility", "anthropic"])
        self.assertEqual(args.compatibility, "anthropic")

    def test_fetch_models_anthropic_headers(self):
        captured = {}

        class _FakeResp:
            def __init__(self, payload: bytes) -> None:
                self._payload = payload

            def read(self) -> bytes:
                return self._payload

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        payload = json.dumps({"data": [{"id": "claude-sonnet-4-5"}]}).encode("utf-8")

        def fake_urlopen(req, timeout=None):
            captured["headers"] = dict(req.header_items())
            return _FakeResp(payload)

        with patch("miniagent.providers.urllib.request.urlopen", side_effect=fake_urlopen):
            models = fetch_models("https://api.anthropic.com/v1", "sk-a", compatibility="anthropic")
        self.assertEqual(models, ["claude-sonnet-4-5"])
        headers = {k.lower(): v for k, v in captured["headers"].items()}
        self.assertEqual(headers.get("x-api-key"), "sk-a")
        self.assertIn("anthropic-version", headers)
        self.assertNotIn("Authorization", headers)


if __name__ == "__main__":
    unittest.main()
