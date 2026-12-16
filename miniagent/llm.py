"""模型调用客户端：OpenAI Chat Completions 与 Anthropic Messages 双协议适配层。

之所以不引 openai-sdk / anthropic-sdk：这是一个"从零实现"的教学/工程骨架，
把协议层摊开写清楚——OpenAI 兼容网关只改 base_url，Anthropic 官方 API 用
compatibility="anthropic" 走 /v1/messages + x-api-key。
分层方式：请求构造（_payload / _anthropic_payload）、传输（_post_target 按
目标协议选 URL/头）、响应解析（chat 的两个分支）、SSE 归一（stream 的两个分支
产出同形事件，下游 loop/编辑器无感知）。

主备模型 fallbacks（v0.6.8）：主模型重试耗尽仍失败（429/5xx/超额/网络不通），
自动按序切备用目标重试；备用由 config.fallbacks 声明，解析见 Config.resolved_fallbacks。
备用目标可以跨协议（FallbackTarget.compatibility），主备各自按自己的协议发请求。
"""
from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Iterator, Callable

ANTHROPIC_VERSION = "2023-06-01"
# Anthropic Messages API 的 max_tokens 必填；官方窗口随模型不同（常见 64k/128k 输出上限），
# 这里取保守默认值，模型元数据落地后按元数据覆盖
ANTHROPIC_DEFAULT_MAX_TOKENS = 8192
COMPATIBILITIES = ("openai", "anthropic")

_ANTHROPIC_FINISH = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "tool_use": "tool_calls",
    "max_tokens": "length",
    "pause_turn": "stop",
    "refusal": "stop",
}


class LLMError(RuntimeError):
    pass


@dataclass
class FallbackTarget:
    """主备模型的一个目标：端点 + Key + 模型 + 协议；label 用于切换通知与日志。"""

    base_url: str
    api_key: str
    model: str
    label: str = ""
    compatibility: str = "openai"

    def __post_init__(self) -> None:
        if self.compatibility not in COMPATIBILITIES:
            self.compatibility = "openai"
        if not self.label:
            host = urllib.parse.urlsplit(self.base_url).netloc or self.base_url
            self.label = f"{self.model} @ {host}"


class LLMHTTPError(LLMError):
    """带 HTTP 状态码的模型调用失败（fallback 触发判定用）。

    服务端 error.message 提取进首行（OpenAI 与 Anthropic 的错误体都是
    {"error": {"message": ...}} 形状，同一提取逻辑通吃）——切换通知与最终报错
    都能直接看到原因。
    """

    def __init__(self, code: int, reason: str, detail: str = "") -> None:
        server_msg = ""
        if detail:
            try:
                server_msg = str((json.loads(detail).get("error") or {}).get("message") or "")[:200]
            except Exception:  # noqa: BLE001
                server_msg = ""
        first = f"HTTP {code} {reason}" + (f": {server_msg}" if server_msg else "")
        super().__init__(first + (f"\n{detail}" if detail else ""))
        self.code = code


class LLMNetworkError(LLMError):
    """网络类失败（连接拒绝/DNS/超时）——一律值得试备用。"""


@dataclass
class LLMResponse:
    content: str = ""
    reasoning: str = ""
    tool_calls: list[dict] = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    finish_reason: str = ""


# ---------- Anthropic Messages 适配（模块级纯函数，便于单测） ----------


def anthropic_system(messages: list[dict]) -> str:
    """OpenAI 风格 system 消息 → Anthropic 顶层 system 参数（多条以空行连接）。"""
    parts = [
        str(m.get("content") or "")
        for m in messages
        if m.get("role") == "system" and str(m.get("content") or "").strip()
    ]
    return "\n\n".join(parts)


def _append_message(out: list[dict], role: str, blocks: list[dict]) -> None:
    """连续同角色消息合并（Anthropic 要求 user/assistant 交替，注入通知等场景
    会出现连续 user，合并成一条多块消息最稳）。"""
    if out and out[-1]["role"] == role:
        out[-1]["content"].extend(blocks)
    else:
        out.append({"role": role, "content": blocks})


def to_anthropic_messages(messages: list[dict]) -> list[dict]:
    """OpenAI 内部消息格式 → Anthropic content blocks。

    - user/assistant 文本 → {"type": "text"} 块（空文本跳过，Anthropic 拒收空块）；
    - assistant.tool_calls → {"type": "tool_use", id, name, input}（arguments 由
      JSON 字符串还原成对象）；
    - role="tool"（OpenAI 工具结果）→ 下一条 user 消息里的 {"type": "tool_result"}
      块，tool_use_id 对齐；content 以 [error] 开头标 is_error（与工具层约定一致）。
    """
    out: list[dict] = []
    for msg in messages:
        role = msg.get("role")
        if role == "system":
            continue  # system 走顶层参数
        if role == "tool":
            content = str(msg.get("content") or "")
            block: dict = {
                "type": "tool_result",
                "tool_use_id": str(msg.get("tool_call_id") or ""),
                "content": content,
            }
            if content.startswith("[error]"):
                block["is_error"] = True
            _append_message(out, "user", [block])
            continue
        if role == "assistant":
            blocks: list[dict] = []
            text = msg.get("content") or ""
            if text:
                blocks.append({"type": "text", "text": text})
            for i, tc in enumerate(msg.get("tool_calls") or []):
                fn = tc.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}
                if not isinstance(args, dict):
                    args = {}
                blocks.append({
                    "type": "tool_use",
                    "id": str(tc.get("id") or f"call_{i}"),
                    "name": str(fn.get("name") or ""),
                    "input": args,
                })
            if blocks:
                _append_message(out, "assistant", blocks)
            continue
        # user（含注入的系统通知）：纯文本块
        text = str(msg.get("content") or "")
        if text:
            _append_message(out, "user", [{"type": "text", "text": text}])
    return out


def to_anthropic_tools(tools: list[dict] | None) -> list[dict]:
    """OpenAI 工具 schema（function.parameters）→ Anthropic input_schema。"""
    out: list[dict] = []
    for tool in tools or []:
        fn = (tool or {}).get("function") or {}
        if not fn.get("name"):
            continue
        out.append({
            "name": str(fn["name"]),
            "description": str(fn.get("description") or ""),
            "input_schema": fn.get("parameters") or {"type": "object", "properties": {}},
        })
    return out


def llm_response_from_anthropic(data: dict) -> LLMResponse:
    """Anthropic 非流式响应 → LLMResponse（tool_calls 还原成 OpenAI 内部形状）。"""
    text_parts: list[str] = []
    calls: list[dict] = []
    for block in data.get("content") or []:
        btype = block.get("type")
        if btype == "text":
            text_parts.append(str(block.get("text") or ""))
        elif btype == "tool_use":
            calls.append({
                "id": str(block.get("id") or ""),
                "type": "function",
                "function": {
                    "name": str(block.get("name") or ""),
                    "arguments": json.dumps(block.get("input") or {}, ensure_ascii=False),
                },
            })
    raw = data.get("usage") or {}
    prompt_tokens = int(raw.get("input_tokens") or 0)
    completion_tokens = int(raw.get("output_tokens") or 0)
    usage = {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
    }
    if raw.get("cache_read_input_tokens"):
        usage["cache_read_input_tokens"] = int(raw["cache_read_input_tokens"])
    return LLMResponse(
        content="".join(text_parts),
        tool_calls=calls,
        usage=usage,
        finish_reason=_ANTHROPIC_FINISH.get(data.get("stop_reason") or "", ""),
    )


class LLMClient:
    # 这些失败值得试备用：限流/服务端故障/超额（402）/端点或模型不存在（404）/超时
    FALLBACK_CODES = {402, 404, 408, 429, 500, 502, 503, 504, 529}

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        temperature: float = 0.1,
        timeout: int = 120,
        max_retries: int = 2,
        fallbacks: list["FallbackTarget"] | None = None,
        on_fallback: Callable[[str, str, str], None] | None = None,
        compatibility: str = "openai",
        max_tokens: int = ANTHROPIC_DEFAULT_MAX_TOKENS,
    ) -> None:
        if compatibility not in COMPATIBILITIES:
            raise ValueError(f"不支持的端点协议 compatibility: {compatibility!r}（可选 {', '.join(COMPATIBILITIES)}）")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.temperature = temperature
        self.timeout = timeout
        self.max_retries = max_retries
        self.compatibility = compatibility
        self.max_tokens = max_tokens
        # 主备模型：每个请求都从主模型起试，失败才按序降级（请求级 fallback，非粘性切换）
        self.fallbacks: list[FallbackTarget] = list(fallbacks or [])
        # 切换通知（UI 可视化）：fn(from_label, to_label, reason)
        self.on_fallback = on_fallback
        # 最近一次成功调用的观测值（/model status 展示）：首包延迟与命中的目标
        self.last_latency_ms: float | None = None
        self.last_model: str = ""
        self.last_error: str = ""

    # ---------- 对外接口 ----------

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> LLMResponse:
        """非流式：一次性拿到完整结果。"""
        resp, compat = self._post(messages, tools, stream=False)
        try:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        finally:
            resp.close()
        if compat == "anthropic":
            return llm_response_from_anthropic(data)
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        return LLMResponse(
            content=msg.get("content") or "",
            reasoning=msg.get("reasoning_content") or "",
            tool_calls=msg.get("tool_calls") or [],
            usage=data.get("usage") or {},
            finish_reason=choice.get("finish_reason") or "",
        )

    def stream(self, messages: list[dict], tools: list[dict] | None = None) -> Iterator[dict]:
        """流式：逐事件产出，事件类型见下（两种协议归一成同形事件）。

        {"type": "text", "text": "..."}        正文增量
        {"type": "reasoning", "text": "..."}   推理增量（推理模型才有）
        {"type": "tool_call_delta", "index": 0} 工具参数增量（仅用于 UI 进度）
        {"type": "done", "response": LLMResponse}
        """
        resp, compat = self._post(messages, tools, stream=True)
        if compat == "anthropic":
            yield from self._stream_anthropic(resp)
            return

        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        calls: dict[int, dict] = {}
        usage: dict = {}
        finish_reason = ""

        for raw in self._iter_sse(resp):
            if raw == "[DONE]":
                break
            try:
                chunk = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if chunk.get("usage"):
                usage = chunk["usage"]
            choices = chunk.get("choices") or []
            if not choices:
                continue
            choice = choices[0]
            finish_reason = choice.get("finish_reason") or finish_reason
            delta = choice.get("delta") or {}

            reason = delta.get("reasoning_content") or delta.get("reasoning")
            if reason:
                reasoning_parts.append(reason)
                yield {"type": "reasoning", "text": reason}

            text = delta.get("content")
            if text:
                content_parts.append(text)
                yield {"type": "text", "text": text}

            for pos, tc in enumerate(delta.get("tool_calls") or []):
                index = tc.get("index", pos)
                slot = calls.setdefault(
                    index,
                    {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                )
                if tc.get("id"):
                    slot["id"] = tc["id"]
                fn = tc.get("function") or {}
                if fn.get("name"):
                    slot["function"]["name"] += fn["name"]
                if fn.get("arguments"):
                    slot["function"]["arguments"] += fn["arguments"]
                yield {"type": "tool_call_delta", "index": index}

        response = LLMResponse(
            content="".join(content_parts),
            reasoning="".join(reasoning_parts),
            tool_calls=[calls[i] for i in sorted(calls)],
            usage=usage,
            finish_reason=finish_reason,
        )
        yield {"type": "done", "response": response}

    def _stream_anthropic(self, resp) -> Iterator[dict]:
        """Anthropic SSE → 归一事件流。

        事件靠 data 行的 JSON type 区分（event: 行只是标注，不参与解析）：
        message_start 带输入用量；content_block_start 开工具块（tool_use）；
        content_block_delta 的 text_delta/thinking_delta/input_json_delta 分别是
        正文/思考/工具参数增量；message_delta 带停止原因与输出用量。
        """
        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        calls: dict[int, dict] = {}
        prompt_tokens = completion_tokens = cache_read = 0
        finish_reason = ""

        for raw in self._iter_sse(resp):
            try:
                event = json.loads(raw)
            except json.JSONDecodeError:
                continue
            etype = event.get("type")
            if etype == "message_start":
                usage = (event.get("message") or {}).get("usage") or {}
                prompt_tokens = int(usage.get("input_tokens") or 0)
                cache_read = int(usage.get("cache_read_input_tokens") or 0)
            elif etype == "content_block_start":
                block = event.get("content_block") or {}
                if block.get("type") == "tool_use":
                    index = int(event.get("index") or 0)
                    calls[index] = {
                        "id": str(block.get("id") or ""),
                        "type": "function",
                        "function": {"name": str(block.get("name") or ""), "arguments": ""},
                    }
                    yield {"type": "tool_call_delta", "index": index}
            elif etype == "content_block_delta":
                delta = event.get("delta") or {}
                dtype = delta.get("type")
                if dtype == "text_delta":
                    text = delta.get("text") or ""
                    if text:
                        content_parts.append(text)
                        yield {"type": "text", "text": text}
                elif dtype == "thinking_delta":
                    text = delta.get("thinking") or ""
                    if text:
                        reasoning_parts.append(text)
                        yield {"type": "reasoning", "text": text}
                elif dtype == "input_json_delta":
                    index = int(event.get("index") or 0)
                    slot = calls.setdefault(
                        index,
                        {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                    )
                    slot["function"]["arguments"] += delta.get("partial_json") or ""
                    yield {"type": "tool_call_delta", "index": index}
            elif etype == "message_delta":
                delta = event.get("delta") or {}
                finish_reason = _ANTHROPIC_FINISH.get(delta.get("stop_reason") or "", finish_reason)
                usage = event.get("usage") or {}
                if usage.get("output_tokens"):
                    completion_tokens = int(usage["output_tokens"])
            elif etype == "error":
                err = event.get("error") or {}
                raise LLMError(
                    f"anthropic 流式错误：{err.get('type') or 'unknown'} {err.get('message') or ''}".strip()
                )
            elif etype == "message_stop":
                break

        usage: dict = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        }
        if cache_read:
            usage["cache_read_input_tokens"] = cache_read
        yield {
            "type": "done",
            "response": LLMResponse(
                content="".join(content_parts),
                reasoning="".join(reasoning_parts),
                tool_calls=[calls[i] for i in sorted(calls)],
                usage=usage,
                finish_reason=finish_reason,
            ),
        }

    # ---------- 传输层 ----------

    def _headers(self, api_key: str, compatibility: str = "openai") -> dict:
        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "User-Agent": "miniagent/0.1",
        }
        if compatibility == "anthropic":
            headers["x-api-key"] = api_key
            headers["anthropic-version"] = ANTHROPIC_VERSION
        else:
            headers["Authorization"] = f"Bearer {api_key}"
        return headers

    def _payload(self, messages: list[dict], tools: list[dict] | None, stream: bool, model: str) -> bytes:
        payload: dict = {
            "model": model,
            "messages": messages,
            "temperature": self.temperature,
            "stream": stream,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if stream:
            payload["stream_options"] = {"include_usage": True}
        return json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def _anthropic_payload(self, messages: list[dict], tools: list[dict] | None, stream: bool, model: str) -> bytes:
        payload: dict = {
            "model": model,
            "messages": to_anthropic_messages(messages),
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "stream": stream,
        }
        system = anthropic_system(messages)
        if system:
            payload["system"] = system
        converted = to_anthropic_tools(tools)
        if converted:
            payload["tools"] = converted
        return json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def _post(self, messages: list[dict], tools: list[dict] | None, stream: bool):
        """主模型优先，失败且值得 fallback 时按序切备用（v0.6.8）。

        主目标先走完 max_retries 轮同端点重试，仍失败才降级；备用同样有
        独立的重试预算。鉴权失败（401/403）与参数错误（400）不降级——
        换模型救不了坏 Key/坏请求。返回 (resp, 该目标用的协议)。
        """
        targets = [
            FallbackTarget(self.base_url, self.api_key, self.model, compatibility=self.compatibility)
        ] + list(self.fallbacks)
        last_error: LLMError | None = None
        for idx, target in enumerate(targets):
            try:
                resp = self._post_target(messages, tools, stream, target)
                return resp, target.compatibility
            except LLMError as exc:
                last_error = exc
                if idx >= len(targets) - 1 or not self._fallback_worthy(exc):
                    raise
                if self.on_fallback:
                    self.on_fallback(targets[idx].label, targets[idx + 1].label, str(exc).splitlines()[0])
        raise last_error or LLMError("未知错误")

    @staticmethod
    def _fallback_worthy(exc: LLMError) -> bool:
        if isinstance(exc, LLMNetworkError):
            return True
        code = getattr(exc, "code", None)
        return isinstance(code, int) and code in LLMClient.FALLBACK_CODES

    def _post_target(self, messages: list[dict], tools: list[dict] | None, stream: bool, target: "FallbackTarget"):
        anthropic = target.compatibility == "anthropic"
        suffix = "/messages" if anthropic else "/chat/completions"
        url = f"{target.base_url}{suffix}"
        body = (
            self._anthropic_payload(messages, tools, stream, target.model)
            if anthropic
            else self._payload(messages, tools, stream, target.model)
        )
        headers = self._headers(target.api_key, target.compatibility)
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(url, data=body, headers=headers, method="POST")
            started = time.perf_counter()
            try:
                resp = urllib.request.urlopen(req, timeout=self.timeout)
                # 首包延迟（到响应头为止；流式正文按需继续读）
                self.last_latency_ms = (time.perf_counter() - started) * 1000.0
                self.last_model = target.label
                self.last_error = ""
                return resp
            except urllib.error.HTTPError as exc:
                detail = ""
                try:
                    detail = exc.read().decode("utf-8", "replace")[:1200]
                except Exception:  # noqa: BLE001
                    pass
                last_error = LLMHTTPError(exc.code, str(exc.reason), detail)
                self.last_error = str(last_error).splitlines()[0]
                if exc.code in (408, 429, 500, 502, 503, 504) and attempt < self.max_retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise last_error from exc
            except (urllib.error.URLError, socket.timeout) as exc:
                last_error = LLMNetworkError(f"网络错误: {exc}")
                self.last_error = str(last_error)
                if attempt < self.max_retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise last_error from exc
        raise last_error or LLMError("未知错误")

    @staticmethod
    def _iter_sse(resp) -> Iterator[str]:
        for raw_line in resp:
            line = raw_line.decode("utf-8", "replace").strip()
            if not line or line.startswith(":"):
                continue
            if line.startswith("data:"):
                yield line[5:].strip()
