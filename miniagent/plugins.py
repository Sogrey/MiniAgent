"""Plugins（v0.5.3）：把团队工作流打包成一个可拷贝的目录。

一个插件 = 四块既有积木的容器（不发明新机制，只做聚合）：

    .mini-agent/plugins/release/
      manifest.json          ← 清单：{"name": "release", "description": "...", "version": "1.0"}
      commands/*.md           → 斜杠命令（filecommands 格式）
      skills/<名>/SKILL.md    → 技能（skills 渐进披露）
      hooks 部分              → manifest 里的 "hooks" 数组（hooks.py 格式）
      mcp_servers 部分        → manifest 里的 "mcp_servers" 对象（mcp.py 格式）
      permissions 部分        → manifest 里的 "permissions" {allow, deny}（policy 格式）

也可以用 `--plugin ./my-plugin` 挂任意目录（结构同上），团队分享不用进仓库。

合并顺序（右者优先）：内置默认 < 工作区 .mini-agent/settings.json < 插件（字母序，
后到的胜）。插件只增不删：commands/skills 按名字去重（插件胜），hooks/mcp_servers/
permissions 是附加列表。

安全边界：坏 manifest/坏子目录整体跳过并提示，不拖垮启动；permissions 的 deny
不能被插件自己 allow 覆盖（policy 层 deny > allow 语义不变）。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from . import filecommands, hooks, skills
from .hooks import Hook

PLUGINS_DIR = ".mini-agent/plugins"
MANIFEST = "manifest.json"


@dataclass
class Plugin:
    name: str
    description: str = ""
    version: str = ""
    path: Path = Path()  # 插件根目录
    hooks: list[Hook] = field(default_factory=list)
    mcp_servers: dict[str, dict] = field(default_factory=dict)
    allow_rules: list[str] = field(default_factory=list)
    deny_rules: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)  # 装载过程中的非致命问题


def _load_manifest(root: Path) -> dict:
    path = root / MANIFEST
    if not path.is_file():
        raise FileNotFoundError(f"插件缺少 {MANIFEST}: {root}")
    return json.loads(path.read_text(encoding="utf-8"))


def load_plugin(root: Path) -> Plugin:
    """装载一个插件目录。致命错误抛异常（调用方决定跳过哪些）。"""
    root = root.resolve()
    data = _load_manifest(root)
    if not isinstance(data, dict) or not str(data.get("name", "")).strip():
        raise ValueError(f"manifest 缺少 name: {root}")
    plugin = Plugin(
        name=str(data["name"]).strip(),
        description=str(data.get("description", "")),
        version=str(data.get("version", "")),
        path=root,
    )

    # hooks：manifest 内嵌（与 settings.json 同构）
    for item in data.get("hooks", []) or []:
        if not isinstance(item, dict):
            continue
        event = str(item.get("event", "")).strip()
        command = str(item.get("command", "")).strip()
        if event in hooks.EVENTS and command:
            plugin.hooks.append(Hook(event=event, command=command, matcher=str(item.get("matcher", "*"))))

    # mcp_servers：manifest 内嵌（与 settings.json 同构，归一交给 mcp 层）
    servers = data.get("mcp_servers")
    if isinstance(servers, dict):
        plugin.mcp_servers = {
            str(k): dict(v) for k, v in servers.items() if isinstance(v, dict)
        }

    # permissions：manifest 内嵌（与 settings.json 同构）
    perms = data.get("permissions")
    if isinstance(perms, dict):
        allow = perms.get("allow")
        deny = perms.get("deny")
        if isinstance(allow, list):
            plugin.allow_rules = [str(x) for x in allow if isinstance(x, str)]
        if isinstance(deny, list):
            plugin.deny_rules = [str(x) for x in deny if isinstance(x, str)]

    return plugin


def discover_plugins(workspace: Path) -> list[Plugin]:
    """扫 .mini-agent/plugins/*/ 目录（manifest 必须存在）。坏插件跳过并记 errors。"""
    directory = workspace / PLUGINS_DIR
    loaded: list[Plugin] = []
    if not directory.is_dir():
        return loaded
    for root in sorted(p for p in directory.iterdir() if p.is_dir()):
        try:
            loaded.append(load_plugin(root))
        except Exception as exc:  # noqa: BLE001 - 坏插件不拖垮启动
            placeholder = Plugin(name=root.name, path=root, errors=[f"{type(exc).__name__}: {exc}"])
            loaded.append(placeholder)
    return loaded


def load_all(workspace: Path, extra: list[Path] | None = None) -> list[Plugin]:
    """仓库内插件 + --plugin 指定的外部插件。同名（manifest.name）后到者胜。"""
    by_name: dict[str, Plugin] = {}
    ordered: list[Plugin] = []
    seen: set[str] = set()

    def add(plugin: Plugin) -> None:
        if plugin.name in by_name and plugin.path not in seen:
            return  # 仓库内插件优先于同名 --plugin
        if plugin.path in seen:
            return
        seen.add(plugin.path)
        if plugin.name not in by_name:
            ordered.append(plugin)
        by_name[plugin.name] = plugin

    for plugin in discover_plugins(workspace):
        add(plugin)
    for path in extra or []:
        try:
            add(load_plugin(path))
        except Exception as exc:  # noqa: BLE001
            ordered.append(Plugin(name=path.name, path=path, errors=[f"{type(exc).__name__}: {exc}"]))
    return ordered


# ---------- 各积木的合并（右者/插件胜） ----------


def merged_hooks(workspace: Path, plugins: list[Plugin]) -> list[Hook]:
    """插件 hooks 追加在工作区 hooks 之后（settings.json 先、插件后）。"""
    from .hooks import load_hooks

    out = load_hooks(workspace)
    for plugin in plugins:
        if plugin.errors:
            continue
        out.extend(plugin.hooks)
    return out


def merged_skills(workspace: Path, plugins: list[Plugin]) -> list[skills.Skill]:
    """技能去重：插件与工作区同名，插件胜（团队约定覆盖个人）。

    插件技能放在插件根目录的 skills/（没有 .mini-agent 一层），与工作区
    .mini-agent/skills/ 的目录约定不同——这里直接扫描。
    """
    own = skills.load_skills(workspace)
    by_name = {s.name: s for s in own}
    for plugin in plugins:
        if plugin.errors:
            continue
        directory = plugin.path / "skills"
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob(f"*/{skills.SKILL_FILE}")):
            text = path.read_text(encoding="utf-8", errors="replace")
            name, description, _ = skills._parse_frontmatter(text)
            skill_name = name or path.parent.name
            by_name[skill_name] = skills.Skill(name=skill_name, description=description, path=path, origin="插件")
    return [by_name[k] for k in sorted(by_name)]


def merged_mcp_config(workspace: Path, plugins: list[Plugin]) -> dict[str, dict]:
    """mcp_servers 去重：插件胜。条目归一（transport 字段）在这个函数做，
    让 mcp.load_mcp_config 保持只读 settings.json 的单一职责。
    """
    from .mcp import load_mcp_config

    out = load_mcp_config(workspace)
    for plugin in plugins:
        if plugin.errors:
            continue
        for name, spec in plugin.mcp_servers.items():
            declared = str(spec.get("type", "")).strip().lower()
            if declared == "http" or (not declared and str(spec.get("url", "")).strip()):
                url = str(spec.get("url", "")).strip()
                if not url.startswith(("http://", "https://")):
                    continue
                headers = {str(k): str(v) for k, v in spec.get("headers", {}).items()} if isinstance(spec.get("headers"), dict) else {}
                out[name] = {"transport": "http", "url": url, "headers": headers}
            elif str(spec.get("command", "")).strip():
                out[name] = {
                    "transport": "stdio",
                    "command": str(spec["command"]),
                    "args": [str(a) for a in spec.get("args", []) if isinstance(a, (str, int, float))],
                    "env": {str(k): str(v) for k, v in spec.get("env", {}).items()} if isinstance(spec.get("env"), dict) else {},
                }
    return out


def merged_permissions(workspace: Path, plugins: list[Plugin]) -> tuple[list[str], list[str]]:
    """权限规则：工作区 + 插件附加（deny 全部生效）。返回 (allow, deny)。"""
    from .policy import load_permissions

    allow, deny = load_permissions(workspace)
    for plugin in plugins:
        if plugin.errors:
            continue
        for rule in plugin.allow_rules:
            if rule not in allow:
                allow.append(rule)
        for rule in plugin.deny_rules:
            if rule not in deny:
                deny.append(rule)
    return allow, deny


def merged_file_commands(workspace: Path, plugins: list[Plugin]) -> list[filecommands.FileCommand]:
    """斜杠命令去重：插件胜。插件 commands/ 目录结构与工作区 .mini-agent/commands 相同
    本体（即直接 commands/*.md），这里单独扫。
    """
    own = {fc.name: fc for fc in filecommands.load_file_commands(workspace)}
    for plugin in plugins:
        if plugin.errors:
            continue
        directory = plugin.path / "commands"
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.md")):
            text = path.read_text(encoding="utf-8", errors="replace")
            description = ""
            match = filecommands._FM.match(text)
            if match:
                for line in match.group(1).splitlines():
                    key, _, value = line.partition(":")
                    if key.strip() == "description":
                        description = value.strip()
                text = text[match.end():]
            own["/" + path.stem] = filecommands.FileCommand(
                name="/" + path.stem,
                description=description or path.stem,
                template=text.strip(),
                path=path,
            )
    return [own[k] for k in sorted(own)]


def summary(plugins: list[Plugin]) -> str:
    """启动提示：一行一个插件（名字 + 内容概览 + 问题）。"""
    if not plugins:
        return ""
    lines = [f"# 已加载插件（{len(plugins)}）"]
    for plugin in plugins:
        if plugin.errors:
            lines.append(f"- {plugin.name} ✗ 装载失败：{plugin.errors[0]}")
            continue
        bits = []
        if plugin.hooks:
            bits.append(f"{len(plugin.hooks)} 钩子")
        if plugin.mcp_servers:
            bits.append(f"{len(plugin.mcp_servers)} MCP 服务器")
        if plugin.allow_rules or plugin.deny_rules:
            bits.append(f"{len(plugin.allow_rules)}/{len(plugin.deny_rules)} 权限规则")
        desc = f"：{plugin.description}" if plugin.description else ""
        content = f"（{'、'.join(bits)}）" if bits else ""
        lines.append(f"- {plugin.name}{content}{desc}")
    return "\n".join(lines)

