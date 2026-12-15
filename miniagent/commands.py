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
    Command("/model", "/model [名称|list|status]", "查看或切换模型；list 拉清单（--refresh 强拉）；status 看链路/连通性/延迟"),
    Command("/provider", "/provider [id]", "交互选择厂商：未配置现场配置后直接用，已配置选完默认模型即切换；指定 id 直接切换（本会话）"),
    Command("/plan", "/plan", "切换只读/计划模式（只看不改）"),
    Command("/auto", "/auto", "切换自动批准（高风险命令仍需确认）"),
    Command("/think", "/think [on|off]", "思考链：直显（浅灰，默认）或静默（仅摘要行）"),
    Command("/memory", "/memory [forget <词>|dedupe]", "查看长期记忆；forget 删含关键词的记忆；dedupe 归并去重+按上限淘汰"),
    Command("/retry", "/retry", "重跑最近一次被 Ctrl-C 中断的轮次（已回滚到轮前状态）"),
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


def fuzzy_rank(name: str, query: str) -> int | None:
    """子序列匹配打分：query 的每个字符按序出现在 name 里则命中。

    返回分数越小越优：0 = 前缀命中；子序列给基础分 2，再加
    首字符未命中（+1）与碎片度（连续段越少越好，每多一段 +1）。
    不命中返回 None。大小写不敏感。
    """
    if not query:
        return 0
    name_l, query_l = name.lower(), query.lower()
    if name_l.startswith(query_l):
        return 0
    pos, runs = -1, 0
    contiguous = False
    for ch in query_l:
        found = name_l.find(ch, pos + 1)
        if found < 0:
            return None
        if not contiguous or found != pos + 1:
            runs += 1
            contiguous = found == pos + 1
        pos = found
    score = 2 + (0 if name_l[0] == query_l[0] else 1) + runs
    return score


def suggest(text: str, cursor: int | None = None, limit: int = 12) -> tuple[list[tuple[str, str]], int]:
    """补全候选（前缀优先 + 子序列模糊匹配）。

    只在"刚敲出 /xxx"阶段给命令名，进入参数区就不猜了；
    空 / 列全部。/cst 能命中 /cost（c-s-t 按序出现），前缀命中永远排最前。
    """
    cursor = len(text) if cursor is None else cursor
    head = text[:cursor]
    if not head.startswith("/") or " " in head:
        return [], cursor
    query = head[1:]  # 去掉 /，按名字模糊查

    scored: list[tuple[int, int, tuple[str, str]]] = []
    for order, command in enumerate(COMMANDS):
        names = (command.name,) + command.aliases
        best = min(
            (s for s in (fuzzy_rank(n[1:], query) for n in names) if s is not None),
            default=None,
        )
        if best is not None:
            scored.append((best, order, (command.name + " ", command.desc)))
    scored.sort(key=lambda item: (item[0], item[1]))
    return [m for _, _, m in scored][:limit], 0


def parse_cli_style_input(text: str) -> tuple[str, str] | None:
    """把误敲进聊天框的启动参数翻译成本地动作，返回 (动作, 参数) 或 None。

    场景：启动提示说「可用 --resume <id> 继续」，用户照着敲进了输入框——
    不拦截就会发给模型，模型去找会话文件、连环申请 shell 权限瞎忙。
    目前识别 --resume（裸 / 带 ID / 带「继续」类尾巴都收）；ID 缺省 latest。
    """
    parts = text.split()
    if not parts:
        return None
    first = parts[0]
    if first == "--resume":
        ref = ""
        if len(parts) > 1 and not parts[1].startswith("--"):
            ref = parts[1]  # 尾巴上的「继续」「go」等自然语言词自动忽略
        return ("resume", ref or "latest")
    if first.startswith("--resume="):
        return ("resume", first.split("=", 1)[1] or "latest")
    return None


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
        # /skill 专用补全：敲了 "/skill deploy<Tab>" → 补全技能名（模糊同款）
        if head.startswith("/skill ") and self.workspace is not None:
            from .skills import load_skills

            arg = head[len("/skill "):]
            scored = []
            for order, s in enumerate(load_skills(self.workspace)):
                rank = fuzzy_rank(s.name, arg) if arg else 0
                if rank is not None:
                    scored.append((rank, order, (s.name + " ", s.description or s.name)))
            scored.sort(key=lambda item: (item[0], item[1]))
            return [m for _, _, m in scored][:16], len(head) - len(arg)
        # /mcp 专用补全：敲了 "/mcp fs<Tab>" → 补全服务器名（模糊同款；settings.json 层，
        # 插件注入的服务器不在补全里，属可接受的展示缺口）
        if head.startswith("/mcp ") and self.workspace is not None:
            from .mcp import load_mcp_config

            arg = head[len("/mcp "):]
            scored = []
            for order, (name, spec) in enumerate(load_mcp_config(self.workspace).items()):
                rank = fuzzy_rank(name, arg) if arg else 0
                if rank is None:
                    continue
                detail = spec.get("url") if spec.get("transport") == "http" else spec.get("command", "")
                scored.append((rank, order, (name + " ", detail)))
            scored.sort(key=lambda item: (item[0], item[1]))
            return [m for _, _, m in scored][:16], len(head) - len(arg)
        if self.workspace is not None and matches is not None:
            # 文件命令只在还没命中内置时才追加（内置优先），同样模糊匹配
            for order, fc in enumerate(_file_commands(self.workspace)):
                rank = fuzzy_rank(fc.name[1:], head[1:]) if head[1:] else 0
                if rank is None or any(m[0].strip() == fc.name for m in matches):
                    continue
                matches.append((fc.name + " ", fc.description))
        return matches[:16], start


def _file_commands(workspace: Path):
    """惰性加载文件命令，且不在内置命令库里时才返回。"""
    from .filecommands import load_file_commands

    return [fc for fc in load_file_commands(workspace) if find(fc.name) is None]
