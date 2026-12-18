"""OpenClaw 配置导入：openclaw.json → agmind 用户级配置一键转换。

实现口径（2026-12-18，按 OpenClaw 官方文档与公开教程整理，**尚无真实
openclaw.json 样例校验**——字段如有出入以报错提示为准，欢迎提样例修正）：

- 结构：``models.providers.<id> = {baseUrl, apiKey, api, authHeader?, models: [...]}``
  模型条目 ``{id, name, reasoning, input: ["text","image"], cost: {input, output,
  cacheRead, cacheWrite}, contextWindow, maxTokens}``；
  默认模型 ``agents.defaults.model.primary = "<providerId>/<modelId>"``；
- ``api`` 取值：``openai-completions``（baseUrl 带 /v1）/ ``anthropic-messages``
  （不带 /v1）→ agmind 的 compatibility openai / anthropic；其余取值警告后按
  openai 兜底；
- 模型规格进 ``model_meta``（contextWindow/maxTokens/reasoning/image 输入），
  cost>0 时也导入并按「美元/1M tokens」解释（OpenRouter 口径，文档未明示单位，
  报告中提示核对）；
- ``providerAuthEnvVars``（声明式鉴权探测）：apiKey 为空时按声明顺序探测
  环境变量，取第一个非空值（roadmap 原意）；仍取不到则导入空 Key 并提示；
- JSON5 容忍解析：注释（// 与 /* */）、尾逗号、单引号字符串——不带第三方库，
  小扫描器归一成标准 JSON 再 loads；
- 写入：合并进用户级 ``~/.agmind/config.json``（providers 按 id 合并、导入覆盖
  同 id；model_meta 合并；primary 存在则设 provider/model），写前备份 .bak；
  agents.defaults.models 的 alias 映射 agmind 不支持，忽略并提示。

零依赖：全程标准库。
"""
from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .config import save_user_config, user_config_path, user_config_paths

# OpenClaw api 取值 → agmind compatibility
_API_COMPAT = {
    "openai-completions": "openai",
    "anthropic-messages": "anthropic",
}


# --------------------------------------------------------------------------
# JSON5 容忍解析
# --------------------------------------------------------------------------


def normalize_json5(text: str) -> str:
    """把 JSON5 常用扩展归一成标准 JSON：去注释、单引号转双引号、去尾逗号。

    扫描器逐字符走：字符串内容原样保留（单引号串转双引号、内容转义），
    尾逗号用 pending 状态机在「逗号后的下一个有效字符是 }/]」时丢弃——
    字符串里的 ",}" / ",]" 不会被误伤。
    """
    out: list[str] = []
    pending_comma = False

    def emit(ch: str) -> None:
        """普通态输出一个字符：先 flush 悬挂尾逗号（} / ] 前丢弃）。"""
        nonlocal pending_comma
        if pending_comma:
            if ch not in "}]":
                out.append(",")
            pending_comma = False
        if ch:
            out.append(ch)

    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":  # 行注释
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":  # 块注释
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i = min(i + 2, n)
            continue
        if ch in ('"', "'"):  # 字符串：统一输出为双引号；内部逗号不经 pending
            quote = ch
            i += 1
            emit('"')
            while i < n:
                c = text[i]
                if c == "\\" and i + 1 < n:
                    esc = text[i + 1]
                    out.append("'" if esc == "'" else "\\" + esc)  # \' 在双引号串无需转义
                    i += 2
                    continue
                if c == quote:
                    break
                out.append('\\"' if c == '"' else c)
                i += 1
            out.append('"')
            i += 1  # 跳过闭合引号（未闭合则由 json.loads 报错）
            continue
        if ch == ",":
            pending_comma = True
            i += 1
            continue
        if ch.strip():  # 普通可见字符
            emit(ch)
        # 空白：直接忽略——pending 逗号留给下一个有效字符判断（空格不该决定逗号去留）
        i += 1
    if pending_comma:  # 尾随悬挂逗号（文档末尾脏输入）：丢
        pass
    return "".join(out)


def parse_json5(text: str) -> dict:
    """解析 JSON5 文本（容忍注释/尾逗号/单引号）。顶层非对象或语法错误抛 ValueError。"""
    try:
        data = json.loads(normalize_json5(text))
    except json.JSONDecodeError as exc:
        raise ValueError(f"openclaw.json 解析失败: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("openclaw.json 顶层应为 JSON 对象")
    return data


# --------------------------------------------------------------------------
# 字段映射转换
# --------------------------------------------------------------------------


@dataclass
class ImportResult:
    providers: list[dict] = field(default_factory=list)  # agmind providers 数组条目
    primary_provider: str = ""
    primary_model: str = ""
    model_meta: dict = field(default_factory=dict)      # 供 config.model_meta 合并
    warnings: list[str] = field(default_factory=list)


def _env_probe(env_names: object, environ: dict) -> str:
    """providerAuthEnvVars 声明式探测：按声明顺序取第一个非空环境变量。"""
    if not isinstance(env_names, list):
        return ""
    for name in env_names:
        value = (environ or {}).get(str(name), "").strip()
        if value:
            return value
    return ""


def convert(data: dict, environ: dict | None = None) -> ImportResult:
    """把 openclaw.json 顶层对象转换成 agmind 配置片段（providers/model_meta/默认模型）。"""
    environ = dict(os.environ if environ is None else environ)
    result = ImportResult()
    models_root = data.get("models")
    providers_raw = models_root.get("providers") if isinstance(models_root, dict) else None
    if not isinstance(providers_raw, dict) or not providers_raw:
        raise ValueError("未找到 models.providers（OpenClaw 的厂商配置块）——确认这是 openclaw.json？")

    primary = ""
    agents = data.get("agents")
    if isinstance(agents, dict) and isinstance(agents.get("defaults"), dict):
        model_sel = agents["defaults"].get("model")
        if isinstance(model_sel, dict):
            primary = str(model_sel.get("primary") or "").strip()
    if primary and "/" in primary:
        result.primary_provider, _, result.primary_model = primary.partition("/")
    elif primary:
        result.warnings.append(f"默认模型引用 '{primary}' 不含 '/'（应为 <provider>/<model>），忽略")

    seen_model_ids: dict[str, str] = {}
    cost_noted = False
    for pid, block in providers_raw.items():
        pid = str(pid).strip()
        if not pid or not isinstance(block, dict):
            result.warnings.append(f"厂商条目 '{pid}' 非对象，跳过")
            continue
        base_url = str(block.get("baseUrl") or "").strip()
        if not base_url:
            result.warnings.append(f"厂商 '{pid}' 缺 baseUrl，跳过")
            continue
        api_kind = str(block.get("api") or "openai-completions").strip()
        compatibility = _API_COMPAT.get(api_kind)
        if compatibility is None:
            compatibility = "openai"
            result.warnings.append(
                f"厂商 '{pid}' 的 api='{api_kind}' 不是 openai-completions/anthropic-messages，按 openai 兜底"
            )
        api_key = str(block.get("apiKey") or "").strip()
        if not api_key:
            api_key = _env_probe(block.get("providerAuthEnvVars"), environ)
            if api_key:
                result.warnings.append(f"厂商 '{pid}' 的 apiKey 来自 providerAuthEnvVars 环境变量探测")
        if not api_key:
            result.warnings.append(f"厂商 '{pid}' 的 apiKey 为空（本地端点可忽略）")

        # 模型清单：默认模型 + 元数据
        model_ids: list[str] = []
        models_raw = block.get("models")
        if isinstance(models_raw, list):
            for m in models_raw:
                if not isinstance(m, dict):
                    continue
                mid = str(m.get("id") or "").strip()
                if not mid:
                    continue
                model_ids.append(mid)
                meta: dict = {}
                if isinstance(m.get("contextWindow"), (int, float)):
                    meta["context_window"] = int(m["contextWindow"])
                if isinstance(m.get("maxTokens"), (int, float)):
                    meta["max_output"] = int(m["maxTokens"])
                if m.get("reasoning") is not None:
                    meta["reasoning"] = bool(m["reasoning"])
                inputs = m.get("input")
                if isinstance(inputs, list) and any("image" in str(x) for x in inputs):
                    meta["vision"] = True
                cost = m.get("cost")
                if isinstance(cost, dict):
                    try:
                        cin = float(cost.get("input") or 0)
                        cout = float(cost.get("output") or 0)
                    except (TypeError, ValueError):
                        cin = cout = 0.0
                    if cin > 0 and cout > 0:
                        # 单位未在 OpenClaw 文档中确认：按 OpenRouter 口径（美元/1M tokens）解释
                        meta["cost_in"], meta["cost_out"] = cin, cout
                        if not cost_noted:
                            result.warnings.append(
                                "cost 数值按「美元 / 1M tokens」解释（OpenRouter 口径，OpenClaw 文档未明示单位），"
                                "导入后请按你的价目核对 model_meta"
                            )
                            cost_noted = True
                if meta:
                    if mid in seen_model_ids and seen_model_ids[mid] != pid:
                        result.warnings.append(
                            f"模型 id '{mid}' 在厂商 '{seen_model_ids[mid]}' 与 '{pid}' 重复，"
                            "后者元数据覆盖前者"
                        )
                    seen_model_ids[mid] = pid
                    result.model_meta[mid] = meta

        entry: dict = {"id": pid, "base_url": base_url, "model": ""}
        if api_key:
            entry["api_key"] = api_key
        if compatibility != "openai":
            entry["compatibility"] = compatibility
        # 默认模型：primary 指向本厂商用之，否则第一个模型
        if result.primary_provider == pid and result.primary_model in model_ids:
            entry["model"] = result.primary_model
        elif model_ids:
            entry["model"] = model_ids[0]
            if result.primary_provider == pid and result.primary_model:
                result.warnings.append(
                    f"默认模型 '{result.primary_model}' 不在厂商 '{pid}' 的模型清单里，"
                    f"退回首个模型 {model_ids[0]}"
                )
        else:
            entry["model"] = "gpt-4o-mini"
            result.warnings.append(f"厂商 '{pid}' 无模型清单，model 留默认（请手动补）")
        result.providers.append(entry)

    if result.primary_provider and result.primary_provider not in {
        p["id"] for p in result.providers
    }:
        result.warnings.append(
            f"默认模型引用的厂商 '{result.primary_provider}' 未导入，provider/model 不设置"
        )
        result.primary_provider = ""
        result.primary_model = ""

    # 别名映射（agents.defaults.models）：agmind 用模型 id 直切，不支持别名
    aliases = (
        agents["defaults"].get("models")
        if isinstance(agents, dict) and isinstance(agents.get("defaults"), dict)
        else None
    )
    if isinstance(aliases, dict) and aliases:
        result.warnings.append(
            f"检测到 {len(aliases)} 条别名映射（agents.defaults.models）：agmind 以模型 id 直切，"
            "别名不导入"
        )
    return result


# --------------------------------------------------------------------------
# 合并写入用户级配置
# --------------------------------------------------------------------------


def _providers_to_list(raw) -> list[dict]:
    """现配置的 providers 归一成数组形式（数组直用；对象 {id: block} 转数组）。"""
    if isinstance(raw, list):
        return [dict(p) for p in raw if isinstance(p, dict) and p.get("id")]
    if isinstance(raw, dict):
        return [dict({"id": k}, **(v if isinstance(v, dict) else {})) for k, v in raw.items()]
    return []


def _merge_user_config(existing: dict, result: ImportResult) -> dict:
    """把导入结果合并进现有用户级配置：providers 按 id（导入覆盖同 id）、
    model_meta 合并、primary 有效则设 provider/model。原地修改并返回。"""
    providers = _providers_to_list(existing.get("providers"))
    index = {str(p.get("id")): i for i, p in enumerate(providers)}
    for entry in result.providers:
        if str(entry["id"]) in index:
            providers[index[str(entry["id"])]] = entry  # 导入覆盖同 id（重迁移语义）
        else:
            providers.append(entry)
            index[str(entry["id"])] = len(providers) - 1
    existing["providers"] = providers
    if result.model_meta:
        merged_meta = existing.get("model_meta") if isinstance(existing.get("model_meta"), dict) else {}
        merged_meta.update(result.model_meta)
        existing["model_meta"] = merged_meta
    if result.primary_provider and result.primary_model:
        existing["provider"] = result.primary_provider
        existing["model"] = result.primary_model
    return existing


def import_openclaw(
    path: str | Path | None = None,
    home: Path | None = None,
    environ: dict | None = None,
) -> tuple[ImportResult, Path]:
    """执行导入：读 openclaw.json → 转换 → 合并写用户级配置（写前备份）。

    path 为空时用默认位置 ~/.openclaw/openclaw.json。返回 (转换结果, 写入路径)。
    文件不存在/解析失败抛 ValueError / FileNotFoundError，由 CLI 层转可读输出。
    """
    src = Path(path).expanduser() if path else Path(
        (Path(home) if home is not None else Path.home()) / ".openclaw" / "openclaw.json"
    )
    try:
        text = src.read_text(encoding="utf-8")
    except OSError as exc:
        raise FileNotFoundError(f"openclaw.json 读取失败: {src}（{exc}）") from exc

    data = parse_json5(text)
    result = convert(data, environ)

    # 现有用户级配置：正统位置优先，都不存在则从空开始
    existing: dict = {}
    target = user_config_path(home)
    for candidate in user_config_paths(home):
        if candidate.is_file():
            try:
                loaded = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    existing = loaded
                    target = candidate  # 写回读到的那份（回退位置也保原路径）
            except (OSError, json.JSONDecodeError):
                pass  # 坏文件不阻塞导入：备份保留现场，从空开始
            break

    if target.is_file():
        backup = target.with_suffix(".json.bak")
        try:
            shutil.copy2(target, backup)
        except OSError:
            backup = None  # 备份失败不阻塞（目标文件本就未丢）
    else:
        backup = None

    _merge_user_config(existing, result)
    written = save_user_config(existing, home=home)
    # save_user_config 恒写正统位置；读到的是回退位置时，双份无害（正统生效）
    result.warnings.append(f"已写入 {written}" + (f"（原配置备份 {backup}）" if backup else "（无原配置，新建）"))
    return result, written
