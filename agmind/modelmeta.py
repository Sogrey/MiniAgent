"""模型元数据：每模型的上下文窗口 / 最大输出 / 推理与多模态标记 / 可选价目。

数据源决策（roadmap「模型元数据」条目，2026-12-18 定稿）：
- **内置表只收高置信经典规格**（多年稳定、争议小的数字），不收价格——
  价目时效性太强，内置价目会误导；价格只认配置声明；
- **配置声明是主渠道**（config.model_meta）：新模型/新价格由用户声明，
  字段级覆盖内置表，支持精确键与 `前缀*` 通配；
- **端点探测不做**：OpenAI 兼容端点普遍不返回上下文规格，探测不可靠
  （OpenRouter 风格字段待到真实端点时再评估）。
- 溯源：解析结果带 source，/model status 明确标注「内置 / 内置·族 /
  配置覆盖 / 未收录」——用户永远知道数字从哪来。

内置表验证日期 2026-12：「经典」型号的窗口/输出规格；2026 新产品代
（各厂新系列）请用配置声明覆盖，别指望内置表追版本。
"""
from __future__ import annotations

from dataclasses import dataclass, replace

# 内置表的时间戳口径：展示时用，提示用户数据新鲜度
BUILTIN_VERIFIED = "2026-12"


@dataclass(frozen=True)
class ModelMeta:
    """单个模型的元数据。None = 未知（调用方保守处理）。"""

    context_window: int | None = None  # 输入窗口（tokens）
    max_output: int | None = None      # 单次最大输出（tokens）
    reasoning: bool | None = None      # 推理模型（思考链）
    vision: bool | None = None         # 多模态图像输入
    cost_in: float | None = None       # 美元 / 1M input tokens（只来自配置）
    cost_out: float | None = None      # 美元 / 1M output tokens（只来自配置）
    source: str = "unknown"            # builtin / builtin-prefix / config / config-prefix / unknown


# 经典型号精确表（窗口/输出/标记；无价格——见模块注释）
BUILTIN: dict[str, ModelMeta] = {
    # OpenAI
    "gpt-4o": ModelMeta(128_000, 16_384, vision=True, source="builtin"),
    "gpt-4o-mini": ModelMeta(128_000, 16_384, vision=True, source="builtin"),
    "gpt-4.1": ModelMeta(1_047_576, 32_768, vision=True, source="builtin"),
    "gpt-4.1-mini": ModelMeta(1_047_576, 32_768, vision=True, source="builtin"),
    "o1": ModelMeta(200_000, 100_000, reasoning=True, source="builtin"),
    "o3-mini": ModelMeta(200_000, 100_000, reasoning=True, source="builtin"),
    # Anthropic（全线 200k 窗口是稳定事实）
    "claude-sonnet-4": ModelMeta(200_000, 64_000, vision=True, source="builtin"),
    "claude-opus-4": ModelMeta(200_000, 32_000, vision=True, source="builtin"),
    "claude-3-5-sonnet": ModelMeta(200_000, 8_192, vision=True, source="builtin"),
    "claude-3-5-haiku": ModelMeta(200_000, 8_192, vision=True, source="builtin"),
    # DeepSeek
    "deepseek-chat": ModelMeta(128_000, 8_192, source="builtin"),
    "deepseek-reasoner": ModelMeta(128_000, 65_536, reasoning=True, source="builtin"),
    # 阿里百炼 Qwen（经典三档；变体后缀如 -128k 由前缀规则兜底）
    "qwen-max": ModelMeta(32_768, 8_192, source="builtin"),
    "qwen-plus": ModelMeta(131_072, 8_192, source="builtin"),
    "qwen-turbo": ModelMeta(1_000_000, 8_192, source="builtin"),
    # 智谱（经典 GLM-4 系）
    "glm-4": ModelMeta(128_000, 4_096, source="builtin"),
    "glm-4-plus": ModelMeta(128_000, 4_096, source="builtin"),
    "glm-4-air": ModelMeta(128_000, 4_096, source="builtin"),
    # Kimi（moonshot-v1 变体在名字里直接带窗口后缀，见 DEBUG 规则）
    "kimi-k2": ModelMeta(131_072, 8_192, source="builtin"),
    "kimi-latest": ModelMeta(131_072, 8_192, source="builtin"),
    # 硅基流动 / 火山方舟走第三方托管的 Qwen、DeepSeek 同族，靠前缀兜底
}

# 族前缀规则：内置精确表未命中时按前缀推断（顺序敏感，长前缀在前）
PREFIX_RULES: list[tuple[str, ModelMeta]] = [
    ("gpt-4.1", ModelMeta(1_047_576, 32_768, vision=True, source="builtin-prefix")),
    ("gpt-4o", ModelMeta(128_000, 16_384, vision=True, source="builtin-prefix")),
    ("claude", ModelMeta(200_000, 8_192, vision=True, source="builtin-prefix")),
    ("deepseek-reasoner", ModelMeta(128_000, 65_536, reasoning=True, source="builtin-prefix")),
    ("deepseek-r1", ModelMeta(128_000, 65_536, reasoning=True, source="builtin-prefix")),
    ("deepseek", ModelMeta(128_000, 8_192, source="builtin-prefix")),
    ("qwen", ModelMeta(131_072, 8_192, source="builtin-prefix")),
    ("glm", ModelMeta(128_000, 4_096, source="builtin-prefix")),
    ("kimi", ModelMeta(131_072, 8_192, source="builtin-prefix")),
    ("moonshot", ModelMeta(131_072, 8_192, source="builtin-prefix")),
    # 推理模型族：o1/o3/o4 前缀（OpenAI）
    ("o1", ModelMeta(200_000, 100_000, reasoning=True, source="builtin-prefix")),
    ("o3", ModelMeta(200_000, 100_000, reasoning=True, source="builtin-prefix")),
    ("o4", ModelMeta(200_000, 100_000, reasoning=True, source="builtin-prefix")),
]

# moonshot-v1 变体名自带窗口：moonshot-v1-8k / -32k / -128k
_MOONSHOT_SUFFIX = {"8k": 8_192, "32k": 32_768, "128k": 131_072}


def _moonshot_variant(model: str) -> ModelMeta | None:
    if not model.startswith("moonshot-v1-"):
        return None
    tail = model.rsplit("-", 1)[-1]
    window = _MOONSHOT_SUFFIX.get(tail)
    if window is None:
        return None
    return ModelMeta(window, 8_192, source="builtin-prefix")


def _lookup_builtin(model: str) -> ModelMeta | None:
    if model in BUILTIN:
        return BUILTIN[model]
    variant = _moonshot_variant(model)
    if variant is not None:
        return variant
    for prefix, meta in PREFIX_RULES:
        if model.startswith(prefix):
            return meta
    return None


# --------------------------------------------------------------------------
# 配置覆盖（model_meta）
# --------------------------------------------------------------------------


def _parse_config_entry(raw: object, source: str) -> ModelMeta | None:
    """配置条目 → ModelMeta。容忍字段类型错误（int/float/bool 强转，非法值当 None）。"""
    if not isinstance(raw, dict):
        return None
    def _int(key: str) -> int | None:
        value = raw.get(key)
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None
    def _float(key: str) -> float | None:
        value = raw.get(key)
        try:
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None
    def _bool(key: str) -> bool | None:
        value = raw.get(key)
        return bool(value) if value is not None else None
    return ModelMeta(
        context_window=_int("context_window"),
        max_output=_int("max_output"),
        reasoning=_bool("reasoning"),
        vision=_bool("vision"),
        cost_in=_float("cost_in"),
        cost_out=_float("cost_out"),
        source=source,
    )


def _lookup_config(model: str, overrides: dict | None) -> ModelMeta | None:
    """配置轨解析：通配（最长前缀优先）打底 + 精确键字段级覆盖。

    例：同时声明 "deepseek-*": {context_window} 与 "deepseek-v4": {cost_*} 时，
    两处字段应合而为一，精确键的字段优先。
    """
    if not isinstance(overrides, dict):
        return None
    wildcard_base: ModelMeta | None = None
    candidates = [
        (key[:-1], value) for key, value in overrides.items()
        if isinstance(key, str) and key.endswith("*") and len(key) > 1
    ]
    for prefix, value in sorted(candidates, key=lambda item: -len(item[0])):
        if model.startswith(prefix):
            wildcard_base = _parse_config_entry(value, "config-prefix")
            break
    exact = _parse_config_entry(overrides[model], "config") if model in overrides else None
    if exact is None:
        return wildcard_base
    if wildcard_base is None:
        return exact
    return replace(_merge(wildcard_base, exact), source="config")


def _merge(base: ModelMeta | None, overlay: ModelMeta | None) -> ModelMeta:
    """字段级合并：overlay 非 None 的字段覆盖 base，其余回落 base。"""
    if overlay is None:
        return base or ModelMeta()
    if base is None:
        return overlay
    return replace(
        base,
        context_window=overlay.context_window if overlay.context_window is not None else base.context_window,
        max_output=overlay.max_output if overlay.max_output is not None else base.max_output,
        reasoning=overlay.reasoning if overlay.reasoning is not None else base.reasoning,
        vision=overlay.vision if overlay.vision is not None else base.vision,
        cost_in=overlay.cost_in if overlay.cost_in is not None else base.cost_in,
        cost_out=overlay.cost_out if overlay.cost_out is not None else base.cost_out,
        source=overlay.source,
    )


def resolve(model: str, overrides: dict | None = None) -> ModelMeta:
    """解析一个模型的元数据。

    优先级（字段级）：配置精确 > 内置精确 > 配置前缀 > 内置前缀 > 未知。
    实际实现为两轨合并：配置轨（精确/前缀）覆盖内置轨（精确/前缀）。
    """
    name = (model or "").strip().lower()
    if not name:
        return ModelMeta()
    return _merge(_lookup_builtin(name), _lookup_config(name, overrides))


def has_price(meta: ModelMeta) -> bool:
    return meta.cost_in is not None and meta.cost_out is not None


def estimate_cost(meta: ModelMeta, prompt_tokens: int, completion_tokens: int) -> float | None:
    """按价目估算费用（美元）。价目缺一半也拒绝算（避免半价误导）。"""
    if not has_price(meta):
        return None
    return (max(0, prompt_tokens) / 1_000_000) * float(meta.cost_in or 0) + (
        max(0, completion_tokens) / 1_000_000
    ) * float(meta.cost_out or 0)
