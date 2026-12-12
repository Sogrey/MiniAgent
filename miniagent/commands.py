"""斜杠命令表与补全：命令元数据只写一份，帮助、补全、分发都读它。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import theme
from .editor import Completer


@dataclass(frozen=True)
class Command:
    name: str
    usage: str
    desc: str
    aliases: tuple[str, ...] = ()


COMMANDS: list[Command] = [
    Command("/help", "/help", "显示命令列表"),
    Command("/clear", "/clear", "清空上下文，开始新话题"),
    Command("/compact", "/compact", "立即压缩上下文"),
    Command("/undo", "/undo", "回滚最近一次文件修改"),
    Command("/changes", "/changes", "列出本会话全部写操作（配合 /undo）"),
    Command("/tree", "/tree", "查看对话轮次节点（可回退点）"),
    Command("/rewind", "/rewind [序号] [chat]", "撤销最近一轮对话（默认连文件回滚）；带序号回退到指定轮；chat 只回对话"),
    Command("/cost", "/cost", "查看本会话 token 用量"),
    Command("/todo", "/todo", "查看 Agent 维护的任务清单"),
    Command("/config", "/config", "查看当前配置"),
    Command("/model", "/model [名称]", "查看或切换模型"),
    Command("/plan", "/plan", "切换只读/计划模式（只看不改）"),
    Command("/auto", "/auto", "切换自动批准（高风险命令仍需确认）"),
    Command("/think", "/think [on|off]", "思考链：直显（浅灰，默认）或静默（仅摘要行）"),
    Command("/memory", "/memory", "查看长期记忆与近期会话日志"),
    Command("/skills", "/skills", "查看可用技能（模型可 skill_read 按需加载方法论）"),
    Command("/skill", "/skill <名字> [任务]", "指定技能执行任务：先加载它再按方法论做"),
    Command("/mcp", "/mcp [服务器] [任务]", "查看 MCP 服务器；指定服务器则优先用它的工具执行"),
    Command("/sessions", "/sessions", "列出历史会话（配合 --resume 恢复）"),
    Command("/fork", "/fork <序号或ID> [go]", "分叉历史会话另开路线；go 分叉后立即转入"),
    Command("/switch", "/switch <序号或ID>", "切换到历史会话（当前会话如常保存）"),
    Command("/exit", "/exit", "退出（同 /quit）", ("/quit",)),
]


def find(name: str) -> Command | None:
    for command in COMMANDS:
        if name == command.name or name in command.aliases:
            return command
    return None


def suggest(text: str, cursor: int | None = None, limit: int = 12) -> tuple[list[tuple[str, str]], int]:
    """补全候选。只在"刚敲出 /xxx"阶段给命令名，进入参数区就不猜了。"""
    cursor = len(text) if cursor is None else cursor
    head = text[:cursor]
    if not head.startswith("/") or " " in head:
        return [], cursor

    matches: list[tuple[str, str]] = []
    for command in COMMANDS:
        names = (command.name,) + command.aliases
        if any(n.startswith(head) for n in names):
            matches.append((command.name + " ", command.desc))
    return matches[:limit], 0


def help_text(width: int = 100) -> str:
    """帮助表：按显示宽度对齐，CJK 不会把列挤歪。"""
    name_w = max(theme.display_width(c.usage) for c in COMMANDS) + 2
    room = max(12, width - name_w - 4)
    lines = [
        theme.sgr(theme.BOLD, "命令"),
        "",
    ]
    for command in COMMANDS:
        name = theme.sgr(theme.CYAN, theme.pad(command.usage, name_w))
        lines.append("  " + name + theme.sgr(theme.GREY, theme.truncate(command.desc, room)))
    lines.append("")
    lines.append(theme.sgr(theme.GREY, "  提示：回车发送，Ctrl+回车换行；输入 / 后按 Tab 补全；↑↓ 翻历史；Ctrl-D 退出。"))
    return "\n".join(lines)


class SlashCompleter(Completer):
    """给行编辑器用的补全器：内置命令 + 工作区的文件命令。"""

    def __init__(self, workspace: Path | None = None) -> None:
        self.workspace = workspace

    def complete(self, text: str, cursor: int) -> tuple[list[tuple[str, str]], int]:
        cursor = len(text) if cursor is None else cursor
        head = text[:cursor]
        matches, start = suggest(text, cursor)
        # /skill 专用补全：敲了 "/skill deploy<Tab>" → 补全技能名
        if head.startswith("/skill ") and self.workspace is not None:
            from .skills import load_skills

            arg = head[len("/skill "):]
            skill_matches = [
                (head[: len(head) - len(arg)] + s.name + " ", s.description or s.name)
                for s in load_skills(self.workspace)
                if s.name.lower().startswith(arg.lower())
            ]
            return skill_matches[:16], len(head) - len(arg)
        # /mcp 专用补全：敲了 "/mcp fs<Tab>" → 补全服务器名（settings.json 层，
        # 插件注入的服务器不在补全里，属可接受的展示缺口）
        if head.startswith("/mcp ") and self.workspace is not None:
            from .mcp import load_mcp_config

            arg = head[len("/mcp "):]
            mcp_matches = []
            for name, spec in load_mcp_config(self.workspace).items():
                if not name.lower().startswith(arg.lower()):
                    continue
                detail = spec.get("url") if spec.get("transport") == "http" else spec.get("command", "")
                mcp_matches.append((head[: len(head) - len(arg)] + name + " ", detail))
            return mcp_matches[:16], len(head) - len(arg)
        if self.workspace is not None and matches is not None:
            # 文件命令只在还没命中内置时才追加，内置优先
            for fc in _file_commands(self.workspace):
                if fc.name.startswith(head) and not any(m[0].strip() == fc.name for m in matches):
                    matches.append((fc.name + " ", fc.description))
        return matches[:16], start


def _file_commands(workspace: Path):
    """惰性加载文件命令，且不在内置命令库里时才返回。"""
    from .filecommands import load_file_commands

    return [fc for fc in load_file_commands(workspace) if find(fc.name) is None]
