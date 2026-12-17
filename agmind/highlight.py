"""极简语法高亮：只认代码块里最常见的几类记号，够用就好。

原则：
- 逐行着色，不跨行（多行字符串/块注释按行处理，宁可少亮一点，也不串色）；
- 分词用一条带命名分组的正则，从左到右扫描，字符串里的关键字不会被误判；
- 不改变任何字符，只给片段挂样式。
"""
from __future__ import annotations

import re

from . import theme

FAMILIES = {
    "py": "python", "python": "python", "python3": "python",
    "js": "javascript", "javascript": "javascript", "jsx": "javascript",
    "ts": "typescript", "typescript": "typescript", "tsx": "typescript",
    "json": "json", "jsonc": "json",
    "sh": "bash", "shell": "bash", "bash": "bash", "zsh": "bash", "console": "bash",
    "diff": "diff", "patch": "diff", "udiff": "diff",
}

PY_KEYWORDS = (
    "def class return if elif else for while in not and or is import from as with "
    "try except finally raise yield await async lambda pass break continue global "
    "nonlocal assert del None True False self"
).split()

JS_KEYWORDS = (
    "const let var function return if else for while class new import export from "
    "async await try catch throw typeof instanceof this super null undefined true "
    "false switch case default break continue do of in delete void yield static get set"
).split()

BASH_KEYWORDS = (
    "if then else elif fi for in do done case esac while until function return "
    "export local echo printf exit source alias"
).split()

_PY = re.compile(
    r"(?P<comment>#.*$)"
    r"|(?P<string>(?:[rbufRBUF]{0,2})(?:'''[^']*'''|\"\"\"[^\"]*\"\"\"|'[^']*'|\"[^\"]*\"))"
    r"|(?P<decorator>@[A-Za-z_][\w.]*)"
    r"|(?P<number>\b(?:0[xX][0-9a-fA-F]+|\d+\.?\d*(?:[eE][+-]?\d+)?)\b)"
    r"|(?P<keyword>\b(?:" + "|".join(PY_KEYWORDS) + r")\b)"
    r"|(?P<function>\b[A-Za-z_]\w*(?=\())"
)

_JS = re.compile(
    r"(?P<comment>//.*$|/\*.*?\*/)"
    r"|(?P<string>`[^`]*`|'[^']*'|\"[^\"]*\")"
    r"|(?P<number>\b\d+\.?\d*\b)"
    r"|(?P<keyword>\b(?:" + "|".join(JS_KEYWORDS) + r")\b)"
    r"|(?P<function>\b[A-Za-z_$][\w$]*(?=\())"
)

_JSON = re.compile(
    r"(?P<key>\"[^\"]*\"(?=\s*:))"
    r"|(?P<string>\"[^\"]*\")"
    r"|(?P<number>-?\b\d+\.?\d*(?:[eE][+-]?\d+)?\b)"
    r"|(?P<keyword>\b(?:true|false|null)\b)"
)

_BASH = re.compile(
    r"(?P<comment>(?<!\S)#.*$)"
    r"|(?P<string>'[^']*'|\"[^\"]*\")"
    r"|(?P<variable>\$\{?[A-Za-z_]\w*\}?)"
    r"|(?P<keyword>\b(?:" + "|".join(BASH_KEYWORDS) + r")\b)"
)

# unified diff：整行分类（替代逐词分词）——diff 的语义就是行级的。
# 顺序敏感：--- / +++ 必须先于单个 - / +；meta 类头行（diff --git / index 等）不冲突。
_DIFF = re.compile(
    r"(?P<metaline>^(?:diff\s|index\s|new file mode|deleted file mode|old mode|new mode|"
    r"similarity index|dissimilarity index|rename from|rename to|copy from|copy to).*$)"
    r"|(?P<oldfile>^---.*$)"
    r"|(?P<newfile>^\+\+\+.*$)"
    r"|(?P<hunk>^@@.*$)"
    r"|(?P<added>^\+.*)"
    r"|(?P<removed>^-.*)"
    r"|(?P<nonewline>^\\.*$)"
)

_RULES = {
    "python": _PY,
    "javascript": _JS,
    "typescript": _JS,
    "json": _JSON,
    "bash": _BASH,
    "diff": _DIFF,
}

_STYLES = {
    "comment": theme.GREY,
    "string": theme.GREEN,
    "number": theme.YELLOW,
    "keyword": theme.MAGENTA,
    "function": theme.CYAN,
    "decorator": theme.YELLOW,
    "variable": theme.CYAN,
    "key": theme.CYAN,
    # diff 家族：新增绿 / 删除红 / hunk 青 / 文件头加粗 / 元信息灰
    "metaline": theme.GREY,
    "oldfile": theme.BOLD + theme.RED,
    "newfile": theme.BOLD + theme.GREEN,
    "hunk": theme.CYAN,
    "added": theme.GREEN,
    "removed": theme.RED,
    "nonewline": theme.GREY,
}


def family(lang: str) -> str:
    return FAMILIES.get((lang or "").strip().lower(), "")


def supports(lang: str) -> bool:
    return family(lang) in _RULES


def highlight_line(text: str, lang: str) -> list[theme.Token]:
    """把一行代码切成带样式的片段。不支持的语言原样返回。"""
    rule = _RULES.get(family(lang))
    if not rule or not text:
        return [(text, ())]

    tokens: list[theme.Token] = []
    pos = 0
    for match in rule.finditer(text):
        if match.start() > pos:
            tokens.append((text[pos : match.start()], ()))
        kind = match.lastgroup or ""
        tokens.append((match.group(0), _STYLES.get(kind, ())))
        pos = match.end()
        if kind == "comment":
            break
    if pos < len(text):
        tokens.append((text[pos:], ()))
    return tokens or [(text, ())]
