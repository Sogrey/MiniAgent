"""配置加载：默认值 → config.json → 环境变量 → 命令行。

config.json 放在项目根目录（含真实密钥，git 忽略），样例是 config.example.json；
旧的 .agent/config.json 仍会被读取（兼容回退）。
设计原则：零第三方依赖，只用标准库，保证 clone 下来就能跑。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

CONFIG_REL = Path("config.json")
CONFIG_LEGACY = Path(".agent/config.json")


def _find_config(workspace: Path) -> Path:
    """优先根目录 config.json；只有旧位置存在时才回退到 .agent/config.json。"""
    root = workspace / CONFIG_REL
    if root.is_file() or not (workspace / CONFIG_LEGACY).is_file():
        return root
    return workspace / CONFIG_LEGACY


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


@dataclass
class Config:
    # 模型接入（任何 OpenAI 兼容端点：天翼 MaaS / DeepSeek / Qwen / Ollama / vLLM）
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4o-mini"
    api_key: str = ""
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

    # 子代理（只读探索，隔离上下文，只把摘要带回主对话）
    subagent_enabled: bool = True
    subagent_max_turns: int = 15
    subagent_max_tokens_chars: int = 4_000  # 摘要回传给主上下文的字符上限

    # MCP（外部工具服务器，settings.json 的 mcp_servers 配置）
    mcp_enabled: bool = True
    mcp_call_timeout: int = 60
    # 插件（--plugin 可重复传入；仓库内 .mini-agent/plugins 始终扫描）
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
    session_root: Path = field(default_factory=lambda: Path(".mini-agent/sessions"))
    stream: bool = True

    @property
    def effective_shell(self) -> str:
        if self.shell:
            return self.shell
        return "powershell" if os.name == "nt" else "bash"

    @property
    def key_env_hint(self) -> str:
        return "MINIAGENT_API_KEY 或 OPENAI_API_KEY"
    @classmethod
    def load(cls, workspace: Path, overrides: dict | None = None, config_path: str | Path | None = None) -> "Config":
        workspace = workspace.resolve()
        data: dict = {}
        if config_path:
            cfg_file = Path(config_path).expanduser().resolve()
            if not cfg_file.is_file():
                raise SystemExit(f"配置文件不存在: {cfg_file}")
        else:
            cfg_file = _find_config(workspace)
        if cfg_file.is_file():
            try:
                data = json.loads(cfg_file.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise SystemExit(f"配置文件解析失败 {cfg_file}: {exc}") from exc

        # 环境变量优先级高于文件，便于 CI/临时切换
        env_map = {
            "base_url": "MINIAGENT_BASE_URL",
            "model": "MINIAGENT_MODEL",
            "api_key": "MINIAGENT_API_KEY",
            "temperature": "MINIAGENT_TEMPERATURE",
            "max_turns": "MINIAGENT_MAX_TURNS",
        }
        for key, env_name in env_map.items():
            value = _env(env_name)
            if value:
                data[key] = value

        data.setdefault("api_key", _env("OPENAI_API_KEY"))
        data.update({k: v for k, v in (overrides or {}).items() if v is not None})

        known = cls.__dataclass_fields__
        cfg = cls(**{k: v for k, v in data.items() if k in known})
        unknown = sorted(k for k in data if k not in known and not k.startswith("_"))
        if unknown:
            print(f"[config] 提示：以下配置项不被识别，已忽略 {', '.join(unknown)}")
        cfg.workspace = workspace
        cfg.temperature = float(cfg.temperature)
        cfg.max_turns = int(cfg.max_turns)
        cfg.timeout = int(cfg.timeout)
        cfg.max_output_chars = int(cfg.max_output_chars)
        cfg.context_budget_tokens = int(cfg.context_budget_tokens)
        cfg.keep_recent_tokens = int(cfg.keep_recent_tokens)
        cfg.subagent_max_turns = int(cfg.subagent_max_turns)
        cfg.subagent_max_tokens_chars = int(cfg.subagent_max_tokens_chars)
        cfg.subagent_enabled = bool(cfg.subagent_enabled)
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
        return cfg

    def require_api_key(self) -> str:
        if self.api_key:
            return self.api_key
        # 本地推理通常不校验 key，给一个占位符以免客户端报错
        if "localhost" in self.base_url or "127.0.0.1" in self.base_url:
            return "local"
        raise SystemExit(
            f"缺少 API Key：请设置 {self.key_env_hint}，"
            f"或复制 config.example.json 为 config.json 后填入 api_key（config.json 已被 git 忽略）。"
        )
