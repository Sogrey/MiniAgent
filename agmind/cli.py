"""命令行入口：交互式 REPL（带补全的 TUI）+ 一次性执行（-p），以及会话管理命令。"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from . import __version__ as VERSION
from . import commands, context, filecommands, memory, theme, tools
from .config import Config, save_user_config, user_config_path
from .editor import LineEditor
from .llm import FallbackTarget, LLMClient
from .loop import AgentLoop, Approver, InterruptedTurn
from .menu import select_from_list
from .providers import (
    PROVIDERS,
    ProviderError,
    cached_models,
    default_cache_path,
    default_provider_id,
    fetch_models,
    fetch_models_cached,
    get_provider,
    merge_model_choices,
    merge_provider_block,
    model_choices,
    provider_models,
    providers_to_map,
)
from .session import Session, fork_session, latest, list_sessions, recent_other
from .tui import Console


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="agmind", description="命令行编程智能体（最小实现）")
    p.add_argument("-C", "--workspace", default=".", help="工作区目录，默认当前目录")
    p.add_argument("--config", help="配置文件路径；指定后只读该文件，默认按 工作区 config.json > ~/.agmind/config.json > .agent/config.json 合并查找")
    p.add_argument("--import-openclaw", nargs="?", const="", metavar="PATH", help="从 OpenClaw 迁移：导入 openclaw.json（默认 ~/.openclaw/openclaw.json）→ 合并进用户级 ~/.agmind/config.json（providers/model_meta/默认模型，写前备份 .bak）后退出")
    # OpenClaw 兼容：脚本直接复用时避免 argparse 报未知参数；值接收后忽略（roadmap）
    p.add_argument("--auth-choice", "--custom-auth-choice", dest="auth_choice", help=argparse.SUPPRESS)
    p.add_argument("--init", action="store_true", help="首次配置：交互式生成用户级 ~/.agmind/config.json（选厂商、填 key、拉取模型列表）")
    p.add_argument("-m", "--model", "--custom-model-id", dest="model", help="模型名，临时覆盖配置")
    p.add_argument("--base-url", "--custom-base-url", dest="base_url", help="OpenAI 兼容端点，如 https://api.example.com/v1；临时覆盖")
    p.add_argument("--provider", "--custom-provider-id", dest="provider", help="临时指定厂商：预设 id（teleai/deepseek/…）或 providers 中的自定义 id")
    p.add_argument("--api-key", "--custom-api-key", dest="api_key", help="临时指定 API Key（仅本进程，不落盘；勿写入会被分享的脚本）")
    p.add_argument("--compatibility", "--custom-compatibility", dest="compatibility", choices=["openai", "anthropic"], help="端点协议兼容性（兼容 OpenClaw 参数名）：openai = /chat/completions + Bearer（默认）；anthropic = Messages API（/messages + x-api-key）")
    p.add_argument("--list-models", action="store_true", help="从当前端点拉取模型列表（GET /models）后退出，不发对话")
    p.add_argument("--refresh", action="store_true", help="配合 --list-models：忽略本地清单缓存，强制重拉端点")
    p.add_argument("-p", "--print", dest="prompt", help="一次性执行后退出")
    p.add_argument("--resume", nargs="?", const="latest", help="恢复会话（默认最近一个；可传序号如 3 或完整 ID）")
    p.add_argument("--max-turns", type=int, help="最大工具轮数")
    p.add_argument("--yes", action="store_true", help="自动批准写文件与普通命令（高风险命令仍需确认）")
    p.add_argument("--plan", action="store_true", help="只读/计划模式，禁止写入与修改命令")
    p.add_argument("--outside", action="store_true", help="允许访问工作区外路径（每次仍需确认）")
    p.add_argument("--no-stream", action="store_true", help="关闭流式输出")
    p.add_argument("--no-color", action="store_true", help="关闭终端颜色")
    p.add_argument("--plugin", action="append", default=[], metavar="PATH", help="加载插件目录（可重复）；仓库内 .agmind/plugins 也始终扫描")
    p.add_argument("--version", action="version", version=f"agmind {VERSION}")
    return p


def _key_env_hint(provider_id: str) -> str:
    """该厂商对应的唯一环境变量名（每家一个，不一次性列三个兑底变量）。

    预设厂商用它自己的专属变量；自定义厂商兑底 agmind_API_KEY。
    实际解析仍兼容 OPENAI_API_KEY（providers.resolve_provider_defaults），
    这里只是提示文案选主名。
    """
    preset = get_provider(provider_id)
    return preset.env_key if preset and preset.env_key else "agmind_API_KEY"


def _prompt_api_key(keep: str = "", env_hint: str = "agmind_API_KEY", env_detected: bool = False) -> str:
    """读 Key（明文回显）。

    2026-12-13 真机反馈：getpass 不回显没必要——Key 只在本机终端/文件里，
    风险可控，回显反而便于确认是否粘错（鉴权失败重输的场景刚需）。
    env_detected：已检测到环境变量有值时在提示里标出来（2026-12-13 反馈：
    「- 清除改走环境变量」用户不知道环境变量到底有没有配）。
    返回：非空 = 新 Key；"-" = 清除改走环境变量；空 = 保留已存（keep 非空）
    或读环境变量 env_hint。
    """
    note = f"（已检测到 {env_hint}）" if env_detected else ""
    if keep:
        return input(f"API Key [{keep}]（回车保留 / - 清除改走环境变量 {env_hint}{note} / 新值覆盖）：").strip()
    return input(f"API Key（留空则用环境变量 {env_hint}{note}）：").strip()


def _choose_provider(current: str, configured: dict, raw: str) -> str:
    """解析用户输入的厂商选择：序号 / 预设 id / 已配置 id / 新自定义 id。"""
    raw = raw.strip()
    if not raw:
        return current or default_provider_id()
    if raw.isdigit() and 1 <= int(raw) <= len(PROVIDERS):
        return PROVIDERS[int(raw) - 1].id
    if get_provider(raw) is not None or raw in configured:
        return raw
    return raw  # 新自定义 id：登记为 custom provider 块


def _verify_provider(pid: str, base: str, key: str) -> bool:
    """用已有配置连一次 /models：能通 = 旧配置仍有效（不改动任何文件）。"""
    print(f"[init] 验证已有配置：{base}/models …")
    try:
        models = fetch_models(base, key, timeout=10)
    except ProviderError as exc:
        print(f"[init] 验证失败：{exc}")
        return False
    print(f"[init] 验证通过：「{pid}」配置有效，该 Key 下可用模型 {len(models)} 个。")
    return True


def _wizard_collect_endpoint_and_model(pid: str, block: dict, tag: str = "init") -> tuple[str, str, str] | None:
    """向导主段（--init 与 /provider 现场配置共用）：base_url → Key → 默认模型。

    - Key 验证与拉模型一体：401/403 在本步重输（ProviderError 带 code）；
      -/留空时验证兑环境变量（解析顺序与运行时同序，值不落盘）；
    - 网络类失败不卡死：退预设建议 + 手填；
    - 返回 (base, key, model)；必填为空或模型菜单取消返回 None；
      EOF/Ctrl-C 上抛，由调用方兜底（tag 用于提示前缀，/provider 复用时不串台）。
    """
    preset = get_provider(pid)
    default_base = str(block.get("base_url") or (preset.base_url if preset else "")).strip()
    saved_key = str(block.get("api_key") or "").strip()
    default_model = str(block.get("model") or (preset.models[0] if preset and preset.models else "")).strip()
    base = input(f"API 端点 base_url [{default_base or '必填'}]: ").strip() or default_base
    if not base:
        print(f"[{tag}] base_url 必填，已取消。")
        return None
    models: list[str] = []
    while True:
        env_name = _key_env_hint(pid)
        # 环境变量兑底与运行时解析同序（块 > 厂商专属 env > 通用 env）：
        # 2026-12-13 真机反馈：输入 - 清除/留空后，验证一步必须真的用上环境变量，
        # 否则拿空 Key 连云端必 401，「改走环境变量」的承诺没兑现
        env_value = (os.environ.get(env_name) or os.environ.get("agmind_API_KEY")
                     or os.environ.get("OPENAI_API_KEY") or "").strip()
        raw_key = _prompt_api_key(keep=saved_key, env_hint=env_name, env_detected=bool(env_value))
        if raw_key == "-":
            key = ""
        elif raw_key:
            key = raw_key
        else:
            key = saved_key
        # 验证用 verify_key（可兑环境变量）；落盘仍用 key（空 = 不落盘，运行时再解析）
        verify_key = key
        if not verify_key and env_value:
            verify_key = env_value
            print(f"[{tag}] 未输入 Key：用环境变量 {env_name} 验证")
        print(f"[{tag}] 正在连接 {base}/models 验证 Key 并获取可用模型清单 …")
        try:
            models = fetch_models(base, verify_key, timeout=10)
            print(f"[{tag}] 验证通过：该 Key 下可用模型 {len(models)} 个")
            break
        except ProviderError as exc:
            if exc.code in (401, 403):
                # 鉴权失败：Key 无效/无权限，必须重新配置，不允许带着坏 Key 继续往下走
                print(f"[{tag}] 鉴权失败（HTTP {exc.code}）：Key 无效或无权限，请重新输入。")
                print(f"[{tag}] （也可确认 Key 是否属于该厂商、base_url 是否写错；Ctrl-C 退出本次配置）")
                continue
            # 非鉴权失败（网络/超时等）：不阻塞配置，退回预设建议 + 手填
            print(f"[{tag}] 拉取失败：{exc}")
            print(f"[{tag}] 跳过验证，改用预设建议（稍后可用 /model list 重新拉取）")
            models = []
            break

    choices = model_choices(models, preset.models if preset else ())
    model = ""
    if choices:
        if default_model and default_model not in choices:
            # 当前配置的默认模型不在清单里：提到首位，光标停它上面，回车即保留
            choices = [default_model] + choices
        cursor = choices.index(default_model) if default_model in choices else 0
        title = "选择默认模型（该 Key 下可用）" if models else "模型清单拉取失败——以下为预设建议"
        result = select_from_list(title, choices, None, default=cursor, selected_suffix="（设为默认）", max_view=8)
        if result is None:
            print(f"\n[{tag}] 已取消，未写入。")
            return None
        model = choices[result] if isinstance(result, int) else result
    else:
        model = input(f"模型 ID [{default_model or '必填'}]: ").strip() or default_model
    if not model:
        print(f"[{tag}] 模型 ID 必填，已取消。")
        return None
    print(f"[{tag}] 默认模型：{model}；对话中可用 /model <ID> 随时切换，/model list 重新拉取清单。")
    return base, key, model


def init_config(provider_hint: str | None = None, home: Path | None = None) -> int:
    """首次配置：选厂商 → [已配置→ 直接用/verify 或 重新配置] → 填端点与 key →
    验证并拉取模型清单 → 选默认模型 → 写用户级 config.json。

    已配置厂商的特殊路径：选「直接使用旧配置」就只验证一次不改文件，验证通过
    provider 指过去即可开始对话；选「重新配置」走与新厂商完全相同的流程（覆盖该块）。
    provider + providers 数组多厂商预留；home 仅供测试注入。
    """  # noqa: D417
    path = user_config_path(home)
    print(f"[init] 用户级配置：{path}")
    existing: dict = {}
    if path.is_file():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            existing = payload if isinstance(payload, dict) else {}
        except (OSError, json.JSONDecodeError):
            # 坏文件不阻塞向导：按空配置走，写入时覆盖（用户可先备份）
            print("[init] 注意：现有配置无法解析（按空配置继续，写入时将覆盖）。")

    # 兼容旧对象形式读入；merge_provider_block 落盘时一律迁移成数组（每条带 id）
    configured = providers_to_map(existing.get("providers"))
    current = str(existing.get("provider") or "").strip()
    pid = (provider_hint or "").strip()
    if pid:
        if get_provider(pid) is None and pid not in configured:
            print(f"[init] 未知厂商 {pid}，按自定义 Provider 处理")
    else:
        # ↑↓ 单选菜单（真终端）；非终端自动退回编号输入
        default_pid = current or default_provider_id()
        preset_index = next((i for i, p in enumerate(PROVIDERS) if p.id == default_pid), 0)
        items: list[str] = []
        details: list[str] = []
        for preset in PROVIDERS:
            if preset.id in configured:
                state = "【已配置】" if preset.id != current else "【已配置 · 当前生效】"
            else:
                state = ""
            items.append(f"{preset.name}{state}")
            env_note = f" · 环境变量 {preset.env_key}" if preset.env_key else ""
            details.append(
                f"{preset.base_url or '自定义端点'} · {'、'.join(preset.models) or '模型 ID 自填'}{env_note}"
            )
        print()
        try:
            result = select_from_list("选择厂商", items, details, default=preset_index)
        except (EOFError, KeyboardInterrupt):
            print("\n[init] 已取消，未写入。")
            return 1
        if result is None:
            print("\n[init] 已取消，未写入。")
            return 1
        pid = PROVIDERS[result].id if isinstance(result, int) else _choose_provider(current, configured, result)

    preset = get_provider(pid)
    block = configured.get(pid) or {}

    if block and not provider_hint:
        # 已配置厂商分叉：直接用旧配置（验证一次，不改文件） or 重新配置（同一套新增流程）
        try:
            ans = input(f"「{pid}」已配置（{block.get('model') or '模型自填'} @ {block.get('base_url') or '?'}）。"
                        "直接使用旧配置？[y]是（验证后开始对话） / [n]重新配置：").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\n[init] 已取消，未改动。")
            return 1
        if ans in ("y", "yes", ""):
            old_base = str(block.get("base_url") or "").strip()
            old_key = str(block.get("api_key") or "").strip()
            if not old_key:
                preset_env = get_provider(pid)
                old_key = str(os.environ.get(preset_env.env_key) if preset_env and preset_env.env_key else "") \
                    or str(os.environ.get("agmind_API_KEY") or os.environ.get("OPENAI_API_KEY") or "").strip()
            if _verify_provider(pid, old_base, old_key) and str(block.get("model") or "").strip():
                # 验证通过且模型在：只把 provider 切过去，端点/Key/模型原样
                merged = dict(existing)
                merged["provider"] = pid
                written = save_user_config(merged, home)
                print(f"[init] 已写入 {written}（未改动「{pid}」的端点与 Key）")
                print(f"[init] 当前厂商：{pid} · {block.get('model')} @ {old_base}")
                others = [str(e.get("id")) for e in merged.get("providers", []) if isinstance(e, dict) and e.get("id") != pid]
                if others:
                    print(f"[init] 其他厂商配置：{'、'.join(sorted(others))}（/provider 可切换）")
                print("[init] 在项目目录运行 agmind 即可用该配置开始对话。")
                return 0
            # 验证未通过或缺默认模型：问是否转重新配置
            reason = "验证未通过" if str(block.get("model") or "").strip() else "缺默认模型"
            retry = input(f"「{pid}」旧配置{reason}。重新配置？[y]是 / [n]退出：").strip().lower()
            if retry not in ("y", "yes", ""):
                print("[init] 未改动，退出。")
                return 1
        # 重新配置：默认值为旧配置，回车沿用、输入新值即覆盖——与新增厂商同一流程
        print(f"[init] 重新配置「{pid}」：回车沿用旧值，输入新值即覆盖。")

    try:
        outcome = _wizard_collect_endpoint_and_model(pid, block)
    except (EOFError, KeyboardInterrupt):
        print("\n[init] 已取消，未写入。")
        return 1
    if outcome is None:
        return 1
    base, key, model = outcome

    merged = merge_provider_block(existing, pid, base, key, model)
    written = save_user_config(merged, home)
    print(f"[init] 已写入 {written}")
    print(f"[init] 当前厂商：{pid}（{preset.name if preset else '自定义'}）· {model} @ {base}")
    # merged["providers"] 是数组（每条带 id）；其他厂商保留提示按 id 列
    others = [str(e.get("id")) for e in merged.get("providers", []) if isinstance(e, dict) and e.get("id") != pid]
    if others:
        print(f"[init] 已保留其他厂商配置：{'、'.join(sorted(others))}（/provider 可切换）")
    if not key and not (os.environ.get("agmind_API_KEY") or os.environ.get("OPENAI_API_KEY")):
        print(f"[init] 注意：未配置 Key，运行前请设置环境变量（{_key_env_hint(pid)}），或重新运行 --init。")
    print("[init] 优先级：环境变量 > 工作区 config.json > 用户级；临时切换用 --provider / -m，会话内 /provider、/model。")
    return 0


def _load_user_config(home: Path | None = None) -> dict:
    """读用户级 config.json；缺失/损坏按空配置处理（与 --init 坏文件策略一致）。"""
    try:
        payload = json.loads(user_config_path(home).read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _provider_switch_interactive(cfg: Config, home: Path | None = None) -> int:
    """无参 /provider：交互式厂商切换（2026-12-13 真机反馈：要能像 --init 一样选）。

    菜单选厂商（↑↓，同 --init）→
    已配置：拉清单验证旧 Key 并选默认模型（坏 Key 给转现场重配出口，
    网络失败但有默认模型则直接沿用切换）；
    未配置：现场配置（端点/Key/模型，与 --init 同一套向导）。
    结果写用户级 config.json（保留其他厂商与顶层设置）并在本会话立即生效
    （cfg 已切换，调用方负责同步 llm）。返回 0 成功；1 取消/失败。
    """
    current = cfg.provider or ""
    ids: list[str] = [p.id for p in PROVIDERS]
    ids += [pid for pid in cfg.providers if get_provider(pid) is None]  # 已配置自定义厂商排预设后面
    items: list[str] = []
    details: list[str] = []
    for pid in ids:
        preset = get_provider(pid)
        block = cfg.providers.get(pid) or {}
        if pid == current:
            state = "【当前生效】"
        elif block:
            state = "【已配置】"
        elif preset and preset.env_key and os.environ.get(preset.env_key):
            state = "【环境变量】"
        else:
            state = ""
        base = str(block.get("base_url") or (preset.base_url if preset else "") or "自定义端点")
        models_txt = "、".join(preset.models) if preset and preset.models else str(block.get("model") or "模型自填")
        env_note = f" · 环境变量 {preset.env_key}" if preset and preset.env_key else ""
        items.append(f"{preset.name if preset else pid}{state}")
        details.append(f"{base} · {models_txt}{env_note}")
    print()
    try:
        result = select_from_list("选择厂商", items, details, default=ids.index(current) if current in ids else 0)
    except KeyboardInterrupt:
        print("\n[provider] 已取消，未改动。")
        return 1
    if result is None:
        print("\n[provider] 已取消，未改动。")
        return 1
    pid = ids[result] if isinstance(result, int) else str(result).strip()

    block = dict(cfg.providers.get(pid) or {})
    stored_key = str(block.get("api_key") or "").strip()
    base = key = model = ""
    need_wizard = not block
    if block:
        # 已配置：拉清单验证旧 Key → 选默认模型 → 切换
        base = str(block.get("base_url") or "").strip()
        env_name = _key_env_hint(pid)
        env_value = (os.environ.get(env_name) or os.environ.get("agmind_API_KEY")
                     or os.environ.get("OPENAI_API_KEY") or "").strip()
        key = stored_key or env_value  # 验证可兑环境变量；落盘只认 stored_key
        print(f"[provider] 正在连接 {base}/models 验证旧配置并拉取可用模型清单 …")
        models: list[str] = []
        try:
            models = fetch_models(base, key, timeout=10)
        except ProviderError as exc:
            if exc.code in (401, 403):
                print(f"[provider] 旧配置鉴权失败（HTTP {exc.code}）：Key 无效或无权限。")
            else:
                print(f"[provider] 拉取失败：{exc}")
                if str(block.get("model") or "").strip():
                    # 有默认模型：不卡死，直接沿用切换
                    print("[provider] 沿用已配置的默认模型切换（/model list 稍后可重拉）。")
                    model = str(block.get("model")).strip()
            if not model:
                ans = input("转现场重新配置？[y]是 / [n]取消：").strip().lower()
                if ans not in ("y", "yes", ""):
                    print("[provider] 已取消，未改动。")
                    return 1
                need_wizard = True
        else:
            if models:
                choices = list(dict.fromkeys(models))
                cur = str(block.get("model") or "")
                cursor = choices.index(cur) if cur in choices else 0
                sel = select_from_list("选择默认模型（该 Key 下可用）", choices, None,
                                       default=cursor, selected_suffix="（设为默认）", max_view=8)
                if sel is None:
                    print("\n[provider] 已取消，未改动。")
                    return 1
                model = choices[sel] if isinstance(sel, int) else str(sel)
            else:
                model = input(f"模型 ID [{str(block.get('model') or '必填')}]: ").strip() or str(block.get("model") or "")
                if not model:
                    print("[provider] 模型 ID 必填，已取消。")
                    return 1
    if need_wizard:
        # 未配置/转重配：与 --init 同一套向导（默认值取旧块，提示用 [provider] 前缀）
        try:
            outcome = _wizard_collect_endpoint_and_model(pid, block, tag="provider")
        except (EOFError, KeyboardInterrupt):
            print("\n[provider] 已取消，未改动。")
            return 1
        if outcome is None:
            return 1
        base, key, model = outcome
        stored_key = key  # 向导返回的 key 语义即落盘语义（空 = 走环境变量，不写文件）

    # 落盘用户级配置（保留其他厂商与顶层设置）；已配置路径不把环境变量值写进文件
    merged = merge_provider_block(_load_user_config(home), pid, base, stored_key, model)
    written = save_user_config(merged, home)
    cfg.providers[pid] = dict(providers_to_map(merged.get("providers"))[pid])
    display = cfg.select_provider(pid)
    print(f"[provider] 已写入 {written}")
    print(f"[provider] 已切换厂商：{display} · {cfg.model} @ {cfg.base_url}（本会话生效，用户级配置已保存）")
    return 0


def _register_transient_provider(
    cfg: Config,
    provider_id: str | None,
    base_url: str | None,
    model: str | None,
    api_key: str | None,
    compatibility: str | None = None,
) -> bool:
    """OpenClaw 式临时自定义厂商：id 不在预设/配置里但带了 base_url 时本进程登记一个块。

    不落盘（Config 内存对象）；--custom-provider-id + --custom-base-url 组合
    因此可直接用，与 OpenClaw 非交互命令同形。返回是否登记。
    """
    pid = (provider_id or "").strip()
    if not pid or get_provider(pid) is not None or pid in cfg.providers:
        return False
    if not (base_url or "").strip():
        return False
    cfg.providers[pid] = {
        "base_url": base_url.strip(),
        "model": (model or "").strip(),
        "api_key": (api_key or "").strip(),
    }
    if compatibility:
        cfg.providers[pid]["compatibility"] = compatibility
    return True


def _models_cache_path() -> Path:
    """模型清单缓存位置（用户级，跨项目共享）；测试可打桩。"""
    return default_cache_path()


def _age_text(seconds: float) -> str:
    if seconds < 90:
        return "刚刚"
    if seconds < 3600:
        return f"{int(seconds // 60)} 分钟前"
    if seconds < 86400:
        return f"{seconds / 3600:.1f} 小时前"
    return f"{seconds / 86400:.1f} 天前"


def _source_text(result) -> str:
    if result.source == "network":
        return "端点实时"
    if result.source == "cache":
        return f"本地缓存（{_age_text(result.age_seconds)}；--refresh 强拉）"
    return f"本地缓存（{_age_text(result.age_seconds)}；本次联网失败：{result.error}）"


def _host_of(url: str) -> str:
    rest = (url or "").split("//", 1)[-1]
    return rest.split("/", 1)[0] or url


def _is_local_endpoint(url: str) -> bool:
    return "localhost" in url or "127.0.0.1" in url


def _model_list_lines(cfg: Config, result, paint=None) -> tuple[list[str], list[str]]:
    """清单渲染：端点清单优先，预设建议补在后面并标注；当前模型带 ●。

    返回 (合并后的模型名, 展示行)；paint 用于给模型名上色（默认原样）。
    """
    merged, extras = merge_model_choices(result.models, provider_models(cfg.provider))
    paint = paint or (lambda name: name)
    lines: list[str] = []
    for i, name in enumerate(merged, 1):
        mark = " ●" if name == cfg.model else "  "
        suffix = "  （预设建议）" if name in extras else ""
        lines.append(f"  {i:>3}.{mark} {paint(name)}{suffix}")
    return merged, lines


def _key_status_note(cfg: Config) -> str:
    """Key 来源（不输出任何密钥片段）：文件/参数配置，或命中的环境变量名。"""
    if cfg.api_key:
        return "已配置（配置文件或 --api-key）"
    preset = get_provider(cfg.provider)
    names = [preset.env_key] if preset and preset.env_key else []
    names += ["agmind_API_KEY", "OPENAI_API_KEY"]
    hit = next((n for n in names if n and os.environ.get(n, "").strip()), "")
    if hit:
        return f"环境变量 {hit} 已检测到"
    if _is_local_endpoint(cfg.base_url):
        return "未配置（本地端点通常免 Key）"
    return "未配置（远端端点会鉴权失败）"


def _usage_cost_line(cfg: Config, usage: dict) -> str:
    """/cost 的计价行（v0.10.0）：有价目算估算，无价目给出配置指引。

    价目只认 config.model_meta（内置表刻意不收价格——时效性太强），
    模型元数据解析带来源标注在 /model status。
    """
    from . import modelmeta

    meta = modelmeta.resolve(cfg.model, getattr(cfg, "model_meta", None))
    if not modelmeta.has_price(meta):
        return "  费用     （未配置价目：config.model_meta 下加该模型的 cost_in/cost_out（美元/1M tokens）即可估算）"
    cost = modelmeta.estimate_cost(meta, usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0))
    return (
        f"  费用     ≈ ${cost:.4f}（估算·{meta.cost_in}/${meta.cost_out} 每 1M；"
        "缓存折扣未计入）"
    )


def _model_status_lines(cfg: Config, llm, cache_path: Path | None = None, probe: bool = True) -> list[str]:
    """/model status：当前模型链路一屏可见（厂商/端点/主备/分工/延迟/连通性/缓存）。

    probe=True 时强拉一次 GET /models 验连通（顺带刷新清单缓存）；离线也能看，
    只把失败原因写进连通性行。
    """
    from . import modelmeta

    path = _models_cache_path() if cache_path is None else cache_path
    preset = get_provider(cfg.provider)
    provider_txt = cfg.provider or "（未选择，走顶层字段）"
    if preset:
        provider_txt += f" · {preset.name}"
    lines = [theme.sgr(theme.BOLD, "模型状态"), ""]
    lines.append(f"  厂商     {provider_txt}")
    lines.append(f"  端点     {cfg.base_url} · 协议 {cfg.compatibility}")
    lines.append(f"  主模型   {theme.sgr(theme.CYAN, cfg.model)}")
    meta = getattr(cfg, "model_meta_resolved", None)
    if meta is None:
        meta = modelmeta.resolve(cfg.model, getattr(cfg, "model_meta", None))
    _SOURCE_LABEL = {
        "builtin": f"内置·{modelmeta.BUILTIN_VERIFIED}",
        "builtin-prefix": f"内置·族·{modelmeta.BUILTIN_VERIFIED}",
        "config": "配置覆盖",
        "config-prefix": "配置覆盖·族",
        "unknown": "未收录（窗口未知）",
    }
    bits = []
    if meta.context_window:
        bits.append(f"窗口 {meta.context_window:,}")
    if meta.max_output:
        bits.append(f"最大输出 {meta.max_output:,}")
    if meta.reasoning:
        bits.append("推理模型")
    if meta.vision:
        bits.append("多模态")
    if modelmeta.has_price(meta):
        bits.append(f"价目 ${meta.cost_in}/${meta.cost_out} 每 1M")
    meta_txt = " · ".join(bits) if bits else "—"
    lines.append(f"  元数据   {meta_txt}（{_SOURCE_LABEL.get(meta.source, meta.source)}；"
                 "config.model_meta 可声明/覆盖，含 cost_in/cost_out 后 /cost 可计价）")
    budget_src = "自动推导" if cfg.context_budget_auto else ("显式配置" if cfg.context_budget_explicit else "默认")
    lines.append(
        f"  预算     {cfg.context_budget_tokens:,} tokens（{budget_src}）· 保留最近 {cfg.keep_recent_tokens:,}"
    )
    lines.append(f"  Key      {_key_status_note(cfg)}")

    fallbacks = cfg.resolved_fallbacks()
    if fallbacks:
        for i, target in enumerate(fallbacks, 1):
            lines.append(f"  备用{i:<3}  {target['model']} @ {_host_of(target['base_url'])}")
    else:
        lines.append("  备用     （未配置）")

    summary = cfg.resolved_summary_model()
    lines.append("  摘要模型 " + (f"{summary['model']} @ {_host_of(summary['base_url'])}" if summary else "（未配置，压缩走规则摘要）"))
    review = cfg.resolved_review_model()
    lines.append("  审查模型 " + (f"{review['model']} @ {_host_of(review['base_url'])}" if review else "（未配置，review 子代理跟随主模型）"))

    latency = getattr(llm, "last_latency_ms", None)
    if latency is not None:
        lines.append(f"  最近调用 {latency:.0f} ms 首包 · {getattr(llm, 'last_model', '') or cfg.model}")
    else:
        lines.append("  最近调用 （本会话还没有调用）")
    last_error = getattr(llm, "last_error", "")
    if last_error:
        lines.append(f"  最近错误 {theme.sgr(theme.GREY, last_error[:120])}")

    if probe:
        started = time.perf_counter()
        try:
            result = fetch_models_cached(
                cfg.base_url, cfg.api_key, cache_path=path, refresh=True, timeout=8,
                compatibility=cfg.compatibility, fetch=fetch_models,
            )
            ms = (time.perf_counter() - started) * 1000
            lines.append(f"  连通性   {theme.sgr(theme.GREEN, '✓')} {len(result.models)} 个模型 · {ms:.0f} ms")
            if result.source == "cache-fallback":
                lines.append(f"           端点这次没通：{theme.sgr(theme.GREY, result.error[:120])}")
        except ProviderError as exc:
            lines.append(f"  连通性   {theme.sgr(theme.RED, '✗')} {exc}")

    cached = cached_models(path, cfg.base_url)
    if cached:
        lines.append(f"  清单缓存 {_age_text(cached[1])} · {len(cached[0])} 个模型（--refresh 强拉）")
    else:
        lines.append("  清单缓存 （无：首次 /model list 时落盘）")

    lines.append("")
    lines.append(theme.sgr(theme.GREY, "  /model list [--refresh] 看清单；/model <ID> 换模型；/provider 换厂商"))
    return lines


def _print_models(cfg: Config, refresh: bool = False, cache_path: Path | None = None) -> int:
    """--list-models：拉取当前端点模型清单后退出。

    默认优先本地缓存（24h 内），--refresh 强拉；网络失败退回旧缓存或预设建议。
    """
    path = _models_cache_path() if cache_path is None else cache_path
    try:
        result = fetch_models_cached(
            cfg.base_url, cfg.api_key, cache_path=path, refresh=refresh, timeout=20,
            compatibility=cfg.compatibility, fetch=fetch_models,
        )
    except ProviderError as exc:
        print(f"[models] 拉取失败：{exc}")
        preset = provider_models(cfg.provider)
        if preset:
            print(f"[models] 该厂商预设建议 {len(preset)} 个（未经端点验证）：")
            for i, name in enumerate(preset, 1):
                print(f"  {i:>3}  {name}")
            print("[models] 联网恢复后：agmind --list-models --refresh")
        return 1
    merged, lines = _model_list_lines(cfg, result)
    print(f"[models] {cfg.base_url} · {len(merged)} 个模型 · {_source_text(result)}")
    for line in lines:
        print(line)
    if not result.models:
        print("[models] 端点返回空列表")
    print("[models] 临时切换：agmind -m <ID>；会话内切换：/model <ID>")
    return 0


def _validate_config(cfg: Config) -> int:
    """--config 显式指定时：开对话前先验证配置有效性（第八轮真机反馈）。

    拉一次 GET /models：端点可达 + Key 有效顺带验证，模型清单回显。
    - 缺 Key（远端端点）：拒绝启动，给可行动修复指引（与 require_api_key 同语义）；
    - 401/403：Key 无效，拒绝启动；
    - 网络/超时等非鉴权失败：不阻塞启动（可能是有意离线/本地调试），警告后放行；
    返回 0 放行；1 拒绝启动。
    """
    local = "localhost" in cfg.base_url or "127.0.0.1" in cfg.base_url
    env_hint = _key_env_hint(cfg.provider or "")
    if not cfg.api_key and not local:
        print(f"[config] 验证失败：该配置没有 API Key（厂商：{cfg.provider or '顶层字段'}），拒绝以无效配置启动。")
        print(f"[config] 修复任选：设环境变量 {env_hint}；或 agmind --init 重配；或在配置文件对应块里填 api_key")
        return 1
    print(f"[config] 验证配置：{cfg.base_url}/models …")
    try:
        models = fetch_models(cfg.base_url, cfg.api_key, timeout=10, compatibility=cfg.compatibility)
    except ProviderError as exc:
        if exc.code in (401, 403):
            print(f"[config] 验证失败（HTTP {exc.code}）：Key 无效或无权限，拒绝以该配置启动。")
            print(f"[config] 修复：agmind --init 重配，或换 --config / --provider / 环境变量 {env_hint}")
            return 1
        print(f"[config] 端点暂不可达：{exc}")
        print("[config] 不阻塞启动（可能是有意离线/本地调试）；对话首调用仍会报错。")
        return 0
    note = "" if not models or cfg.model in models else "（不在端点清单里，建议先 /model <ID> 切换）"
    print(f"[config] 验证通过：{len(models)} 个模型可用 · 默认模型 {cfg.model}{note}")
    return 0


def make_session(cfg: Config, resume: str | None) -> Session:
    if resume:
        sid = latest(cfg.session_root) if resume == "latest" else resolve_session(cfg.session_root, resume)
        if not sid or not (cfg.session_root / sid).is_dir():
            raise SystemExit(f"找不到会话: {resume}")
        return Session(cfg.workspace, cfg.session_root, sid)
    return Session(cfg.workspace, cfg.session_root)


def resolve_session(root: Path, ref: str) -> str:
    """会话引用解析：完整 ID 原样返回；纯数字按 /sessions 列表序号解析。"""
    if ref.isdigit():
        rows = list_sessions(root, limit=50)
        idx = int(ref) - 1
        if 0 <= idx < len(rows):
            return rows[idx]["id"]
    return ref


def mode_text(cfg: Config) -> str:
    if cfg.read_only:
        return "只读/计划"
    return "自动批准" if cfg.auto_approve else "写入需确认"


def main(argv: list[str] | None = None) -> int:
    # Windows 控制台默认按本地代码页输出，统一成 UTF-8，避免中文乱码
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    args = build_parser().parse_args(argv)
    if args.init:
        return init_config(provider_hint=args.provider)
    # OpenClaw 迁移：不依赖工作区（用户级配置写入），与 --init 同位早退
    if args.import_openclaw is not None:
        from .openclaw import import_openclaw

        try:
            result, written = import_openclaw(args.import_openclaw or None)
        except (ValueError, FileNotFoundError) as exc:
            print(f"[import] {exc}")
            return 1
        print(f"[import] OpenClaw → {written}")
        for entry in result.providers:
            proto = entry.get("compatibility", "openai")
            print(f"  厂商 {entry['id']:<16} {entry['base_url']}  默认 {entry['model']}  协议 {proto}")
        if result.model_meta:
            print(f"  模型元数据 {len(result.model_meta)} 条 → config.model_meta（预算自适应随之生效）")
        if result.primary_provider:
            print(f"  默认模型 {result.primary_provider}/{result.primary_model}（provider/model 已设）")
        for warning in result.warnings:
            print(f"  注意 {warning}")
        print("[import] 完成。对话内可用 /model status 验证链路；本导入按 OpenClaw 公开文档实现，字段如有出入请反馈样例。")
        return 0
    workspace = Path(args.workspace).expanduser().resolve()
    if not workspace.is_dir():
        raise SystemExit(f"工作区不存在: {workspace}")

    cfg = Config.load(
        workspace,
        {
            "model": args.model,
            "base_url": args.base_url,
            "api_key": args.api_key,
            "provider": args.provider,
            "max_turns": args.max_turns,
            "auto_approve": True if args.yes else None,
            "read_only": True if args.plan else None,
            "allow_outside_workspace": True if args.outside else None,
            "stream": False if args.no_stream else None,
            "compatibility": args.compatibility,
            "plugin_paths": list(args.plugin) or None,
        },
        config_path=args.config,
    )

    # --provider 显式选择：切换厂商要压过顶层旧字段（临时选择优先级最高）
    if args.provider:
        _register_transient_provider(cfg, args.provider, args.base_url, args.model, args.api_key, args.compatibility)
        try:
            cfg.select_provider(args.provider)
        except ValueError as exc:
            raise SystemExit(f"[config] {exc}") from exc

    # --config 显式指定：开对话前先验证配置有效性（第八轮真机反馈：
    # 不然端点不通/Key 无效要到第一次对话才炸出来）；--list-models 本身就是验证，跳过
    if args.config and not args.list_models:
        if _validate_config(cfg) != 0:
            return 1

    # --list-models：只拉清单，不进 REPL、不建会话
    if args.list_models:
        return _print_models(cfg, refresh=args.refresh)
    if args.refresh:
        print("[models] 提示：--refresh 仅配合 --list-models 使用，本次忽略（会话内用 /model list --refresh）")

    # --plugin 指定的目录先验存在性：让用户立刻看到拼错的路径
    for path in cfg.plugin_paths:
        if not path.is_dir():
            raise SystemExit(f"插件目录不存在: {path}")

    # 会话运行器 + 重启循环：/fork go 可在同一进程内切入分叉会话，配置/状态不丢
    resume = args.resume
    while True:
        code, restart = _repl(cfg, args, resume)
        if restart:
            resume = restart
            continue
        return code


def _fallback_targets(cfg: Config) -> list[FallbackTarget]:
    """把 cfg.fallbacks 解析成 LLMClient 的备用目标列表（v0.6.8 主备模型）。"""
    return [
        FallbackTarget(
            base_url=t["base_url"],
            api_key=t["api_key"],
            model=t["model"],
            compatibility=t.get("compatibility") or "openai",
        )
        for t in cfg.resolved_fallbacks()
    ]


def _repl(cfg: Config, args, resume: str | None) -> tuple[int | None, str | None]:
    """跑一个会话的完整 REPL。返回 (退出码, 待恢复的新会话 ID)。"""
    session = make_session(cfg, resume)

    llm = LLMClient(
        base_url=cfg.base_url,
        api_key=cfg.require_api_key(),
        model=cfg.model,
        temperature=cfg.temperature,
        timeout=cfg.timeout,
        compatibility=cfg.compatibility,
    )

    theme.enable_vt()
    color = not args.no_color and theme.supports_color()
    console = Console(color=color)
    approver = Approver(auto=cfg.auto_approve, console=console)
    llm.fallbacks = _fallback_targets(cfg)
    if cfg.fallbacks:
        names = "、".join(t.label for t in llm.fallbacks) or "（无有效备用）"
        console.hook_hint(f"[fallback] 已启用主备模型，备用：{names}")
    llm.on_fallback = lambda frm, to, reason: console.hook_hint(
        f"[fallback] 主模型 {frm} 调用失败（{reason}），切换备用 {to}"
    )
    loop = AgentLoop(cfg, llm, session, approver, console)
    session_log = memory.SessionLog(cfg.workspace, session.id)
    memory.prune_logs(cfg.workspace)  # 过期每日日志清理（遗忘机制，静默执行）

    def _next_turn_no() -> int:
        """下一个对话轮次号：messages 里已有 user 条数 + 1（resume 后也能续上）。"""
        return sum(1 for m in loop.messages if m.get("role") == "user") + 1

    interrupted: list[str] = []  # 最近一次被 Ctrl-C 中断的轮次 prompt（/retry 重跑用）

    def run_turn(text: str) -> None:
        before = dict(session.usage)
        turn_before = session.turn
        msg_before = len(loop.messages)
        # 对话轮次快照：本轮开始前存一份，供 /rewind 回退
        session.save_turn_snapshot(loop.messages, _next_turn_no(), text)
        started = time.time()
        try:
            loop.run(text)
        except KeyboardInterrupt:
            console.info("\n[已中断当前轮次]")
        except InterruptedTurn as exc:
            # 中断续跑（v0.6.8）：loop 已回滚到轮前，/retry 可整轮重跑
            interrupted.clear()
            interrupted.append(exc.prompt)
            console.info("\n[已中断当前轮次] 已回滚到轮前状态；输入 /retry 重跑这一轮")
        console.text_end()
        console.footer(
            time.time() - started,
            session.usage["total_tokens"] - before.get("total_tokens", 0),
            session.turn - turn_before,
        )
        # 每轮结束立即把动作迫盘到每日日志：强杀/断电最多丢当前轮
        try:
            session_log.log_turn(loop.messages[msg_before:])
        except OSError as exc:
            console.error(f"[会话日志写入失败] {exc}")

    def handle_command(line: str):
        """返回 "quit" 表示退出；其余情况返回 True（已处理）。"""
        head, _, rest = line.partition(" ")
        command = commands.find(head)
        if command is None:
            # 内置命令没有 → 查文件命令（工作区 + 插件）
            from . import plugins as plugins_mod

            for file_command in plugins_mod.merged_file_commands(cfg.workspace, loop.plugins):
                if head == file_command.name:
                    run_turn(filecommands.expand_template(file_command, rest.strip()))
                    return True
            console.info(theme.sgr(theme.YELLOW, f"未知命令 {head}，输入 /help 查看全部"))
            return True

        if command.name == "/exit":
            return "quit"

        if command.name == "/sessions":
            rows = list_sessions(cfg.session_root)
            if not rows:
                console.info("（暂无历史会话）")
                return True
            lines = [theme.sgr(theme.BOLD, f"共 {len(rows)} 个会话（新→旧）"), ""]
            for i, row in enumerate(rows, 1):
                mark = theme.sgr(theme.CYAN, f"{i:>3}")
                summary = row["summary"] or theme.sgr(theme.GREY, "（无消息）")
                lines.append(f"  {mark}  {theme.sgr(theme.GREY, row['mtime'])}  {theme.sgr(theme.GREY, row['id'])}")
                lines.append(f"        {summary}")
            lines.append("")
            lines.append(theme.sgr(theme.GREY, "  切换：/switch <序号或ID>（聊天框直接 --resume <ID> 同效）；分叉：/fork <序号或ID> [go]"))
            console.info("\n".join(lines))
            return True

        if command.name == "/fork":
            parts = rest.strip().split()
            if not parts:
                console.info(theme.sgr(theme.YELLOW, "用法：/fork <序号或ID> [go]（用 /sessions 查看列表；go 分叉后立即转入）"))
                return True
            ref = parts[0]
            go = len(parts) > 1 and parts[1].lower() in ("go", "switch")
            try:
                sid = resolve_session(cfg.session_root, ref)
                new_id = fork_session(cfg.session_root, sid)
                console.info(f"已分叉会话 {sid} → {new_id}")
                console.info(theme.sgr(theme.GREY, f"  下次启动：agmind --resume {new_id}"))
                if go:
                    return "restart", new_id  # 上层重启 REPL 进新会话
            except FileNotFoundError:
                console.info(theme.sgr(theme.YELLOW, f"找不到会话: {ref}"))
            return True

        if command.name == "/switch":
            ref = rest.strip()
            if not ref:
                console.info(theme.sgr(theme.YELLOW, "用法：/switch <序号或ID>（用 /sessions 查看列表）"))
                return True
            try:
                sid = resolve_session(cfg.session_root, ref)
            except FileNotFoundError:
                console.info(theme.sgr(theme.YELLOW, f"找不到会话: {ref}"))
                return True
            log_session_end()
            console.info(theme.sgr(theme.GREY, f"\n—— 切换到会话 {sid} ——\n"))
            return ("restart", sid)

        if command.name == "/help":
            base = commands.help_text(console.width)
            from . import plugins as plugins_mod

            extra = plugins_mod.merged_file_commands(cfg.workspace, loop.plugins)
            if extra:
                lines = [base, "", theme.sgr(theme.BOLD, "文件命令（.agmind/commands/ 与插件）"), ""]
                for fc in extra:
                    lines.append("  " + theme.sgr(theme.CYAN, fc.name) + "  " + theme.sgr(theme.GREY, fc.description))
                console.info("\n".join(lines))
            else:
                console.info(base)
            return True

        if command.name == "/clear":
            loop.messages = [{"role": "system", "content": loop.build_system_prompt()}]
            session.save_messages(loop.messages)
            console.info("上下文已清空，开始新话题。")
            return True

        if command.name == "/compact":
            loop.messages, info = context.compact(loop.messages, cfg.keep_recent_tokens)
            if info.get("compacted"):
                console.info(
                    f"已压缩：{info['before_tokens']} → {info['after_tokens']} tokens，"
                    f"移除 {info['dropped_messages']} 条消息"
                )
            else:
                console.info("当前消息太少，不需要压缩。")
            session.save_messages(loop.messages)
            return True

        if command.name == "/undo":
            console.info(session.undo_last())
            return True

        if command.name == "/changes":
            records = session.list_checkpoints()
            if not records:
                console.info("（本会话还没有写操作，无可回滚内容）")
                return True
            lines = [theme.sgr(theme.BOLD, f"本会话共 {len(records)} 次写操作（时间 → 序）："), ""]
            for r in records:
                mark = "覆盖" if r["existed"] else "新建"
                lines.append(f"  {theme.sgr(theme.GREY, r['mtime'])}  #{r['seq']:<3d} {theme.sgr(theme.CYAN, r['path'])}  {theme.sgr(theme.GREY, mark)}")
            lines.append("")
            lines.append(theme.sgr(theme.GREY, "  回滚最新一次写：/undo；撤销整轮对话（含文件）：/rewind；面板实时反映剩余写操作"))
            console.info("\n".join(lines))
            return True

        if command.name == "/tree":
            rows = session.list_turns()
            if not rows:
                console.info("（还没有对话轮次快照：每轮对话开始时会自动存一份）")
                return True
            lines = [theme.sgr(theme.BOLD, "对话轮次节点（可回退点）："), ""]
            for r in rows:
                mark = theme.sgr(theme.CYAN, "#%-3d" % r["turn"])
                writes = theme.sgr(theme.YELLOW, f"✍ {r['writes']}") if r["writes"] else ""
                latest = theme.sgr(theme.YELLOW, " ◀ 撤销一步到此") if r["turn"] == rows[-1]["turn"] else ""
                lines.append(
                    f"  {theme.sgr(theme.GREY, r['mtime'])}  {mark}  {r['preview'] or theme.sgr(theme.GREY, '（空）')}"
                    f"  {writes}"
                    f"  {latest}"
                )
            lines.append("")
            lines.append(theme.sgr(theme.GREY, "  撤销一步：/rewind；回退到指定轮：/rewind <序号>（默认连文件回滚；chat 只回对话）"))
            console.info("\n".join(lines))
            return True

        if command.name == "/rewind":
            parts = rest.strip().split()
            # 参数序：/rewind [序号] [chat]，序号缺省 = 撤销最近一轮
            all_rows = session.list_turns()
            chat_only = "chat" in (p.lower() for p in parts)
            nums = [p for p in parts if p.isdigit()]
            if nums:
                turn_no = int(nums[0])
            elif parts and not chat_only:
                console.info(theme.sgr(theme.YELLOW, "用法：/rewind [序号] [chat]（缺省撤销最近一轮；序号用 /tree 查看；默认连文件回滚）"))
                return True
            else:
                if not all_rows:
                    console.info(theme.sgr(theme.YELLOW, "还没有可回退的对话轮次（用 /tree 查看）"))
                    return True
                turn_no = all_rows[-1]["turn"]
            # 默认连文件一起回滚；chat = 只回对话不动文件
            with_files = not chat_only
            if with_files:
                snap_rows = [r for r in all_rows if r["turn"] == turn_no]
                writes = sum(r["writes"] for r in all_rows if r["turn"] >= turn_no)
                preview = snap_rows[0]["preview"] if snap_rows else ""
                console.info(theme.sgr(theme.YELLOW, f"将回到第 {turn_no} 轮（\"{preview}\"）开始前，并回滚之后 {writes} 次写操作。"))
                confirm = input("确认回滚文件？[y]是 / [n]否：").strip().lower()
                if confirm not in ("y", "yes", ""):
                    console.info("已取消。")
                    return True
            outcome = session.rewind(turn_no, with_files)
            if not outcome["ok"]:
                console.info(theme.sgr(theme.YELLOW, outcome["message"]))
                return True
            loop.messages = outcome["messages"]
            console.info(f"{outcome['message']}")
            for item in outcome["rolled"][:10]:
                console.info(theme.sgr(theme.GREY, f"  {item['action']} {Path(item['path']).name}"))
            if len(outcome["rolled"]) > 10:
                console.info(theme.sgr(theme.GREY, f"  …共 {len(outcome['rolled'])} 条"))
            # 给模型注入回退说明（user 角色承载，兼容所有后端）：模型看到后不会重走被撤销的老路
            files = [f"{item['action']}:{Path(item['path']).name}" for item in outcome["rolled"]]
            notice = (
                "[系统通知] 用户已回退对话到更早的节点"
                + (f"，并回滚了 {len(outcome['rolled'])} 次文件修改（{'；'.join(files[:6])}）。"
                   "刚才那轮的做法已被否定。请换一个思路，不要重复刚被撤销的方案；涉及文件改动时先重新读取当前内容。"
                   if with_files and files else
                   "（文件未回滚，磁盘保持现状）。刚才那轮回答已被移除，如需继续涉及那些文件，请先重新读取确认现状。")
            )
            loop.messages.append({"role": "user", "content": notice})
            session.save_messages(loop.messages)
            console.info(theme.sgr(theme.GREY, "  （已向模型注入回退说明，下一轮不会重走老路）"))
            return True

        if command.name == "/cost":
            cache = session.usage.get("cache_hit_tokens", 0)
            cache_note = f"  缓存命中={cache}" if cache else ""
            console.info(
                f"prompt={session.usage['prompt_tokens']}  "
                f"completion={session.usage['completion_tokens']}  "
                f"total={session.usage['total_tokens']}{cache_note}  轮次={session.turn}"
            )
            console.info(theme.sgr(theme.GREY, _usage_cost_line(cfg, session.usage)))
            return True

        if command.name == "/todo":
            console.info(tools.todo_read(loop.tool_ctx).content)
            return True

        if command.name == "/config":
            files = " + ".join(str(p) for p in cfg.config_files) if cfg.config_files else "（未找到配置文件，使用内置默认值）"
            provider_line = cfg.provider or "（未选择，走顶层字段）"
            console.info(
                f"model      {cfg.model}\n"
                f"base_url   {cfg.base_url}\n"
                f"provider   {provider_line}\n"
                f"protocol   {cfg.compatibility}\n"
                f"config     {files}\n"
                f"workspace  {cfg.workspace}\n"
                f"shell      {cfg.effective_shell}\n"
                f"max_turns  {cfg.max_turns}\n"
                f"mode       {mode_text(cfg)}\n"
                f"context    budget={cfg.context_budget_tokens}" + ("（自动推导）" if cfg.context_budget_auto else "") + f"  keep_recent={cfg.keep_recent_tokens}"
            )
            return True

        if command.name == "/model":
            parts = rest.strip().split()
            name = parts[0] if parts else ""
            if name.lower() in ("list", "-l", "ls"):
                # 拉取模型清单：默认走缓存（24h 内），--refresh 强拉端点
                refresh = any(p.lower() in ("--refresh", "refresh", "-r") for p in parts[1:])
                try:
                    result = fetch_models_cached(
                        cfg.base_url, cfg.api_key, cache_path=_models_cache_path(),
                        refresh=refresh, timeout=20, compatibility=cfg.compatibility, fetch=fetch_models,
                    )
                except ProviderError as exc:
                    console.info(theme.sgr(theme.YELLOW, f"[models] 拉取失败：{exc}"))
                    preset = provider_models(cfg.provider)
                    if preset:
                        console.info(theme.sgr(theme.GREY, f"  该厂商预设建议：{'、'.join(preset)}"))
                        console.info(theme.sgr(theme.GREY, "  （未经端点验证；联网恢复后 /model list --refresh）"))
                    return True
                merged, rows = _model_list_lines(
                    cfg, result, paint=lambda item: theme.sgr(theme.CYAN, item)
                )
                lines = [theme.sgr(theme.BOLD, f"端点模型（{len(merged)} 个）：{cfg.base_url}")]
                lines.append(theme.sgr(theme.GREY, f"  来源：{_source_text(result)}"))
                lines.extend(rows)
                if not result.models:
                    lines.append(theme.sgr(theme.GREY, "  （端点返回空列表）"))
                lines.append("")
                lines.append(theme.sgr(theme.GREY, "  切换：/model <ID>（本会话）；agmind -m <ID>（启动临时）；/model status 看链路"))
                console.info("\n".join(lines))
                return True
            if name.lower() in ("status", "st"):
                console.info("\n".join(_model_status_lines(cfg, llm)))
                return True
            if not name:
                provider_tag = f"  ·  {cfg.provider}" if cfg.provider else ""
                console.info(f"当前模型：{cfg.model}  @ {cfg.base_url}{provider_tag}")
                console.info(theme.sgr(theme.GREY, "  /model status 看完整链路；/model list 拉取端点模型清单；/model <ID> 切换；/provider 切换厂商"))
                return True
            cfg.model = name
            llm.model = name
            cfg.apply_model_meta()  # 切换模型 → 预算按新模型元数据重推（显式配置时不动）
            console.info(f"模型已切换为 {name}（本会话生效；备用模型不变）")
            return True

        if command.name == "/provider":
            arg = rest.strip().lower()
            if not arg:
                # 2026-12-13 真机反馈：无参不再只列清单——进交互菜单，
                # 未配置现场配置后直接用，已配置选完默认模型即切换（Esc 取消）
                if _provider_switch_interactive(cfg) == 0:
                    llm.base_url = cfg.base_url.rstrip("/")
                    llm.api_key = cfg.api_key
                    llm.model = cfg.model
                    llm.fallbacks = _fallback_targets(cfg)  # 厂商变了，备用重新解析
                    cfg.apply_model_meta()  # 厂商切换带默认模型，预算同步重推
                return True
            try:
                display = cfg.select_provider(arg)
            except ValueError as exc:
                console.info(theme.sgr(theme.YELLOW, f"[provider] {exc}"))
                return True
            llm.base_url = cfg.base_url.rstrip("/")
            llm.api_key = cfg.api_key
            llm.model = cfg.model
            cfg.apply_model_meta()  # 厂商切换带默认模型，预算同步重推
            llm.fallbacks = _fallback_targets(cfg)  # 厂商变了，备用重新解析
            key_hint = ""
            if not cfg.api_key and "localhost" not in cfg.base_url and "127.0.0.1" not in cfg.base_url:
                key_hint = "\n" + theme.sgr(theme.YELLOW, "  该厂商暂无 Key：agmind --init 配置或设环境变量，否则调用会鉴权失败")
            console.info(f"已切换厂商：{display}\n  {cfg.model}  @  {cfg.base_url}（本会话生效）{key_hint}")
            return True

        if command.name == "/plan":
            cfg.read_only = not cfg.read_only
            loop.policy.read_only = cfg.read_only
            console.info(f"只读/计划模式：{'开' if cfg.read_only else '关'}")
            return True

        if command.name == "/auto":
            cfg.auto_approve = not cfg.auto_approve
            approver.auto = cfg.auto_approve
            loop.policy.auto_approve = cfg.auto_approve
            console.info(f"自动批准：{'开' if cfg.auto_approve else '关'}（高风险命令始终逐次确认）")
            return True

        if command.name == "/think":
            arg = rest.strip().lower()
            if arg in ("on", "1", "true"):
                console.set_think_verbose(True)
            elif arg in ("off", "0", "false"):
                console.set_think_verbose(False)
            else:
                console.set_think_verbose(not console.think_verbose)
            console.info(
                "思考链：" + ("直接显示（浅灰，默认）" if console.think_verbose else "静默（只收摘要行）")
            )
            return True

        if command.name == "/retry":
            if not interrupted:
                console.info("没有可重跑的中断轮次")
                return True
            text = interrupted.pop()
            console.info(f"[retry] 重跑被中断的轮次：{' '.join(text.split())[:60]}")
            run_turn(text)
            return True

        if command.name == "/memory":
            parts = rest.strip().split(None, 1)
            if parts and parts[0] == "forget":
                console.info(memory.forget_memory(cfg.workspace, parts[1] if len(parts) > 1 else ""))
                return True
            if parts and parts[0] == "dedupe":
                deduped, evicted = memory.prune_memory(cfg.workspace)
                logs = memory.prune_logs(cfg.workspace)
                console.info(f"归并去重 {deduped} 条，淘汰最老 {evicted} 条，过期日志清理 {logs} 个文件")
                return True
            console.info(memory.load_prompt_section(cfg.workspace) or "（记忆为空：模型会经 memory_append 积累，也可以直接编辑 MEMORY.md）")
            return True

        if command.name == "/skill":
            from . import skills as skills_mod

            parts = rest.strip().split(None, 1)
            if not parts:
                loaded = skills_mod.load_skills(cfg.workspace)
                names = "、".join(s.name for s in loaded) if loaded else "（无技能）"
                console.info(theme.sgr(theme.YELLOW, f"用法：/skill <名字> [任务]。可用技能：{names}"))
                return True
            name, task = parts[0], (parts[1] if len(parts) > 1 else "")
            skill = skills_mod.find_skill(skills_mod.load_skills(cfg.workspace), name)
            if skill is None:
                console.info(theme.sgr(theme.YELLOW, f"没有技能「{name}」，用 /skills 查看全部"))
                return True
            run_turn(skills_mod.build_skill_prompt(skill.name, task))
            return True

        if command.name == "/skills":
            from . import skills as skills_mod

            loaded = skills_mod.load_skills(cfg.workspace)
            if not loaded:
                console.info("（无技能：在 .agmind/skills/<名字>/SKILL.md 放方法论即可，frontmatter 写 name + description）")
                return True
            lines = [theme.sgr(theme.BOLD, f"可用技能（{len(loaded)}）")]
            for skill in loaded:
                tag = theme.sgr(theme.GREY, f"（{skill.origin}）") if skill.origin != "工作区" else ""
                desc = theme.sgr(theme.GREY, f"：{skill.description}") if skill.description else ""
                lines.append(f"  {theme.sgr(theme.CYAN, skill.name)}{tag}{desc}")
            lines.append("")
            lines.append(theme.sgr(theme.GREY, "  模型会按描述自动用 skill_read 加载；索引已注入系统提示，正文不占上下文。"))
            lines.append(theme.sgr(theme.GREY, "  （内置）= 随包兑底；（用户级）= ~/.agmind/skills/，跨项目；（插件）= 插件提供。工作区同名可覆盖。"))
            console.info("\n".join(lines))
            return True

        if command.name == "/mcp":
            from . import mcp as mcp_mod

            parts = rest.strip().split(None, 1)
            if not parts:
                # 列表：连接上的带能力计数，没连上的带失败原因
                if loop.mcp is None:
                    if not getattr(cfg, "mcp_enabled", True):
                        console.info(theme.sgr(theme.YELLOW, "MCP 已在配置中禁用（mcp_enabled=false）"))
                    else:
                        console.info("（未配置 MCP 服务器：在 .agmind/settings.json 写 mcp_servers，或 /skill mcp-setup 引导接入）")
                    return True
                rows = loop.mcp.status()
                if not rows:
                    console.info("（未配置 MCP 服务器：在 .agmind/settings.json 写 mcp_servers，或 /skill mcp-setup 引导接入）")
                    return True
                lines = [theme.sgr(theme.BOLD, f"MCP 服务器（{len(rows)}）"), ""]
                for row in rows:
                    if row["connected"]:
                        parts_detail = []
                        if row["tools"]:
                            parts_detail.append(f"{row['tools']} 工具")
                        if row["prompts"]:
                            parts_detail.append(f"{row['prompts']} 提示词")
                        if row["resources"]:
                            parts_detail.append(f"{row['resources']} 资源")
                        detail = "，".join(parts_detail) or "无工具"
                        mark = theme.sgr(theme.GREEN, "●")
                        lines.append(f"  {mark} {theme.sgr(theme.CYAN, row['name'])}（{row['transport']}）{theme.sgr(theme.GREY, detail)}")
                    else:
                        reason = theme.sgr(theme.GREY, f"：{row['reason']}") if row["reason"] else ""
                        lines.append(f"  {theme.sgr(theme.RED, '○')} {theme.sgr(theme.CYAN, row['name'])}（{row['transport']}，启动失败）{reason}")
                lines.append("")
                lines.append(theme.sgr(theme.GREY, "  指定使用：/mcp <服务器> [任务]；配置在 .agmind/settings.json，/skill mcp-setup 可引导接入。"))
                console.info("\n".join(lines))
                return True
            name, task = parts[0], (parts[1] if len(parts) > 1 else "")
            if loop.mcp is None:
                console.info(theme.sgr(theme.YELLOW, "本会话未接入 MCP（未配置服务器或已禁用），用 /mcp 查看详情"))
                return True
            client = loop.mcp.clients.get(name)
            if client is None:
                reason = next((f[f.index(":") + 2:] for f in loop.mcp.start_failures if f.startswith(name + ":")), "")
                console.info(theme.sgr(theme.YELLOW, f"没有连接上的 MCP 服务器「{name}」{('：' + reason) if reason else ''}，用 /mcp 查看全部"))
                return True
            qualified = [t.qualified for t in client.tools] + [r.qualified for r in client.resources]
            run_turn(mcp_mod.build_mcp_prompt(name, qualified, task))
            return True

        console.info(theme.sgr(theme.YELLOW, f"{head} 未实现"))
        return True

    def log_session_end() -> None:
        """会话退出收尾：给增量日志补结果与用量（日志块在每轮已落盘）+ 关 MCP。"""
        try:
            loop.close()  # MCP 子进程随会话终止
        except Exception:  # noqa: BLE001 - 收尾失败不挡退出
            pass
        if len([m for m in loop.messages if m.get("role") == "user"]) == 0:
            return  # 本会话没真正聊过，不写日志占文件
        try:
            session_log.close(loop.messages, session.usage)
        except OSError as exc:
            console.error(f"[会话日志写入失败] {exc}")

    if args.prompt:
        try:
            run_turn(args.prompt)
        except KeyboardInterrupt:
            return 130, None
        finally:
            log_session_end()
        return 0, None

    console.banner(
        version=VERSION,
        workspace=str(cfg.workspace),
        model=cfg.model,
        base_url=cfg.base_url,
        session_id=session.id,
        mode=mode_text(cfg),
    )
    # 上次其它会话在 24h 内动过：提示能接上，接不接由用户决定
    last = recent_other(cfg.session_root, exclude=session.id)
    if last:
        console.info(
            theme.sgr(theme.GREY,
                      f"上次会话 {last['mtime']}（{last['id']}）未收尾？聊天框输入 --resume {last['id']} 接上（确认后切换）；或退出后 agmind --resume {last['id']} 直接恢复")
        )

    editor = LineEditor(commands.SlashCompleter(cfg.workspace))

    def _on_editor_write(text: str) -> None:
        # 有界擦除后按键路径不再波及状态栏；只有 Ctrl-L 全屏清除需要补绘
        # （每键重绘会在部分终端面板产生叠印残影，真机 2026-12-16）
        if "\x1b[2J" in text:
            console.status_bar_touch()

    editor.write_hook = _on_editor_write

    # 退出时恢复全屏滚动区（状态栏用的 DECSTBM）；atexit 兜住所有 return 路径
    import atexit

    atexit.register(console.status_bar_off)

    while True:
        # 固定底部状态栏（v0.6.12）：模式提示 + 工作区路径固定在窗口最后一行，
        # 对话与思考计时都显示在它上方；每轮刷新顺带处理终端尺寸变化
        console.status_bar(
            f"{mode_text(cfg)} · 回车发送 · Ctrl+回车换行 · Tab 补全 · Ctrl-D 退出",
            str(cfg.workspace),
        )
        try:
            line = editor.read()
        except KeyboardInterrupt:
            console.info("\n再见。")  # 先在输入框原位收尾，再抹状态栏（光标不跳）
            console.status_bar_off()
            log_session_end()
            return 0, None
        if line is None:
            console.info("\n再见。")
            console.status_bar_off()
            log_session_end()
            return 0, None
        if line == "":
            # 空回车/中断：没有新输出，下一轮输入框原地重绘，别往下漂移
            editor.skip_leading_newline = True
            continue

        text = line.strip()
        if not text:
            editor.skip_leading_newline = True  # 无新输出，输入框原地重绘
            continue

        # 把误敲进聊天框的启动参数就地消化（本地切换会话），不发给模型瞎忙。
        # 与 CLI 启动参数 --resume 不同：这里是聊天框里的"猜测意图"，先二次确认。
        intercepted = commands.parse_cli_style_input(text)
        if intercepted is not None:
            _, ref = intercepted
            try:
                sid = latest(cfg.session_root) if ref == "latest" else resolve_session(cfg.session_root, ref)
                if not sid or not (cfg.session_root / sid).is_dir():
                    raise FileNotFoundError(ref)
            except FileNotFoundError:
                console.info(theme.sgr(theme.YELLOW, f"找不到会话: {ref}（用 /sessions 查看列表）"))
                continue
            # 二次确认（防误触手滑：切换会收尾当前会话）
            summary = next((row["summary"] for row in list_sessions(cfg.session_root) if row["id"] == sid), "")
            show = f"（{summary}）" if summary else ""
            console.info(theme.sgr(theme.GREY, f"将接上会话 {sid}{show}，当前会话会被收尾。"))
            confirm = input("确认切换？[y]是 / [n]否：").strip().lower()
            if confirm not in ("y", "yes", ""):
                console.info("已取消，继续当前会话。")
                continue
            log_session_end()
            console.info(theme.sgr(theme.GREY, f"\n—— 接上会话 {sid} ——\n"))
            return None, sid

        if text.startswith("/"):
            outcome = handle_command(text)
            if outcome == "quit":
                console.status_bar_off()
                log_session_end()
                return 0, None
            if isinstance(outcome, tuple) and outcome[0] == "restart":
                # /fork go：收尾当前会话，同一进程转入分叉会话
                log_session_end()
                console.info(theme.sgr(theme.GREY, f"\n—— 切换到会话 {outcome[1]} ——\n"))
                return None, outcome[1]
            continue

        try:
            run_turn(text)
        except KeyboardInterrupt:
            console.info("\n[已中断当前轮次]")


def entrypoint() -> None:
    sys.exit(main())
