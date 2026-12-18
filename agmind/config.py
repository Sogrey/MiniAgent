"""配置加载：默认值 → 用户级 config → 工作区 config → 环境变量 → 命令行。

查找与合并顺序（优先级从低到高）：
1) 用户级 ``~/.agmind/config.json``：跨项目共享，全局安装后在任意目录可启动
   （兼容旧版写法 ``~/.mini-agent/`` 与 ``~/.miniagent/``，只读回退，v0.8.0 改名遗产）；
2) 工作区 ``config.json``：项目配置，按字段覆盖用户级；
3) 工作区旧位置 ``.agent/config.json``：仅在用户级与根目录都没有配置时回退（v0.2.0 前格式）；
4) 环境变量（agmind_* 等）最高，便于 CI / 临时切换；
5) 命令行参数。

按字段合并不是整份替换：项目里只写 model 也能继承用户级的 base_url / api_key。
``--config`` 显式指定时只用该文件、不叠加用户级——显式路径必须所见即所得。
密钥可以完全不入文件，放环境变量即可。

设计原则：零第三方依赖，只用标准库，保证 clone 下来就能跑。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from .providers import get_provider, providers_to_map, resolve_provider_defaults

CONFIG_REL = Path("config.json")
CONFIG_LEGACY = Path(".agent/config.json")
# 用户级：与用户级技能同根（~/.agmind/），避免两个近义目录并存；
# 旧目录（~/.mini-agent/、~/.miniagent/）v0.8.0 改名前的位置，只读回退
USER_CONFIG = Path(".agmind/config.json")
USER_CONFIG_ALT = Path(".miniagent/config.json")  # 早期文档写法，只读兼容
USER_CONFIG_OLD = Path(".mini-agent/config.json")  # v0.7.x 及之前的主位置，改名后只读回退


def _merge_websearch(base: dict, new: dict) -> None:
    """websearch 块按子键合并：data.update 是整块顶掉，会把用户级的引擎配置
    顶没——先归并进 new，update 后自然生效（工作区键胜，用户级打底）。"""
    if isinstance(base.get("websearch"), dict) and isinstance(new.get("websearch"), dict):
        new["websearch"] = {**base["websearch"], **new["websearch"]}


def _absorb(data: dict, path: Path, files: list[Path]) -> None:
    """读一份配置并入 data：websearch 子键合并 + 整体字段覆盖 + 登记 files。"""
    new = _read_config(path)
    _merge_websearch(data, new)
    data.update(new)
    files.append(path)


def user_config_paths(home: Path | None = None) -> list[Path]:
    """用户级配置候选（首选在前）。home 可注入，便于测试隔离。

    ~/.agmind/config.json 为 v0.8.0 起的正统位置；.miniagent（早期文档）
    与 .mini-agent（v0.7.x 前主位置）只读回退，用户没迁数据也不断档。
    """
    base = Path(home).expanduser() if home is not None else Path.home()
    return [base / USER_CONFIG, base / USER_CONFIG_ALT, base / USER_CONFIG_OLD]


def user_config_path(home: Path | None = None) -> Path:
    """用户级配置的写入位置（--init 用）。"""
    return user_config_paths(home)[0]


def _read_config(path: Path) -> dict:
    """读一份 JSON 配置；坏文件给出可定位的报错，不静默吞掉。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"配置文件解析失败 {path}: {exc}") from exc
    except OSError as exc:
        raise SystemExit(f"配置文件读取失败 {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise SystemExit(f"配置文件格式错误（应为 JSON 对象）: {path}")
    return data


def save_user_config(data: dict, home: Path | None = None) -> Path:
    """写用户级配置（--init 用）：自动建目录，POSIX 下收敛为 0600。"""
    path = user_config_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {k: v for k, v in data.items() if v not in ("", None)}
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    path.write_text(text, encoding="utf-8")
    try:
        path.chmod(0o600)  # POSIX 上限制他人可读；Windows 无此概念，忽略失败
    except OSError:
        pass
    return path


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


@dataclass
class Config:
    # 模型接入（任何 OpenAI 兼容端点：天翼 MaaS / DeepSeek / Qwen / Ollama / vLLM）
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4o-mini"
    api_key: str = ""
    # 端点协议（v0.6.14）：openai = /chat/completions + Bearer；anthropic = Messages API
    # （/messages + x-api-key）。厂商块/预设可声明 compatibility，顶层显式字段优先
    compatibility: str = "openai"
    # 厂商预留（v0.6.6）：provider = 当前生效的厂商 id；providers = 多厂商配置块
    provider: str = ""
    providers: dict = field(default_factory=dict)
    # 主备模型（v0.6.8）：主模型限流/故障/超额时按序降级；条目 = 字符串（同厂商另一模型）
    # 或 {"provider": "deepseek", "model": "deepseek-chat"}（跨厂商）或
    # {"base_url":..., "api_key":..., "model":...}（自定义端点直填）
    fallbacks: list = field(default_factory=list)
    # 辅助模型（v0.6.8）：上下文压缩摘要用便宜模型，写法同 fallbacks 条目；未配则用规则摘要
    summary_model: object = None
    # 审查模型（v0.6.13）：review 子代理用哪个模型（写法同上）；未配则跟随主模型
    review_model: object = None
    # 模型元数据（v0.10.0）：每模型规格/价目的配置声明（字段级覆盖内置表）——
    # {"模型名或前缀*": {context_window, max_output, reasoning, vision, cost_in, cost_out}}
    model_meta: dict = field(default_factory=dict)
    temperature: float = 0.1
    timeout: int = 120

    # 工作区与执行
    workspace: Path = field(default_factory=Path.cwd)
    shell: str = ""  # 留空则按平台自动选择
    allow_outside_workspace: bool = False

    # 循环控制
    max_turns: int = 40
    max_output_chars: int = 12_000  # 单次工具结果进上下文的字符上限
    context_budget_tokens: int = 96_000  # 触发压缩的估算阈值
    keep_recent_tokens: int = 24_000  # 压缩时保留的最近窗口
    # 以下两项是加载/切换时的推导状态（非配置文件字段，用户误写也无害）
    context_budget_explicit: bool = False  # 用户显式配置过 context_budget_tokens
    keep_recent_explicit: bool = False  # 用户显式配置过 keep_recent_tokens
    context_budget_auto: bool = False  # 当前预算来自模型元数据自动推导
    model_meta_resolved: object = None  # apply_model_meta 解析结果（展示用）

    # 子代理（只读探索，隔离上下文，只把摘要带回主对话）
    subagent_enabled: bool = True
    subagent_max_turns: int = 15
    # research 类型单独预算：联网调研常在 404 上试错，比本地探索多吃轮数（真机观察 2026-12-15）
    subagent_research_max_turns: int = 25
    # write 类型单独预算：读文件 + 改代码 + 跑测试自验，比只读探索长（v0.9.0 worktree 并行）
    subagent_write_max_turns: int = 20
    # 一次 parallel 派工的任务数上限（每个任务一份 worktree 副本）
    subagent_parallel_max_jobs: int = 4
    subagent_max_tokens_chars: int = 4_000  # 摘要回传给主上下文的字符上限

    # 网页搜索（web_search 工具）：默认引擎 bing（无 key）；engine 可选
    # bing / searxng（base_url + 可选 api_key）/ custom（url_template 含 {q} + JSON 字段映射）。
    # enabled=false 时该工具不注册；用户级与工作区按子键合并
    websearch: dict = field(default_factory=dict)

    # MCP（外部工具服务器，settings.json 的 mcp_servers 配置）
    mcp_enabled: bool = True
    mcp_call_timeout: int = 60
    # 插件（--plugin 可重复传入；仓库内 .agmind/plugins 始终扫描）
    plugin_paths: list[Path] = field(default_factory=list)

    # 权限
    auto_approve: bool = False
    read_only: bool = False
    # 默认钩子（零配置验证回路）：auto = 用户配置了钩子则不注入；on = 强制追加；off = 关闭
    default_hooks: str = "auto"
    # 自动审查门禁（v0.6.0）：Stop 时改动文件 >= auto_review_files 且未派过
    # task(review) 则拦一次提醒复核；auto = 特征命中才拦；on = 无条件拦一次；off = 关
    auto_review: str = "auto"
    auto_review_files: int = 3
    deny_globs: list[str] = field(
        default_factory=lambda: [
            "**/.env",
            "**/.env.*",
            "**/*.pem",
            "**/*.key",
            "**/id_rsa",
            "**/id_ed25519",
            "**/.ssh/**",
            "**/.aws/**",
            "**/.netrc",
        ]
    )

    # 会话
    session_root: Path = field(default_factory=lambda: Path(".agmind/sessions"))
    stream: bool = True

    # 本次实际读取的配置文件（优先级从低到高；/config 展示用，不从 JSON 读）
    config_files: list[Path] = field(default_factory=list)

    @property
    def effective_shell(self) -> str:
        if self.shell:
            return self.shell
        return "powershell" if os.name == "nt" else "bash"

    @property
    def key_env_hint(self) -> str:
        return "agmind_API_KEY 或 OPENAI_API_KEY"
    @classmethod
    def load(
        cls,
        workspace: Path,
        overrides: dict | None = None,
        config_path: str | Path | None = None,
        user_home: Path | None = None,
    ) -> "Config":
        """加载配置。user_home 仅供测试注入，正常走 Path.home()。"""
        workspace = workspace.resolve()
        data: dict = {}
        files: list[Path] = []
        if config_path:
            # 显式路径：只用这一份，不叠加用户级（所见即所得）
            cfg_file = Path(config_path).expanduser().resolve()
            if not cfg_file.is_file():
                raise SystemExit(f"配置文件不存在: {cfg_file}")
            _absorb(data, cfg_file, files)
        else:
            # 用户级打底，工作区按字段覆盖：项目只写 model 也能继承全局 key
            for candidate in user_config_paths(user_home):
                if candidate.is_file():
                    _absorb(data, candidate, files)
                    break
            root = workspace / CONFIG_REL
            legacy = workspace / CONFIG_LEGACY
            if root.is_file():
                _absorb(data, root, files)
            elif not files and legacy.is_file():
                # 旧位置只是回退：用户级已配置时以用户级为准（roadmap A 优先级）
                _absorb(data, legacy, files)

        # 环境变量优先级高于文件，便于 CI/临时切换
        env_map = {
            "base_url": "agmind_BASE_URL",
            "model": "agmind_MODEL",
            "api_key": "agmind_API_KEY",
            "temperature": "agmind_TEMPERATURE",
            "max_turns": "agmind_MAX_TURNS",
        }
        for key, env_name in env_map.items():
            value = _env(env_name)
            if value:
                data[key] = value

        data.setdefault("api_key", _env("OPENAI_API_KEY"))

        # 厂商选择（v0.6.6）：顶层显式字段优先；缺失项由 providers.<id> / 预设补齐。
        # providers 归一在解析前完成：数组（落盘主格式）与旧对象形式统一成 map
        provider_override = (overrides or {}).get("provider")
        provider_id = str(provider_override or data.get("provider") or "").strip()
        blocks = providers_to_map(data.get("providers"))
        data["providers"] = blocks
        if provider_id:
            block = blocks.get(provider_id)
            preset = get_provider(provider_id)
            if block is not None or preset is not None:
                defaults = resolve_provider_defaults(provider_id, block, os.environ)
                for key in ("base_url", "api_key", "model"):
                    if not str(data.get(key) or "").strip():
                        data[key] = defaults[key]
                # 端点协议：厂商块/预设声明了 compatibility 且顶层未显式写时随厂商走
                declared = ""
                if isinstance(block, dict) and block.get("compatibility"):
                    declared = str(block["compatibility"]).strip()
                elif preset is not None and preset.compatibility:
                    declared = preset.compatibility
                if declared and not str(data.get("compatibility") or "").strip():
                    data["compatibility"] = declared
            else:
                # CLI --provider 会自己做登记/校验（含临时自定义厂商），这里不重复警告
                if not provider_override:
                    print(f"[config] 提示：provider '{provider_id}' 未在 providers 中定义，回退顶层 base_url/model")
                provider_id = ""
        data["provider"] = provider_id

        # 主备模型（v0.6.8）：顶层 fallbacks 打底，当前厂商块内声明则块级优先
        block_fb = blocks.get(provider_id, {}).get("fallbacks") if provider_id else None
        raw_fb = data.get("fallbacks") if block_fb is None else block_fb
        if raw_fb is None:
            raw_fb = []
        if not isinstance(raw_fb, list):
            raise SystemExit("fallbacks 必须是数组（条目 = 字符串 或 {provider, model} 或 {base_url, api_key, model}）")
        data["fallbacks"] = raw_fb

        data.update({k: v for k, v in (overrides or {}).items() if v is not None})

        known = cls.__dataclass_fields__
        data.pop("config_files", None)  # 只由加载结果决定，不接受 JSON 注入
        cfg = cls(**{k: v for k, v in data.items() if k in known})
        unknown = sorted(k for k in data if k not in known and not k.startswith("_"))
        if unknown:
            print(f"[config] 提示：以下配置项不被识别，已忽略 {', '.join(unknown)}")
        cfg.provider = str(cfg.provider or "").strip()
        # providers 归一成 {id: block}（内存统一 dict；落盘数组带 id，旧对象形式兼容读取）
        cfg.providers = providers_to_map(cfg.providers)
        if not isinstance(cfg.fallbacks, list):
            cfg.fallbacks = [cfg.fallbacks]
        cfg.workspace = workspace
        cfg.temperature = float(cfg.temperature)
        cfg.compatibility = str(cfg.compatibility or "openai").strip().lower()
        if cfg.compatibility not in ("openai", "anthropic"):
            raise SystemExit(f"compatibility 只支持 openai/anthropic，当前: {cfg.compatibility}")
        cfg.max_turns = int(cfg.max_turns)
        cfg.timeout = int(cfg.timeout)
        cfg.max_output_chars = int(cfg.max_output_chars)
        cfg.context_budget_tokens = int(cfg.context_budget_tokens)
        cfg.keep_recent_tokens = int(cfg.keep_recent_tokens)
        cfg.subagent_max_turns = int(cfg.subagent_max_turns)
        cfg.subagent_max_tokens_chars = int(cfg.subagent_max_tokens_chars)
        cfg.subagent_write_max_turns = int(cfg.subagent_write_max_turns)
        cfg.subagent_parallel_max_jobs = max(1, int(cfg.subagent_parallel_max_jobs or 4))
        cfg.subagent_enabled = bool(cfg.subagent_enabled)
        if not isinstance(cfg.model_meta, dict):
            cfg.model_meta = {}
        cfg.context_budget_explicit = "context_budget_tokens" in data
        cfg.keep_recent_explicit = "keep_recent_tokens" in data
        cfg.apply_model_meta()  # 预算自动推导（显式配置时不覆盖，见方法注释）
        cfg.mcp_enabled = bool(cfg.mcp_enabled)
        if not isinstance(cfg.plugin_paths, list):
            cfg.plugin_paths = [cfg.plugin_paths]
        cfg.plugin_paths = [Path(str(p)).expanduser() for p in cfg.plugin_paths]
        cfg.default_hooks = str(cfg.default_hooks or "auto").lower()
        if cfg.default_hooks not in ("auto", "on", "off"):
            raise SystemExit(f"default_hooks 取值只能是 auto/on/off，当前: {cfg.default_hooks}")
        cfg.auto_review = str(cfg.auto_review or "auto").lower()
        if cfg.auto_review not in ("auto", "on", "off"):
            raise SystemExit(f"auto_review 取值只能是 auto/on/off，当前: {cfg.auto_review}")
        cfg.auto_review_files = max(1, int(cfg.auto_review_files or 3))
        if not isinstance(cfg.session_root, Path):
            cfg.session_root = Path(str(cfg.session_root))
        if not cfg.session_root.is_absolute():
            cfg.session_root = workspace / cfg.session_root
        # 新位置为空而旧位置有会话时，回退旧路径，老用户 --resume 不断档
        legacy = workspace / ".agent" / "sessions"
        if not cfg.session_root.is_dir() and legacy.is_dir():
            cfg.session_root = legacy
        cfg.config_files = files
        return cfg

    def apply_model_meta(self) -> None:
        """按当前模型元数据推导上下文预算（v0.10.0）。

        规则（保守，只做“收缩”不做扩张）：
        - 用户显式配置 context_budget_tokens → 不动（显式优先，只标 auto=False）；
        - 模型窗口已知 → budget = min(96k, 窗口*85%)，不低于 16k；
          窗口很大的模型保持 96k（压缩策略已按此稳定，无需扩大）；
        - 未显式配置 keep_recent 时联动上限：budget 收缩后 keep_recent
          clamp 到 budget*40%（不低于 4k），避免最近窗口吃掉预算大头。
        /model 与 /provider 切换后由调用方再次调用（幂等）。
        """
        from . import modelmeta  # 避免包级循环导入

        meta = modelmeta.resolve(self.model, self.model_meta)
        self.model_meta_resolved = meta
        if self.context_budget_explicit:
            self.context_budget_auto = False
            return
        window = meta.context_window
        if not window:
            # 未知模型：保持默认预算（现状不变），不发猜测
            self.context_budget_auto = False
            return
        budget = min(96_000, max(16_000, window * 85 // 100))
        self.context_budget_tokens = budget
        self.context_budget_auto = True
        if not self.keep_recent_explicit:
            self.keep_recent_tokens = min(self.keep_recent_tokens, max(4_000, budget * 40 // 100))

    def select_provider(self, provider_id: str) -> str:
        """切换当前厂商（CLI --provider / /provider）：覆盖端点、模型与 key。

        返回厂商展示名；未知厂商抛 ValueError，由 CLI 层转成可读报错。
        key 按 块 → 厂商专属环境变量 → 通用环境变量 解析；解析不到时，
        同厂商/同端点沿用现有 key（顶层字段或 env 来的），跨厂商才清空——
        避免拿上一家的 key 去打新端点。
        """
        pid = (provider_id or "").strip()
        preset = get_provider(pid)
        block = self.providers.get(pid)
        if block is None and preset is None:
            raise ValueError(f"未知厂商 '{provider_id}'（/provider 查看预设，或在 providers 里自定义）")
        defaults = resolve_provider_defaults(pid, block, os.environ)
        if not defaults["base_url"]:
            raise ValueError(f"厂商 '{pid}' 缺少 base_url（自定义厂商必须配置端点）")
        same_target = pid == self.provider or defaults["base_url"].rstrip("/") == self.base_url.rstrip("/")
        self.provider = pid
        self.base_url = defaults["base_url"]
        self.model = defaults["model"] or self.model
        if defaults["api_key"]:
            self.api_key = defaults["api_key"]
        elif not same_target:
            self.api_key = ""
        # 端点协议随厂商走：预设以预设声明为准（未声明即 OpenAI 兼容）；
        # 自定义厂商声明了才换，未声明沿用当前——避免从 anthropic 切走后还拿旧协议打新端点
        declared = ""
        if isinstance(block, dict) and block.get("compatibility"):
            declared = str(block["compatibility"]).strip()
        if preset is not None:
            self.compatibility = declared or preset.compatibility or "openai"
        elif declared:
            self.compatibility = declared
        return preset.name if preset else pid

    def _resolve_entry(self, entry, label: str) -> dict | None:
        """解析一个主备/辅助模型条目为具体目标；无效返回 None 并警告。

        条目：字符串（当前厂商另一模型）| {provider, model}（跨厂商）|
        {base_url, api_key, model}（自定义端点直填）。Key 解析与运行时同序；
        compatibility 解析优先级 条目声明 > 厂商块/预设声明 > 当前厂商协议。
        """
        if isinstance(entry, str):
            return {
                "base_url": self.base_url,
                "api_key": self.api_key,
                "model": entry.strip(),
                "compatibility": self.compatibility,
            }
        if not isinstance(entry, dict):
            print(f"[config] 提示：{label} 条目不是字符串或对象，已跳过")
            return None
        pid = str(entry.get("provider") or "").strip()
        model = str(entry.get("model") or "").strip()
        if pid:
            preset = get_provider(pid)
            block = self.providers.get(pid) or {}
            if block is None and preset is None:
                print(f"[config] 提示：{label} 的厂商 '{pid}' 未定义，已跳过")
                return None
            defaults = resolve_provider_defaults(pid, block, os.environ)
            base_url = str(entry.get("base_url") or defaults["base_url"] or "").strip()
            api_key = str(entry.get("api_key") or defaults["api_key"] or "").strip()
            declared = (
                str(entry.get("compatibility") or "").strip()
                or str(block.get("compatibility") or "").strip()
                or (preset.compatibility if preset else "")
            )
        else:
            base_url = str(entry.get("base_url") or "").strip()
            api_key = str(entry.get("api_key") or "").strip()
            declared = str(entry.get("compatibility") or "").strip()
        if not model or not base_url:
            print(f"[config] 提示：{label} 缺 model 或 base_url，已跳过")
            return None
        return {
            "base_url": base_url,
            "api_key": api_key,
            "model": model,
            "compatibility": declared or self.compatibility,
        }

    def resolved_fallbacks(self) -> list[dict]:
        """把 fallbacks 配置解析成具体目标（llm.FallbackTarget 的输入，dict 形式）。

        条目三种写法：
        - 字符串：当前厂商的另一模型（同端点同 Key）；
        - {"provider": pid, "model": mid}：跨厂商，端点与 Key 按该厂商块/预设解析；
        - {"base_url":..., "api_key":..., "model":...}：自定义端点直填。
        无效条目（厂商未知/缺模型/缺端点）跳过并打印警告——一条坏配置不拖垮启动；
        去重（端点+模型）并去掉与主模型相同的条目。块 > 厂商专属 env > 通用 env 的
        Key 解析与运行时一致。
        """
        targets: list[dict] = []
        for i, entry in enumerate(self.fallbacks or []):
            resolved = self._resolve_entry(entry, f"fallbacks[{i}]")
            if resolved:
                targets.append(resolved)
        # 去重 + 去掉与主模型完全相同的条目（那不是备用，是重试）
        seen: set[tuple[str, str]] = {(self.base_url.rstrip("/"), self.model)}
        unique: list[dict] = []
        for t in targets:
            key = (t["base_url"].rstrip("/"), t["model"])
            if key in seen:
                continue
            seen.add(key)
            unique.append(t)
        return unique

    def resolved_summary_model(self) -> dict | None:
        """辅助模型（压缩摘要用）解析；未配置或无效返回 None（退回规则摘要）。"""
        if self.summary_model in (None, ""):
            return None
        return self._resolve_entry(self.summary_model, "summary_model")

    def resolved_review_model(self) -> dict | None:
        """审查模型（review 子代理用）解析；未配置或无效返回 None（跟随主模型）。"""
        if self.review_model in (None, ""):
            return None
        return self._resolve_entry(self.review_model, "review_model")

    def require_api_key(self) -> str:
        if self.api_key:
            return self.api_key
        # 本地推理通常不校验 key，给一个占位符以免客户端报错
        if "localhost" in self.base_url or "127.0.0.1" in self.base_url:
            return "local"
        preset = get_provider(self.provider)
        hint = self.key_env_hint
        if preset and preset.env_key and preset.env_key not in hint:
            hint = f"{preset.env_key} / {hint}"
        raise SystemExit(
            "缺少 API Key。任选其一即可：\n"
            f"  1) 环境变量：{hint}\n"
            f"  2) 首次配置：agmind --init（写入用户级 {user_config_path()}，之后任意目录可用）\n"
            "  3) 项目配置：复制 config.example.json 为 config.json 并填入 api_key（已被 git 忽略）"
        )
