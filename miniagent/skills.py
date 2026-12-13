"""Skills：内置技能 + 工作区 .mini-agent/skills/<name>/SKILL.md 渐进披露。

团队/领域知识（部署手册、发布检查单、代码规范）放成目录就是一个技能：
frontmatter 只有 name + description两个字，正文是方法论文档。

内置技能（v0.6.1）：随包分发的方法论兑底库（miniagent/builtin_skills/），
如 skill-creator（教模型创建技能）、mcp-setup（教模型引导接入 MCP）、
find-skills（教模型检索/引入外部技能）；用户/插件同名技能覆盖内置——内置只是兑底，
不是枷锁。

用户级技能：~/.mini-agent/skills/<名字>/SKILL.md（跨项目共享，真机反馈补齐）；
合成顺序：内置 < 用户级 < 工作区 < 插件——越靠近当前项目的越优先。

渐进披露（progressive disclosure）——上下文只花索引的钱：
- 系统提示只注入一行索引（名字 + 一句描述），模型知道"有哪些技能"
- 正文用 skill_read 工具按需拉取，不用就不花一个 token
- 超大正文（>12k 字符）截断，与 AGENTS.md 同口径

与文件命令的分工：commands 是"用户触发的斜杠命令"（模板填参），
skills 是"模型按需加载的方法论"（描述驱动，何时用由模型判断）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

SKILLS_DIR = ".mini-agent/skills"
USER_SKILLS_DIR = Path.home() / ".mini-agent" / "skills"  # 用户级：跨项目共享
SKILL_FILE = "SKILL.md"
MAX_SKILL_CHARS = 12_000
BUILTIN_SKILLS_DIR = Path(__file__).parent / "builtin_skills"

_FM = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.DOTALL)


@dataclass(frozen=True)
class Skill:
    name: str  = ""
    description: str = ""
    path: Path = Path()  # SKILL.md 绝对路径
    origin: str = "工作区"  # 工作区 / 用户级 / 内置 / 插件（/skills 展示用）

    @property
    def body(self) -> str:
        """正文（frontmatter 已剥），超大截断。文件丢失返回空。"""
        try:
            text = self.path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        match = _FM.match(text)
        if match:
            text = text[match.end():]
        text = text.strip()
        if len(text) > MAX_SKILL_CHARS:
            text = text[:MAX_SKILL_CHARS] + "\n…（技能过长，已截断；完整内容看原文件）"
        return text


def _parse_frontmatter(text: str) -> tuple[str, str, int]:
    """返回 (name, description, 正文起始偏移)。"""
    name, description, offset = "", "", 0
    match = _FM.match(text)
    if match:
        offset = match.end()
        for line in match.group(1).splitlines():
            key, _, value = line.partition(":")
            key = key.strip()
            if key == "name":
                name = value.strip()
            elif key == "description":
                description = value.strip()
    return name, description, offset


def _scan_skills_dir(directory: Path, origin: str = "工作区") -> dict[str, Skill]:
    """扫一个技能目录：{名字: Skill}。坏文件跳过，同名后扫到者胜。"""
    found: dict[str, Skill] = {}
    if not directory.is_dir():
        return found
    for path in sorted(directory.glob(f"*/{SKILL_FILE}")):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        name, description, _ = _parse_frontmatter(text)
        skill_name = name or path.parent.name  # 缺省用目录名
        found[skill_name] = Skill(name=skill_name, description=description, path=path, origin=origin)
    return found


def load_builtin_skills() -> list[Skill]:
    """随包分发的内置技能（v0.6.1）。目录缺失/为空返回空（零开销）。"""
    found = _scan_skills_dir(BUILTIN_SKILLS_DIR, "内置")
    return [found[name] for name in sorted(found)]


def load_skills(workspace: Path) -> list[Skill]:
    """内置技能 + 用户级 ~/.mini-agent/skills/ + 工作区 .mini-agent/skills/*/SKILL.md。

    同名覆盖：工作区胜用户级胜内置。所有技能入口（loop 系统提示、/skills、
    /skill、补全）都经由此函数，单点保证三级都可见；插件经 merged_skills
    再叠一层（插件胜工作区，合成顺序：内置 < 用户级 < 工作区 < 插件）。
    """
    by_name = _scan_skills_dir(BUILTIN_SKILLS_DIR, "内置")  # "builtin" 变量重名避免
    by_name.update(_scan_skills_dir(USER_SKILLS_DIR, "用户级"))
    by_name.update(_scan_skills_dir(workspace / SKILLS_DIR))
    return [by_name[key] for key in sorted(by_name)]


def prompt_index(skills: list[Skill]) -> str:
    """系统提示里的技能索引：一行一个，模型据此决定是否 skill_read。无技能返回空。"""
    if not skills:
        return ""
    lines = ["# 可用技能（skill_read <name> 拉取方法论后再动手）"]
    for skill in skills:
        desc = f"：{skill.description}" if skill.description else ""
        lines.append(f"- {skill.name}{desc}")
    return "\n".join(lines)


def find_skill(skills: list[Skill], name: str) -> Skill | None:
    """按名字找技能；找不到返回 None（技能正文里可能有引用，调用方自行提示）。"""
    lowered = name.strip().lower()
    for skill in skills:
        if skill.name.lower() == lowered:
            return skill
    return None


def build_skill_prompt(name: str, task: str) -> str:
    """/skill 命令的提示词：先加载再按方法论执行（纯函数，便于单测）。"""
    task = task.strip()
    mission = f"任务：{task}" if task else "当前没有附带具体任务：先读技能，若上下文里已有待办就按它处理；没有则向我确认要做什么"
    return (
        f"请先用 skill_read 读取技能「{name}」的方法论，然后严格按它的步骤与约定执行。\n"
        f"{mission}")


def mcp_prompt_index(mcp) -> str:
    """MCP 服务器提示词的技能索引段：与本地技能同一张索引，名字带 <server>/ 前缀。

    mcp 是 MCPManager；无提示词返回空串。用户与模型都不需要分清
    「本地 SKILL.md」和「服务器 prompts」——同一个 skill_read 入口。
    """
    specs = mcp.all_prompt_specs() if mcp is not None else []
    if not specs:
        return ""
    lines = ["# 服务器提示词（同上，skill_read 拉取；名字为 <服务器>/<提示词>）"]
    for spec in specs:
        desc = f"：{spec['description']}" if spec.get("description") else ""
        lines.append(f"- {spec['name']}{desc}")
    return "\n".join(lines)
