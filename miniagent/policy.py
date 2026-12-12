"""权限与路径沙箱：所有工具调用必须先过这里。

决策顺序（与 Claude Code 的 deny > ask > allow 一致）：
1. 硬拒绝（不可逆的系统级破坏、命中敏感文件）——任何模式都不放行
2. 高风险（强推、硬重置、管道执行远程脚本、发布）——即使 --yes 也要逐次确认
3. 只读工具 + 工作区内 —— 直接放行
4. 写工具 / shell —— read_only 拒绝；auto_approve 放行；否则询问
"""
from __future__ import annotations

import fnmatch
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


@dataclass
class Decision:
    allowed: bool
    requires_approval: bool = False
    reason: str = ""
    hard_deny: bool = False
    high_risk: bool = False


class Policy:
    READ_TOOLS = {"read_file", "list_files", "grep", "memory_read", "task", "skill_read"}  # task = 只读子代理派工；skill_read = 只读技法文档
    WEB_TOOLS = {"web_fetch"}  # 只读网络：URL 边界在工具内部校验（协议/本地地址）
    WRITE_TOOLS = {"write_file", "edit_file"}
    SHELL_TOOLS = {"run_shell"}
    STATE_TOOLS = {"todo_write", "memory_append"}  # 低风险内部状态：记忆追加只写 .mini-agent/memory/

    def __init__(
        self,
        workspace: Path,
        read_only: bool = False,
        auto_approve: bool = False,
        allow_outside_workspace: bool = False,
        deny_globs: list[str] | None = None,
    ) -> None:
        self.workspace = workspace.resolve()
        self.read_only = read_only
        self.auto_approve = auto_approve
        self.allow_outside_workspace = allow_outside_workspace
        self.deny_globs = deny_globs or []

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
        if tool in self.WRITE_TOOLS:
            return self._check_write(tool, args)
        if tool in self.SHELL_TOOLS:
            return self._check_shell(args)
        if tool in self.READ_TOOLS:
            return self._check_read(tool, args)
        if tool in self.WEB_TOOLS:
            # 只读 GET；协议与本地地址校验在 web_fetch 内部完成
            return Decision(True)
        if tool in self.STATE_TOOLS:
            return Decision(True)
        return Decision(False, reason=f"未注册的工具: {tool}", hard_deny=True)

    # ---------- 分类检查 ----------

    def _check_read(self, tool: str, args: dict) -> Decision:
        raw = args.get("path") or args.get("pattern") or "."
        path = self.resolve(str(raw))
        denied = self.match_deny(path)
        if denied:
            return Decision(
                False,
                reason=f"命中敏感路径规则 {denied}，拒绝读取（如需放行请修改 .agent/config.json 的 deny_globs）",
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

    def _check_write(self, tool: str, args: dict) -> Decision:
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
        if self.auto_approve:
            return Decision(True)
        return Decision(True, requires_approval=True, reason="文件将被修改")

    def _check_shell(self, args: dict) -> Decision:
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
        return f"{tool}  {str(args)[:120]}"
