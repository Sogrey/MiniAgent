"""文件命令：.mini-agent/commands/*.md 加载为自定义斜杠命令。

团队约定（部署流程、发布检查单、周报模板）不再需要改代码——放一个 markdown
文件就是一条命令。格式：

    ---
    description: 部署到指定环境
    ---

    请把 {env} 环境部署到最新版本。步骤：
    1. 拉取 main 并打 tag
    2. ...

frontmatter 只有 description 一个字段；正文是发给模型的提示词模板，
未识别的 {xxx} 占位符替换为用户传入的对应位置参数（$1、$2 …），
没有传参就清空。

与内置命令同名时内置优先（防止文件命令覆盖系统行为）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .commands import Command

COMMANDS_DIR = ".mini-agent/commands"

_FM = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.DOTALL)


@dataclass(frozen=True)
class FileCommand:
    name: str  # /deploy
    description: str
    template: str  # 正文，含 {xxx} 占位符
    path: Path


def load_file_commands(workspace: Path) -> list[FileCommand]:
    """扫描 .mini-agent/commands/*.md。目录不存在返回空列表。"""
    directory = workspace / COMMANDS_DIR
    if not directory.is_dir():
        return []
    commands: list[FileCommand] = []
    for path in sorted(directory.glob("*.md")):
        text = path.read_text(encoding="utf-8", errors="replace")
        description = ""
        match = _FM.match(text)
        if match:
            for line in match.group(1).splitlines():
                key, _, value = line.partition(":")
                if key.strip() == "description":
                    description = value.strip()
            text = text[match.end():]
        commands.append(FileCommand(
            name="/" + path.stem,
            description=description or path.stem,
            template=text.strip(),
            path=path,
        ))
    return commands


def expand_template(command: FileCommand, args: str) -> str:
    """把模板里的 {xxx} 换成实参。

    规则：按空格拆位置参数，依序填模板中出现的占位符（按首次出现顺序）。
    未匹配到实参的占位符清空。这比严格的命名参数简单，但足够团队命令用。
    """
    parts = args.split()
    placeholders = []
    seen: set[str] = set()
    for name in re.findall(r"\{([a-zA-Z_][\w]*)\}", command.template):
        if name not in seen:
            seen.add(name)
            placeholders.append(name)
    values = dict(zip(placeholders, parts))
    out = command.template
    for key, value in values.items():
        out = out.replace("{" + key + "}", value)
    return re.sub(r"\{[a-zA-Z_][\w]*\}", "", out)


def to_slash_command(file_command: FileCommand) -> Command:
    """适配补全菜单的 Command 结构。"""
    return Command(
        name=file_command.name,
        usage=f"{file_command.name} {file_command.name[1:].upper()}参数"
        if "{" in file_command.template else file_command.name,
        desc=file_command.description,
    )
