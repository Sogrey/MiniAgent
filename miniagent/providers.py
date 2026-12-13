"""模型厂商预设与模型列表拉取（v0.6.6 打包 A 阶段）。

解决「base_url / key / 模型名全写死」的问题：
- 常用厂商做成预设（id / 名称 / OpenAI 兼容根地址 / 常见模型 / 专属环境变量）；
- 配置文件里可预留多个厂商块 `providers`，用 `provider` 选当前生效的一个；
- `--init` 交互选择厂商、填 key、从端点 `/models` 拉取真实模型清单再选；
- 启动时可临时覆盖（--provider / --custom-base-url / --custom-model-id 等），
  不落盘，适合 CI 与多端点切换。

只支持 OpenAI 兼容协议（/chat/completions + Bearer）。Anthropic 等协议
在路线图里预留，不在本模块范围。零第三方依赖，只用标准库 urllib。
"""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass


class ProviderError(RuntimeError):
    """端点请求失败（网络/鉴权/响应格式），消息可直接展示给用户。

    code 携带 HTTP 状态码（鉴权 401/403 时 CLI 据此要求重新输入 Key）；
    非网络错误为 None。
    """

    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    base_url: str = ""
    models: tuple[str, ...] = ()
    env_key: str = ""
    note: str = ""


PROVIDERS: list[Provider] = [
    Provider(
        "teleai",
        "天翼AI（星辰 MaaS，推荐）",
        "https://api-maas.teleai.com.cn/v1",
        ("Xing4.1-Preview",),
        "TELEAI_API_KEY",
        "中国电信星辰 MaaS；OpenAI 兼容，控制台创建 API Key",
    ),
    Provider(
        "deepseek",
        "DeepSeek",
        "https://api.deepseek.com/v1",
        ("deepseek-chat", "deepseek-reasoner"),
        "DEEPSEEK_API_KEY",
        "深度求索官方 OpenAI 兼容接口",
    ),
    Provider(
        "dashscope",
        "阿里云百炼（Qwen）",
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
        ("qwen-plus", "qwen-max", "qwen3-coder-plus"),
        "DASHSCOPE_API_KEY",
        "百炼兼容模式，模型名以 /models 拉取为准",
    ),
    Provider(
        "zhipu",
        "智谱 GLM",
        "https://open.bigmodel.cn/api/paas/v4",
        ("glm-4.6", "glm-4-plus"),
        "ZHIPUAI_API_KEY",
        "智谱开放平台 OpenAI 兼容接口",
    ),
    Provider(
        "moonshot",
        "Kimi（月之暗面）",
        "https://api.moonshot.cn/v1",
        ("kimi-k2.5", "moonshot-v1-8k"),
        "MOONSHOT_API_KEY",
        "模型 ID 随版本更新，建议 --list-models 刷新",
    ),
    Provider(
        "siliconflow",
        "硅基流动 SiliconFlow",
        "https://api.siliconflow.cn/v1",
        ("deepseek-ai/DeepSeek-V3", "Qwen/Qwen2.5-72B-Instruct"),
        "SILICONFLOW_API_KEY",
        "聚合端点，模型名带组织前缀",
    ),
    Provider(
        "volcengine",
        "火山方舟（豆包）",
        "https://ark.cn-beijing.volces.com/api/v3",
        (),
        "ARK_API_KEY",
        "模型填推理接入点 ID（ep-...），无统一模型名",
    ),
    Provider(
        "openai",
        "OpenAI",
        "https://api.openai.com/v1",
        ("gpt-4o-mini", "gpt-4o"),
        "OPENAI_API_KEY",
        "官方端点；国内网络通常需要代理或中转",
    ),
    Provider(
        "ollama",
        "Ollama（本地）",
        "http://localhost:11434/v1",
        ("qwen3-coder", "llama3.1"),
        "",
        "本地推理通常不校验 key；模型名以 `ollama list` 为准",
    ),
    Provider(
        "custom",
        "自定义 Provider（任意 OpenAI 兼容端点）",
        "",
        (),
        "",
        "内网网关 / 中转站 / LM Studio 等，自填 base_url 与模型 ID",
    ),
]

_BY_ID = {p.id: p for p in PROVIDERS}


def get_provider(provider_id: str) -> Provider | None:
    """按 id 取预设；未知 id 返回 None（调用方按自定义处理）。"""
    return _BY_ID.get((provider_id or "").strip().lower())


def default_provider_id() -> str:
    return PROVIDERS[0].id


def provider_models(provider_id: str) -> tuple[str, ...]:
    preset = get_provider(provider_id)
    return preset.models if preset else ()


def provider_env_key(provider_id: str) -> str:
    preset = get_provider(provider_id)
    return preset.env_key if preset else ""


def resolve_provider_defaults(provider_id: str, block: dict | None, env: dict | None = None) -> dict:
    """把一个厂商块解析成 base_url / api_key / model 默认值（不覆盖调用方已有字段）。

    block 是配置 `providers.<id>` 的内容；缺失字段用预设补。key 依次取
    block.api_key → 预设专属环境变量 → 通用 MINIAGENT_API_KEY / OPENAI_API_KEY。
    """
    preset = get_provider(provider_id)
    block = block if isinstance(block, dict) else {}
    env = env or {}
    base_url = str(block.get("base_url") or (preset.base_url if preset else "")).strip()
    model = str(block.get("model") or (preset.models[0] if preset and preset.models else "")).strip()
    key = str(block.get("api_key") or "").strip()
    if not key and preset and preset.env_key:
        key = str(env.get(preset.env_key) or "").strip()
    if not key:
        key = str(env.get("MINIAGENT_API_KEY") or env.get("OPENAI_API_KEY") or "").strip()
    return {"base_url": base_url, "api_key": key, "model": model}


def fetch_models(base_url: str, api_key: str = "", timeout: float = 15.0) -> list[str]:
    """GET {base_url}/models，返回模型 ID 列表（去重、排序）。

    兼容 OpenAI 的 {"data":[{"id":...}]}、Ollama 的 {"models":[...]} 与裸数组；
    网络/HTTP/JSON 错误统一抛 ProviderError，消息带可操作提示。
    """
    base = (base_url or "").strip().rstrip("/")
    if not base:
        raise ProviderError("base_url 为空，无法拉取模型列表")
    url = f"{base}/models"
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ProviderError(f"base_url 必须是 http/https 地址: {base_url}")
    headers = {"Accept": "application/json", "User-Agent": "miniagent/models"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace").replace("\n", " ")[:300]
        except Exception:  # noqa: BLE001 - 诊断信息拿不到也不影响报错
            detail = ""
        hint = "（鉴权失败，检查 API Key）" if exc.code in (401, 403) else ""
        raise ProviderError(
            f"HTTP {exc.code} {exc.reason}{hint}" + (f"：{detail}" if detail else ""),
            code=exc.code,
        ) from exc
    except (urllib.error.URLError, socket.timeout) as exc:
        raise ProviderError(f"连接失败：{exc}（检查 base_url / 网络 / 代理）") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ProviderError(f"响应不是 JSON（{url}）：{raw[:200]}") from exc

    items = []
    if isinstance(data, dict):
        items = data.get("data") or data.get("models") or []
    elif isinstance(data, list):
        items = data
    if not isinstance(items, list):
        raise ProviderError("响应缺少 data/models 数组")

    models: list[str] = []
    for item in items:
        if isinstance(item, str):
            name = item.strip()
        elif isinstance(item, dict):
            name = str(item.get("id") or item.get("name") or "").strip()
        else:
            name = ""
        if name and name not in models:
            models.append(name)
    models.sort(key=str.lower)
    return models


def model_choices(models: list[str], preset_models: tuple[str, ...], limit: int = 30) -> list[str]:
    """交互展示用：远端列表优先；为空时退回预设建议；截断到 limit。"""
    source = models or list(preset_models)
    return source[:limit]


def providers_to_map(value) -> dict:
    """providers 字段归一成 {id: block}（内存表示，全代码统一用 dict）。

    落盘格式是数组（每条带 id）；旧对象形式（`providers.<id>： {...}`）
    兼容读取，下次 --init 更新时会自动迁移成数组。坏条目跳过，不阻塞启动。
    """
    if isinstance(value, dict):
        return {str(k): dict(v) for k, v in value.items() if isinstance(v, dict)}
    if isinstance(value, list):
        out: dict[str, dict] = {}
        for entry in value:
            if not isinstance(entry, dict):
                continue
            pid = str(entry.get("id") or "").strip()
            if not pid:
                continue
            out[pid] = {k: v for k, v in entry.items() if k != "id"}
        return out
    return {}


def providers_to_list(mapping: dict) -> list:
    """落監格式：数组，每条带 id（dict 保序，先配置的在前）。"""
    return [{"id": pid, **block} for pid, block in mapping.items()]


def merge_provider_block(
    existing: dict,
    provider_id: str,
    base_url: str,
    api_key: str,
    model: str,
) -> dict:
    """把一个厂商块合并进已有配置（--init 落盘前的纯函数，便于单测）。

    - 落盘 providers 为数组（每条带 id）；旧对象形式输入自动迁移；
    - 保留其他厂商条目与其他顶层设置；
    - 移除顶层 base_url / model / api_key：避免旧式顶层字段压住 provider 选择；
    - 空键不落盘（key 走环境变量）。
    """
    providers = providers_to_map(existing.get("providers"))
    block = dict(providers.get(provider_id) or {})
    if base_url:
        block["base_url"] = base_url
    if api_key:
        block["api_key"] = api_key
    else:
        block.pop("api_key", None)
    if model:
        block["model"] = model
    providers[provider_id] = block
    out = dict(existing)
    for legacy in ("base_url", "model", "api_key"):
        out.pop(legacy, None)
    out["provider"] = provider_id
    out["providers"] = providers_to_list(providers)
    return out


def describe_preset(provider: Provider) -> str:
    models = "、".join(provider.models) if provider.models else "模型名自填"
    return f"{provider.name} · {models}"