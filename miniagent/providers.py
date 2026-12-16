"""模型厂商预设与模型列表拉取（v0.6.6 打包 A 阶段）。

解决「base_url / key / 模型名全写死」的问题：
- 常用厂商做成预设（id / 名称 / OpenAI 兼容根地址 / 常见模型 / 专属环境变量）；
- 配置文件里可预留多个厂商块 `providers`，用 `provider` 选当前生效的一个；
- `--init` 交互选择厂商、填 key、从端点 `/models` 拉取真实模型清单再选；
- 启动时可临时覆盖（--provider / --custom-base-url / --custom-model-id 等），
  不落盘，适合 CI 与多端点切换。

预设端点默认 OpenAI 兼容（/chat/completions + Bearer）；Anthropic 官方 API 用
compatibility="anthropic" 走 Messages API（/messages + x-api-key + anthropic-version）。
零第三方依赖，只用标准库 urllib。
"""
from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from .llm import ANTHROPIC_VERSION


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
    # 端点协议：空 = OpenAI 兼容（默认）；"anthropic" = Messages API（x-api-key + /messages）
    compatibility: str = ""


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
    # anthropic 放第 3 位：紧跟 teleai / deepseek 两家主力，常见选型一屏可见；
    # 其后预设序号整体后移一位（1=teleai 2=deepseek 3=anthropic …）
    Provider(
        "anthropic",
        "Anthropic（Claude，官方）",
        "https://api.anthropic.com/v1",
        ("claude-sonnet-4-5", "claude-haiku-4-5"),
        "ANTHROPIC_API_KEY",
        "官方 Messages API（anthropic 协议）；国内网络通常需要代理或中转",
        "anthropic",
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


def fetch_models(base_url: str, api_key: str = "", timeout: float = 15.0, compatibility: str = "openai") -> list[str]:
    """GET {base_url}/models，返回模型 ID 列表（去重、排序）。

    兼容 OpenAI 的 {"data":[{"id":...}]}、Ollama 的 {"models":[...]} 与裸数组；
    Anthropic 的 GET /v1/models 也是 {"data":[...]}，但鉴权走 x-api-key +
    anthropic-version 头。网络/HTTP/JSON 错误统一抛 ProviderError，消息带可操作提示。
    """
    base = (base_url or "").strip().rstrip("/")
    if not base:
        raise ProviderError("base_url 为空，无法拉取模型列表")
    url = f"{base}/models"
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ProviderError(f"base_url 必须是 http/https 地址: {base_url}")
    headers = {"Accept": "application/json", "User-Agent": "miniagent/models"}
    if compatibility == "anthropic":
        if api_key:
            headers["x-api-key"] = api_key
        headers["anthropic-version"] = ANTHROPIC_VERSION
    elif api_key:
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


# ---------- 模型清单缓存（v0.6.13） ----------
# /model list 与 --list-models 的 GET /models 结果落盘，跨项目共享：
# 新缓存直接用（省一次网络往返与可能的 timeout），--refresh 强拉；网络失败退回旧缓存。
# 缓存是尽力而为的加速层：读坏了当没有、写失败了不挡主流程。

MODELS_CACHE_VERSION = 1
MODELS_CACHE_TTL = 24 * 3600  # 24 小时内视为新鲜
MODELS_CACHE_MAX_ENTRIES = 20  # 按最近拉取时间保留，防止长期使用无限增长


class ModelsResult(NamedTuple):
    """一次清单获取的结果与来源（展示层据此说清「实时/缓存/旧缓存」）。"""

    models: list[str]
    source: str  # network | cache | cache-fallback
    age_seconds: float = 0.0
    error: str = ""


def default_cache_path(home: Path | None = None) -> Path:
    """用户级缓存位置：与用户级配置同根（~/.mini-agent/），跨项目共享。"""
    base = Path(home).expanduser() if home is not None else Path.home()
    return base / ".mini-agent" / "models-cache.json"


def _cache_key(base_url: str) -> str:
    return (base_url or "").strip().rstrip("/")


def load_models_cache(path: Path) -> dict:
    """读缓存文件；缺失/坏 JSON/结构不对一律返回空表（不阻塞启动）。"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"version": MODELS_CACHE_VERSION, "entries": {}}
    entries = data.get("entries") if isinstance(data, dict) else None
    if not isinstance(entries, dict):
        entries = {}
    return {
        "version": MODELS_CACHE_VERSION,
        "entries": {str(k): v for k, v in entries.items() if isinstance(v, dict)},
    }


def save_models_cache(path: Path, base_url: str, models: list[str]) -> None:
    """写入一个端点的清单（原子替换 + 条目上限）；失败静默，缓存不挡主流程。"""
    path = Path(path)
    entries = dict(load_models_cache(path)["entries"])
    entries[_cache_key(base_url)] = {"fetched_at": time.time(), "models": [str(m) for m in models]}
    if len(entries) > MODELS_CACHE_MAX_ENTRIES:
        ordered = sorted(entries.items(), key=lambda kv: float(kv[1].get("fetched_at") or 0), reverse=True)
        entries = dict(ordered[:MODELS_CACHE_MAX_ENTRIES])
    payload = {"version": MODELS_CACHE_VERSION, "entries": entries}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def cached_models(path: Path, base_url: str) -> tuple[list[str], float] | None:
    """取某端点的缓存：(模型清单, 距今秒数)；没有有效缓存返回 None。"""
    entry = load_models_cache(path)["entries"].get(_cache_key(base_url))
    if not entry:
        return None
    models, fetched_at = entry.get("models"), entry.get("fetched_at")
    if not isinstance(models, list) or not isinstance(fetched_at, (int, float)):
        return None
    return [str(m) for m in models], max(0.0, time.time() - float(fetched_at))


def fetch_models_cached(
    base_url: str,
    api_key: str = "",
    *,
    cache_path: Path | None = None,
    refresh: bool = False,
    ttl: float = MODELS_CACHE_TTL,
    timeout: float = 15.0,
    compatibility: str = "openai",
    fetch=None,
) -> ModelsResult:
    """缓存优先的模型清单获取。

    - 缓存新鲜且未 --refresh：直接返回（source=cache）；
    - 否则打网络，成功后刷新缓存（source=network）；
    - 网络失败但有旧缓存：返回旧清单并带上错误说明（source=cache-fallback），
      让「离线也能 /model status 看个大概」；没有缓存才把 ProviderError 抛出去。
    compatibility 透传给 fetch（anthropic 端点换鉴权头）；
    fetch 可注入（测试替身 / 复用 cli 模块上的同名函数以便打桩）。
    """
    fetch = fetch or fetch_models
    cached = cached_models(cache_path, base_url) if cache_path is not None else None
    if cached and not refresh and cached[1] <= ttl:
        return ModelsResult(cached[0], "cache", cached[1])
    try:
        models = fetch(base_url, api_key, timeout=timeout, compatibility=compatibility)
    except ProviderError as exc:
        if cached:
            return ModelsResult(cached[0], "cache-fallback", cached[1], str(exc))
        raise
    if cache_path is not None:
        save_models_cache(cache_path, base_url, models)
    return ModelsResult(models, "network")


def merge_model_choices(models: list[str], preset_models: tuple[str, ...] = ()) -> tuple[list[str], set[str]]:
    """端点真实清单优先，预设建议补在后面（去重）。

    去重按大小写不敏感比较：端点常见小写 id（xing4.1-preview），预设多按官方
    大小写写（Xing4.1-Preview），同一模型的两种写法不该当成两条。
    返回 (合并列表, 仅来自预设的条目集合)——后者供展示层标注「预设建议」，
    避免把没在端点上验证过的模型名当成可用清单。
    """
    merged = list(dict.fromkeys(str(m) for m in models))
    seen = {m.lower() for m in merged}
    extras = [m for m in preset_models if m and m.lower() not in seen]
    return merged + extras, set(extras)