"""git worktree 隔离：可写子代理的沙箱与合并面（roadmap 定稿方案）。

设计要点（对齐 roadmap 二期「worktree 并行」条目）：
- 每个可写子代理一份 git worktree 副本，落在工作区 ``.agmind/tmp/worktrees/`` 下，
  子代理的所有写操作只影响副本，主工作区零风险；
- 合并由主代理显式驱动（merge_worktree 工具）：逐文件经主会话检查点，
  /undo 可回滚；目标文件在基线之后被主工作区动过的一律列为冲突，
  不自动 rebase（「主代理审查合并」策略，冲突交回主代理手工处理）；
- 非 git 工作区（或工作区不是仓库顶层、仓库无提交）不做 worktree，
  并行派工降级回串行现状（调用方 subagent.run_parallel_subagents 处理）。

零依赖：全部走 subprocess 调 git，不引入第三方库。
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

# 相对主工作区的 worktree 根目录（.agmind 已在 tools.SKIP_DIRS，不会污染 list_files/grep）
WORKTREE_REL = Path(".agmind/tmp/worktrees")

# 合并报告里单个冲突文件附带的内容预览行数上限（冲突不自动合并，预览仅供主代理决策）
_CONFLICT_PREVIEW_LINES = 40


class WorktreeError(Exception):
    """worktree 操作失败（git 缺失/命令失败），调用方转成可读工具错误。"""


def _git(args: list[str], cwd: Path, binary: bool = False) -> subprocess.CompletedProcess:
    """跑一条 git 命令。binary=True 直接返回原始字节（git show 场景，避免文本解码歧义）。"""
    try:
        return subprocess.run(
            ["git"] + args,
            cwd=str(cwd),
            capture_output=True,
            **({} if binary else {"text": True, "encoding": "utf-8", "errors": "replace"}),
        )
    except OSError as exc:  # git 不在 PATH 等
        raise WorktreeError(f"无法执行 git（未安装或不在 PATH）: {exc}") from exc


def _git_text(args: list[str], cwd: Path) -> str:
    proc = _git(args, cwd)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise WorktreeError(f"git {' '.join(args[:2])} 失败: {err[:300]}")
    return proc.stdout or ""


def is_parallel_ready(workspace: Path) -> bool:
    """工作区是否具备 worktree 派工条件：git 仓库 + 工作区为仓库顶层 + 已有提交。

    子目录场景（工作区在仓库内部但非顶层）路径无法一一映射回主工作区，不做并行。
    """
    proc = _git(["rev-parse", "--show-toplevel"], workspace)
    if proc.returncode != 0 or not (proc.stdout or "").strip():
        return False
    if Path(proc.stdout.strip()).resolve() != workspace.resolve():
        return False
    return _git(["rev-parse", "HEAD"], workspace).returncode == 0


def create_worktree(workspace: Path, name: str) -> tuple[Path, str, str]:
    """建一个隔离副本，返回 (副本路径, 分支名, 基线提交)。

    基线 = 创建时的 HEAD：此后主工作区的任何新改动都不在副本里，
    合并时的冲突判定以基线为准（见 merge_changes）。
    注意：须在单线程段调用（并发 git worktree add 会争锁），并行段只跑子代理。
    """
    root = workspace / WORKTREE_REL
    root.mkdir(parents=True, exist_ok=True)
    path = (root / name).resolve()
    if path.exists():
        raise WorktreeError(f"worktree 路径已存在: {path}")
    branch = f"agmind/{name}"
    try:
        _git_text(["worktree", "add", "--quiet", "-b", branch, str(path), "HEAD"], workspace)
    except WorktreeError:
        # 半创建状态（分支建了目录没建全等）尽力回滚，避免污染下次同名创建
        _best_effort(["worktree", "prune"], workspace)
        _best_effort(["branch", "-D", branch], workspace)
        raise
    base = _git_text(["rev-parse", "HEAD"], path).strip()
    return path, branch, base


# --------------------------------------------------------------------------
# 改动收集：副本里发生了什么
# --------------------------------------------------------------------------

_KIND_LABEL = {"add": "新增", "modify": "修改", "delete": "删除"}


@dataclass
class FileChange:
    rel: str            # 相对仓库根的路径（主工作区与副本一一对应）
    kind: str           # add / modify / delete
    content: bytes      # 副本里的新内容（add/modify；delete 为空）


def _strip_porcelain_path(raw: str) -> str:
    """porcelain 行的路径段：去引号（git 会对含特殊字符路径加引号转义）。"""
    raw = raw.strip()
    if raw.startswith('"') and raw.endswith('"'):
        raw = raw[1:-1]
    return raw


def collect_changes(worktree: Path) -> list[FileChange]:
    """收集副本相对基线的全部改动（未暂存 + 未跟踪）。

    分类以工作区状态列（Y）为准：M=修改 D=删除 ??=新文件；子代理不跑 git add/commit，
    暂存态不会出现，出现其他状态码按 Y 列归类，无法识别的跳过并在 diff 报告里自然可见。
    """
    out = _git_text(["status", "--porcelain", "-uall", "--no-renames"], worktree)
    changes: list[FileChange] = []
    for line in out.splitlines():
        if len(line) < 4:
            continue
        xy, raw_path = line[:2], line[3:]
        rel = _strip_porcelain_path(raw_path)
        if not rel or rel.startswith(".git"):
            continue
        target = worktree / rel
        if "D" in xy:  # 删除（含暂存删除 D/
            changes.append(FileChange(rel, "delete", b""))
        elif xy == "??":  # 未跟踪新文件
            if target.is_file():
                changes.append(FileChange(rel, "add", target.read_bytes()))
        elif "M" in xy or "A" in xy:  # 修改 / 已暂存新增
            if target.is_file():
                changes.append(FileChange(rel, "modify", target.read_bytes()))
        # 其余状态码（T 类型变更等）罕见：跳过，diff 报告可见提醒人工关注
    return changes


def diff_report(worktree: Path, changes: list[FileChange], budget: int = 3_000) -> str:
    """给主代理的审查材料：文件清单 + diff 正文（含新文件内容），截断到 budget 字符。"""
    lines = [f"- { _KIND_LABEL[c.kind] } {c.rel}" for c in changes]
    parts = ["# 改动文件" + ("" if changes else "（无改动）")]
    if changes:
        parts.append("\n".join(lines))
    body = diff_report_head(worktree)
    adds = [c for c in changes if c.kind == "add"]
    if adds:
        body += "\n\n# 新文件内容\n"
        for c in adds:
            try:
                text = c.content.decode("utf-8", "replace")
            except Exception:  # noqa: BLE001 - 解码兜底
                text = f"<{len(c.content)} 字节二进制>"
            body += f"\n## {c.rel}\n{text}\n"
    if body:
        parts.append(body[:budget] + ("\n…（diff 已截断，完整内容在副本里）" if len(body) > budget else ""))
    return "\n".join(parts)


def diff_report_head(worktree: Path) -> str:
    proc = _git(["diff", "HEAD", "--no-color"], worktree)
    return proc.stdout or ""


# --------------------------------------------------------------------------
# 合并：副本 → 主工作区
# --------------------------------------------------------------------------

def _unmodified_since_head(workspace: Path, rel: str) -> bool:
    """主工作区该文件当前是否与 HEAD 一致（基线后未被动过）。

    刻意用 git diff 判定而不是字节比对：git 自带 eol/attribute 归一，
    autocrlf 环境下工作区 CRLF 与仓库 LF 不会假冲突（Windows 真机首跑发现）。
    """
    proc = _git(["diff", "--quiet", "HEAD", "--", rel], workspace)
    return proc.returncode == 0


def merge_changes(
    changes: list[FileChange],
    workspace: Path,
    session,
) -> dict:
    """把副本改动应用到主工作区。返回 {"applied": [...], "conflicts": [...], "report": str}。

    冲突判定（不自动 rebase）：
    - modify/delete：主工作区该文件在基线（HEAD）之后被动过（git diff 判定）→冲突；
    - add：主工作区已存在同名文件 → 冲突。
    冲突文件不应用（保持主工作区原样），其余文件照常应用；每个应用都先经主会话
    检查点，/undo 可回滚到合并前状态。
    受限文件（目标越出工作区）一律拒绝应用。
    """
    applied: list[str] = []
    conflicts: list[str] = []
    for change in changes:
        target = (workspace / change.rel).resolve()
        # 防御：合并目标必须仍在工作区内（worktree 建立后配置变化等极端场景）
        try:
            target.relative_to(workspace.resolve())
        except ValueError:
            conflicts.append(f"{change.rel}（目标路径越出工作区，拒绝应用）")
            continue
        if change.kind == "add":
            if target.exists():
                conflicts.append(_conflict_line(change, "主工作区已存在同名文件"))
                continue
            session.checkpoint(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(change.content)
        elif change.kind == "modify":
            if not target.exists():
                conflicts.append(_conflict_line(change, "主工作区已删除该文件"))
                continue
            if not _unmodified_since_head(workspace, change.rel):
                conflicts.append(
                    _conflict_line(change, "基线之后主工作区已改动，需人工合并")
                    + "\n# 副本内容预览（供手工合并参考）：\n" + _preview(change.content)
                )
                continue
            session.checkpoint(target)
            target.write_bytes(change.content)
        else:  # delete
            if not target.exists():
                applied.append(f"{_KIND_LABEL['delete']} {change.rel}（主工作区已无该文件，跳过）")
                continue
            if not _unmodified_since_head(workspace, change.rel):
                conflicts.append(_conflict_line(change, "基线之后主工作区已改动，删除不自动应用"))
                continue
            session.checkpoint(target)
            target.unlink()
        applied.append(f"{_KIND_LABEL[change.kind]} {change.rel}")
        session.mark_read(target)
    report = ["# 合并结果"]
    report.append(f"应用 {len(applied)} 项：\n" + "\n".join(f"- {a}" for a in applied) if applied else "无应用项")
    if conflicts:
        report.append("\n冲突（未应用，需人工处理）：\n" + "\n".join(f"- {c}" for c in conflicts))
    return {"applied": applied, "conflicts": conflicts, "report": "\n".join(report)}


def _conflict_line(change: FileChange, reason: str) -> str:
    return f"{change.rel}（{reason}）"


def _preview(content: bytes) -> str:
    try:
        text = content.decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return f"<{len(content)} 字节二进制>"
    lines = text.splitlines()
    if len(lines) > _CONFLICT_PREVIEW_LINES:
        lines = lines[:_CONFLICT_PREVIEW_LINES] + [f"…（另 {len(lines) - _CONFLICT_PREVIEW_LINES} 行）"]
    return "\n".join(lines)


# --------------------------------------------------------------------------
# 清理
# --------------------------------------------------------------------------

def _best_effort(args: list[str], workspace: Path) -> None:
    try:
        _git(args, workspace)
    except WorktreeError:
        pass


def remove_worktree(workspace: Path, worktree: Path, branch: str) -> str:
    """删副本与分支（尽力而为，失败不抛：留在原地不碍事，prune 会兜底回收）。"""
    _best_effort(["worktree", "remove", "--force", str(worktree)], workspace)
    _best_effort(["branch", "-D", branch], workspace)
    _best_effort(["worktree", "prune"], workspace)
    return f"已清理副本 {worktree}（分支 {branch}）"
