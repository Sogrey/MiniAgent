"""斜杠命令表与补全：命令元数据只写一份，帮助、补全、分发都读它。"""
from __future__ import annotations

from dataclasses import dataclass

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
    Command("/cost", "/cost", "查看本会话 token 用量"),
    Command("/todo", "/todo", "查看 Agent 维护的任务清单"),
    Command("/config", "/config", "查看当前配置"),
    Command("/model", "/model [名称]", "查看或切换模型"),
    Command("/plan", "/plan", "切换只读/计划模式（只看不改）"),
    Command("/auto", "/auto", "切换自动批准（高风险命令仍需确认）"),
    Command("/think", "/think [on|off]", "思考链：完整显示或折叠"),
    Command("/memory", "/memory", "查看长期记忆与近期会话日志"),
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
    """给行编辑器用的补全器。"""

    def complete(self, text: str, cursor: int) -> tuple[list[tuple[str, str]], int]:
        return suggest(text, cursor)
