"""权限与路径沙箱：所有工具调用必须先过这里。

决策顺序（与 Claude Code 的 deny > ask > allow 一致）：
1. 硬拒绝（不可逆的系统级破坏、命中敏感文件）——任何模式都不放行
2. 高风险（强推、硬重置、管道执行远程脚本、发布）——即使 --yes 也要逐次确认
3. 只读工具 + 工作区内 —— 直接放行
4. 写工具 / shell —— read_only 拒绝；auto_approve 放行；否则询问

项目级权限规则（v0.4.4，团队约定 clone 即生效，不改代码）：
`.agmind/settings.json` 的 `permissions.allow / deny`，条目格式 `"工具名 附加样式"`
（如 `"run_shell *git push*"`、`"edit_file src/**"`、`"read_file *.env"`；
只写工具名则匹配该工具全部调用）。附加样式是 fnmatch 通配，对路径类工具
匹配路径、对 shell 匹配命令原文。deny 优先于 allow；项目规则不越过内置硬拒绝
（不能拿 allow 放行 rm -rf）。
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

HARD_DENY_PATTERNS = [
    r"\brm\s+-[a-z]*r[a-z]*f[a-z]*\s+/(?:\s|$)",
    r"\brm\s+-[a-z]*f[a-z]*r[a-z]*\s+/(?:\s|$)",
    r"\bformat\s+[a-zA-Z]:",
    r"\bdel\s+/[sfq].*[a-zA-Z]:\\\s*$",
    r"Remove-Item[^\n]*-Recurse[^\n]*-Force[^\n]*[a-zA-Z]:\\\s*$",
    r"\bmkfs(\.\w+)?\b",
    r"\bdiskpart\b",
    r"\bshutdown\b",
    r"\breboot\b",
    r":\(\)\s*\{\s*:\|:&\s*\};:",  # fork bomb
]

HIGH_RISK_PATTERNS = [
    r"git\s+push\b.*(--force|-f)\b",
    r"git\s+reset\s+--hard\b",
    r"git\s+clean\s+-[a-z]*f",
    r"(curl|wget|iwr|Invoke-WebRequest)[^\n|]*\|\s*(bash|sh|pwsh|powershell|iex|Invoke-Expression)",
    r"\b(npm|pnpm|yarn)\s+publish\b",
    r"\b(kubectl|helm)\s+(delete|uninstall|rollout\s+undo)\b",
    r"\bterraform\s+(apply|destroy)\b",
    r"\bdocker\s+(rm|rmi|system\s+prune)\b",
]

SECRET_READ_HINTS = [
    r"(cat|type|Get-Content|gc|more)\s+[^\n]*\.env\b",
    r"(cat|type|Get-Content)\s+[^\n]*(id_rsa|\.pem|\.key)\b",
]

SETTINGS_FILE = ".agmind/settings.json"


def load_permissions(workspace: Path) -> tuple[list[str], list[str]]:
    """读项目级权限规则：返回 (allow, deny) 条目列表（"工具名 附加样式"）。

    文件不存在/解析失败/字段非列表都静默返回空——团队规则是增量能力
    不是阻塞项；格式错误不拖垮启动。
    """
    path = workspace / SETTINGS_FILE
    if not path.is_file():
        return [], []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return [], []
    perms = data.get("permissions") if isinstance(data, dict) else None
    if not isinstance(perms, dict):
        return [], []
    allow = [str(x) for x in perms.get("allow", []) if isinstance(x, str)] if isinstance(perms.get("allow", []), list) else []
    deny = [str(x) for x in perms.get("deny", []) if isinstance(x, str)] if isinstance(perms.get("deny", []), list) else []
    return allow, deny


def _rule_matches(rule: str, tool: str, subject: str) -> bool:
    """规则格式 `"工具名 附加样式"` 或裸 `"工具名"`。

    工具名本身支持 fnmatch 通配（`mcp__demo__*` 整组放行/禁用外部服务器工具），
    附加样式匹配路径（路径类工具）或命令原文（shell）。
    """
    rule = rule.strip()
    if not rule:
        return False
    parts = rule.split(None, 1)
    name = parts[0].lower()
    if not fnmatch.fnmatch(tool.lower(), name):
        return False
    if len(parts) == 1:
        return True  # 只写工具名 = 命中的全部调用
    return fnmatch.fnmatch(subject, parts[1].strip())


@dataclass
class Decision:
    allowed: bool
    requires_approval: bool = False
    reason: str = ""
    hard_deny: bool = False
    high_risk: bool = False


class Policy:
    READ_TOOLS = {"read_file", "list_files", "grep", "memory_read", "task", "skill_read"}  # task = 只读子代理派工；skill_read = 只读技法文档
    WEB_TOOLS = {"web_fetch", "web_search"}  # 只读网络：URL 边界在工具内部校验（协议/本地地址）；web_search 端点来自用户配置，模型只传 query
    MCP_PREFIX = "mcp__"  # 外部服务器工具：跑在用户机器上的外部代码，默认逐次确认（项目权限可放行）
    WRITE_TOOLS = {"write_file", "edit_file"}
    SHELL_TOOLS = {"run_shell"}
    STATE_TOOLS = {"todo_write", "memory_append"}  # 低风险内部状态：记忆追加只写 .agmind/memory/

    def __init__(
        self,
        workspace: Path,
        read_only: bool = False,
        auto_approve: bool = False,
        allow_outside_workspace: bool = False,
        deny_globs: list[str] | None = None,
        allow_rules: list[str] | None = None,
        deny_rules: list[str] | None = None,
    ) -> None:
        self.workspace = workspace.resolve()
        self.read_only = read_only
        self.auto_approve = auto_approve
        self.allow_outside_workspace = allow_outside_workspace
        self.deny_globs = deny_globs or []
        # 项目级权限规则：加载失败静默为空（团队规则是增量能力不是阻塞项）
        if allow_rules is None or deny_rules is None:
            loaded_allow, loaded_deny = load_permissions(self.workspace)
            self.allow_rules = allow_rules if allow_rules is not None else loaded_allow
            self.deny_rules = deny_rules if deny_rules is not None else loaded_deny
        else:
            self.allow_rules = allow_rules
            self.deny_rules = deny_rules

    # ---------- 路径 ----------

    def resolve(self, raw: str) -> Path:
        path = Path(os.path.expandvars(os.path.expanduser(str(raw))))
        if not path.is_absolute():
            path = self.workspace / path
        # 用 resolve 消解 .. 与符号链接，避免逃逸
        return path.resolve()

    def is_inside(self, path: Path) -> bool:
        try:
            path.relative_to(self.workspace)
            return True
        except ValueError:
            return False

    def match_deny(self, path: Path) -> str:
        try:
            rel = path.relative_to(self.workspace).as_posix()
        except ValueError:
            rel = path.as_posix()
        candidates = {rel, path.name}
        for pattern in self.deny_globs:
            for cand in candidates:
                if fnmatch.fnmatch(cand, pattern) or fnmatch.fnmatch("/" + cand, pattern):
                    return pattern
        return ""

    # ---------- 主入口 ----------

    def check(self, tool: str, args: dict) -> Decision:
        # 项目级规则：deny 优先于 allow；但 allow 不越过内置硬拒绝与只读模式
        subject = str(args.get("path") or args.get("command") or args.get("pattern") or "")
        for rule in self.deny_rules:
            if _rule_matches(rule, tool, subject):
                # hard_deny=True：终局拒绝，Approver（含 auto/--yes）不可放行。
                # 修复（v0.5.5，t029 评测题发现）：原先 hard_deny=False 且未设
                # requires_approval，Approver 把它当"无需确认"直接放行——
                # 项目 deny 墙在真实 loop 里从未生效过（单测只测了 policy 层）
                return Decision(
                    False,
                    reason=f"命中项目权限规则 deny: {rule}（.agmind/settings.json）",
                    hard_deny=True,
                )
        rule_allowed = any(_rule_matches(rule, tool, subject) for rule in self.allow_rules)

        if tool in self.WRITE_TOOLS:
            return self._check_write(tool, args, rule_allowed)
        if tool in self.SHELL_TOOLS:
            return self._check_shell(args, rule_allowed)
        if tool == "merge_worktree":
            # worktree 合并：把子代理副本改动写进主工作区，与写文件同级门禁
            # （--yes/project allow 可免逐次确认；只读模式硬拒——沙箱合并也是写）
            if self.read_only:
                return Decision(False, reason="只读/计划模式：不合并子代理副本", hard_deny=True)
            if rule_allowed or self.auto_approve:
                return Decision(True)
            return Decision(True, requires_approval=True, reason="将把子代理副本的改动合并进主工作区（可 /undo）")
        if tool in self.READ_TOOLS:
            return self._check_read(tool, args, rule_allowed)
        if tool in self.WEB_TOOLS:
            # 只读 GET；协议与本地地址校验在 web_fetch 内部完成
            return Decision(True)
        if tool.startswith(self.MCP_PREFIX):
            # 外部服务器工具：不管只读与 否都逐次确认（项目权限 allow 可放行，
            # deny 可整组禁掉某服务器）
            if self.read_only:
                return Decision(False, reason="只读/计划模式：不接入 MCP 外部工具", hard_deny=True)
            if rule_allowed:
                return Decision(True)
            if self.auto_approve:
                return Decision(True)
            return Decision(True, requires_approval=True, reason="MCP 外部工具调用，需确认")
        if tool in self.STATE_TOOLS:
            return Decision(True)
        return Decision(False, reason=f"未注册的工具: {tool}", hard_deny=True)

    # ---------- 分类检查 ----------

    def _check_read(self, tool: str, args: dict, rule_allowed: bool = False) -> Decision:
        raw = args.get("path") or args.get("pattern") or "."
        path = self.resolve(str(raw))
        denied = self.match_deny(path)
        if denied:
            return Decision(
                False,
                reason=f"命中敏感路径规则 {denied}，拒绝读取（如需放行请修改配置文件的 deny_globs）",
                hard_deny=True,
            )
        if not self.is_inside(path):
            if not self.allow_outside_workspace:
                return Decision(
                    False,
                    reason=f"路径在工作区外: {path}（可用 --allow-outside 或配置放行）",
                    hard_deny=True,
                )
            return Decision(True, requires_approval=True, reason="工作区外读取")
        return Decision(True)

    def _check_write(self, tool: str, args: dict, rule_allowed: bool = False) -> Decision:
        path = self.resolve(str(args.get("path", "")))  
        denied = self.match_deny(path)
        if denied:
            return Decision(False, reason=f"命中敏感路径规则 {denied}", hard_deny=True)
        if self.read_only:
            return Decision(False, reason="当前为只读/计划模式，禁止写入", hard_deny=True)
        outside = not self.is_inside(path)
        if outside and not self.allow_outside_workspace:
            return Decision(
                False,
                reason=f"拒绝写入工作区外文件: {path}",
                hard_deny=True,
            )
        if outside:
            return Decision(True, requires_approval=True, reason="工作区外写入")
        if rule_allowed:
            return Decision(True)  # 项目规则 allow：跳过逐次询问
        if self.auto_approve:
            return Decision(True)
        return Decision(True, requires_approval=True, reason="文件将被修改")

    def _check_shell(self, args: dict, rule_allowed: bool = False) -> Decision:
        command = str(args.get("command", ""))
        for pattern in HARD_DENY_PATTERNS:
            if re.search(pattern, command, re.IGNORECASE):
                return Decision(
                    False,
                    reason=f"命中硬拒绝规则（不可逆系统操作）: {pattern}",
                    hard_deny=True,
                )
        for pattern in SECRET_READ_HINTS:
            if re.search(pattern, command, re.IGNORECASE):
                return Decision(False, reason="疑似读取密钥文件，已拒绝", hard_deny=True)
        for pattern in HIGH_RISK_PATTERNS:
            if re.search(pattern, command, re.IGNORECASE):
                return Decision(
                    True,
                    requires_approval=True,
                    reason=f"高风险命令，需逐次确认: {pattern}",
                    high_risk=True,
                )
        if self.read_only:
            # 只读模式下仍允许明显只读的命令，其余拒绝
            if not re.match(
                r"^\s*(ls|dir|pwd|cd|git\s+(status|diff|log|show|branch)|"
                r"(npm|pnpm|yarn)\s+(test|run\s+test)|pytest|rg|grep|findstr|"
                r"Get-ChildItem|Get-Content|Select-String|node\s+-v|python\s+--version)\b",
                command,
            ):
                return Decision(False, reason="只读模式：命令不在白名单", hard_deny=True)
            return Decision(True)
        if rule_allowed:
            return Decision(True)  # 项目规则 allow：跳过逐次询问（高风险已在前面上方拦住）
        if self.auto_approve:
            return Decision(True)
        return Decision(True, requires_approval=True, reason="将执行 shell 命令")

    # ---------- 展示 ----------

    @staticmethod
    def describe(tool: str, args: dict) -> str:
        if tool in ("read_file", "write_file", "edit_file", "list_files", "grep"):
            return f"{tool}  {args.get('path', args.get('pattern', ''))}"
        if tool == "run_shell":
            cmd = str(args.get("command", "")).replace("\n", " ")
            return f"run_shell  {cmd[:160]}"
        if tool == "todo_write":
            return "todo_write  (更新任务清单)"
        if tool == "merge_worktree":
            return f"merge_worktree  {args.get('id', '')} ({args.get('action', 'apply')})"
        return f"{tool}  {str(args)[:120]}"
