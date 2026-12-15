"""OpenAI 兼容的 Chat Completions 客户端（标准库实现，支持 SSE 流式与工具调用）。

之所以不引 openai-sdk：这是一个"从零实现"的教学/工程骨架，
把协议层摊开写清楚，换任何 OpenAI 兼容网关只改 base_url 即可。
主备模型 fallbacks（v0.6.8）：主模型重试耗尽仍失败（429/5xx/超额/网络不通），
自动按序切备用目标重试；备用由 config.fallbacks 声明，解析见 Config.resolved_fallbacks。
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


class LLMError(RuntimeError):
    pass


@dataclass
class FallbackTarget:
    """主备模型的一个目标：端点 + Key + 模型；label 用于切换通知与日志。"""

    base_url: str
    api_key: str
    model: str
    label: str = ""

    def __post_init__(self) -> None:
        if not self.label:
            host = urllib.parse.urlsplit(self.base_url).netloc or self.base_url
            self.label = f"{self.model} @ {host}"


class LLMHTTPError(LLMError):
    """带 HTTP 状态码的模型调用失败（fallback 触发判定用）。

    服务端 error.message 提取进首行——切换通知与最终报错都能直接看到原因。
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
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.temperature = temperature
        self.timeout = timeout
        self.max_retries = max_retries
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
        resp = self._post(messages, tools, stream=False)
        try:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        finally:
            resp.close()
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
        """流式：逐事件产出，事件类型见下。

        {"type": "text", "text": "..."}        正文增量
        {"type": "reasoning", "text": "..."}   推理增量（推理模型才有）
        {"type": "tool_call_delta", "index": 0} 工具参数增量（仅用于 UI 进度）
        {"type": "done", "response": LLMResponse}
        """
        resp = self._post(messages, tools, stream=True)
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

    # ---------- 传输层 ----------

    def _headers(self, api_key: str) -> dict:
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "Accept": "text/event-stream",
            "User-Agent": "miniagent/0.1",
        }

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

    def _post(self, messages: list[dict], tools: list[dict] | None, stream: bool):
        """主模型优先，失败且值得 fallback 时按序切备用（v0.6.8）。

        主目标先走完 max_retries 轮同端点重试，仍失败才降级；备用同样有
        独立的重试预算。鉴权失败（401/403）与参数错误（400）不降级——
        换模型救不了坏 Key/坏请求。
        """
        targets = [FallbackTarget(self.base_url, self.api_key, self.model)] + list(self.fallbacks)
        last_error: LLMError | None = None
        for idx, target in enumerate(targets):
            try:
                return self._post_target(messages, tools, stream, target)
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
        url = f"{target.base_url}/chat/completions"
        body = self._payload(messages, tools, stream, target.model)
        headers = self._headers(target.api_key)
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
