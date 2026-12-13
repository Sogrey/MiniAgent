"""发版半自动脚本（方案 A，2026-12-13）：机械步代码化，判断步留给模型/人。

对应 DEV-STATUS「提交与发版规则」的 SOP：
- --check        只读体检：分支/工作区/版本号三处一致性/与远端分叉/最近 tag
- --bump X.Y.Z   版本号三处同步 + 全量测试 + 打印文档要用的基线数字
- --tag          版本一致 + 测试绿 + 工作区干净后打 tag vX.Y.Z（发版提交由人/模型先做好）
- --push         SOP 推送：checkout main → merge dev → push main --tags → checkout dev → push dev；
                 每步失败即停，最后用 git ls-remote 比对远端 SHA 验证推送成功（不检测 CI 部署）

确定性步骤全部脚本化；README/status/roadmap/DEV-STATUS 四件套文档仍由模型/人写
（措辞与取舍是判断步）。Windows 下建议 python -X utf8 tools/release.py …
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 版本号三处：文件 → (提取正则, 替换模板)
VERSION_PATTERNS = {
    "pyproject.toml": (re.compile(r'version = "([^"]+)"'), 'version = "{}"'),
    "miniagent/__init__.py": (re.compile(r'__version__ = "([^"]+)"'), '__version__ = "{}"'),
    "miniagent/mcp.py": (re.compile(r'"version": "([^"]+)"'), '"version": "{}"'),
}

SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


def run(cmd: list[str], cwd: Path = ROOT) -> tuple[int, str]:
    """跑命令：返回 (exit_code, 合并后的输出)。不抛异常，由调用方判断。"""
    proc = subprocess.run(
        cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    return proc.returncode, out.strip()


def read_versions(root: Path = ROOT) -> dict[str, str | None]:
    """读版本号三处的当前值；缺失为 None。"""
    versions: dict[str, str | None] = {}
    for rel, (pattern, _) in VERSION_PATTERNS.items():
        path = root / rel
        match = pattern.search(path.read_text(encoding="utf-8")) if path.is_file() else None
        versions[rel] = match.group(1) if match else None
    return versions


def versions_consistent(root: Path = ROOT) -> tuple[bool, dict[str, str | None]]:
    versions = read_versions(root)
    values = set(versions.values())
    return len(values) == 1 and None not in values, versions


def git_branch(root: Path = ROOT) -> str:
    code, out = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], root)
    return out if code == 0 else ""


def git_dirty(root: Path = ROOT) -> list[str]:
    code, out = run(["git", "status", "--porcelain"], root)
    return [line for line in out.splitlines() if line.strip()] if code == 0 else []


def git_ahead_behind(branch: str, root: Path = ROOT) -> tuple[int, int] | None:
    """本地分支相对 origin/<branch> 的 (ahead, behind)；无远端跟踪返回 None。"""
    code, out = run(["git", "rev-list", "--left-right", "--count", f"origin/{branch}...{branch}"], root)
    if code != 0:
        return None
    parts = out.split()
    if len(parts) != 2:
        return None
    behind, ahead = int(parts[0]), int(parts[1])  # 左列 = origin 独有（落后），右列 = 本地独有（领先）
    return ahead, behind


def last_tag(root: Path = ROOT) -> str:
    code, out = run(["git", "describe", "--tags", "--abbrev=0"], root)
    return out if code == 0 else "（无）"


def check(root: Path = ROOT, with_tests: bool = False) -> int:
    """只读体检，不发版。返回 0 = 可以发版，1 = 有阻塞项。"""
    blockers: list[str] = []
    branch = git_branch(root)
    print(f"[check] 当前分支：{branch}（SOP 要求在 dev 上发版）")
    if branch != "dev":
        blockers.append(f"当前在 {branch or '?'} 分支，SOP 要求 dev")

    dirty = git_dirty(root)
    if dirty:
        blockers.append(f"工作区不干净（{len(dirty)} 个改动，需先提交/清理）")
        for line in dirty[:10]:
            print(f"  {line}")
    else:
        print("[check] 工作区干净")

    ok, versions = versions_consistent(root)
    for rel, value in versions.items():
        print(f"[check] {rel}: {value}")
    if not ok:
        blockers.append("版本号三处不一致（--bump 可修复）")
    else:
        print(f"[check] 版本号三处一致：{next(v for v in versions.values() if v)}")

    for branch_name in ("dev", "main"):
        ab = git_ahead_behind(branch_name, root)
        if ab is None:
            print(f"[check] {branch_name}: 无 origin/{branch_name} 跟踪（首次推送前正常）")
        else:
            ahead, behind = ab
            mark = "（未推送）" if ahead else ""
            print(f"[check] {branch_name} 领先 origin {ahead} / 落后 {behind}{mark}")
    print(f"[check] 最近 tag：{last_tag(root)}")

    if with_tests:
        code, out = run([sys.executable, "-X", "utf8", "-m", "unittest", "discover", "-s", "tests"], root)
        ran = re.search(r"Ran (\d+) tests", out)
        status = "OK" if code == 0 else "FAILED"
        print(f"[check] 测试：{ran.group(1) if ran else '?'} 例 {status}")
        if code != 0:
            blockers.append("测试未全绿")

    if blockers:
        print("\n[check] 阻塞项：")
        for item in blockers:
            print(f"  - {item}")
        return 1
    print("\n[check] 通过：具备发版条件。")
    return 0


def bump(root: Path = ROOT, version: str = "", skip_tests: bool = False) -> int:
    """版本号三处同步 + 测试 + 打印基线数字。失败不改文件（先检后写）。"""
    if not SEMVER.match(version):
        print(f"[bump] 版本号必须是 X.Y.Z 数字格式，当前：{version!r}")
        return 1
    dirty = git_dirty(root)
    if dirty:
        print("[bump] 工作区不干净，先提交/清理再 bump（避免把无关改动混进发版提交）：")
        for line in dirty[:10]:
            print(f"  {line}")
        return 1

    old_versions = read_versions(root)

    # 逐个替换，异常即把已改的文件回滚为旧版本号
    changed: list[tuple[Path, str]] = []
    try:
        for rel, (pattern, template) in VERSION_PATTERNS.items():
            path = root / rel
            text = path.read_text(encoding="utf-8")
            new_text, count = pattern.subn(template.format(version), text)
            if count != 1:
                raise RuntimeError(f"{rel} 里版本号模式命中 {count} 次（应为 1）")
            path.write_text(new_text, encoding="utf-8")
            changed.append((path, pattern.sub(lambda _m, t=old_versions[rel]: template.format(t or ""), text)))
    except Exception as exc:  # noqa: BLE001
        for path, old_text in changed:
            path.write_text(old_text, encoding="utf-8")
        print(f"[bump] 替换失败已回滚：{exc}")
        return 1

    ok, versions = versions_consistent(root)
    if not ok:
        print("[bump] 写入后三处不一致，请手工检查（这就是 --check 的用途）")
        return 1
    print(f"[bump] 版本号三处已同步：{old_versions['pyproject.toml']} → {version}")

    if not skip_tests:
        print("[bump] 跑全量测试 …")
        code, out = run([sys.executable, "-X", "utf8", "-m", "unittest", "discover", "-s", "tests"], root)
        ran = re.search(r"Ran (\d+) tests", out)
        total = ran.group(1) if ran else "?"
        if code != 0:
            print(f"[bump] 测试未全绿（{total} 例）。版本号已改未提交：修复后重跑 --bump，或 git checkout 撤销三处版本号。")
            print(out[-1500:])
            return 1
        print(f"[bump] 测试 {total} 例全绿")

    print("\n[bump] 文档基线数字（写 README/status/DEV-STATUS 时直接引用）：")
    for path in sorted((root / "tests").glob("test_*.py")):
        count = len(re.findall(r"def test_", path.read_text(encoding="utf-8")))
        print(f"  {path.name}: {count} 例（def test_ 静态计数）")
    print("  模块行数：")
    for path in sorted((root / "miniagent").glob("*.py")):
        lines = len(path.read_text(encoding="utf-8").splitlines())
        print(f"  {path.name}: {lines} 行")
    print(f"\n[bump] 完成。下一步：写 docs 四件套（README 双语/status/roadmap/DEV-STATUS）→ 提交 → --tag {version} → --push")
    return 0


def _require_release_state(root: Path, version: str) -> list[str]:
    """tag/push 前置检查，返回阻塞项。"""
    blockers: list[str] = []
    branch = git_branch(root)
    if branch != "dev":
        blockers.append(f"当前在 {branch or '?'} 分支，SOP 要求在 dev 上打 tag/推送")
    if git_dirty(root):
        blockers.append("工作区不干净（发版提交没做完？）")
    ok, versions = versions_consistent(root)
    if not ok:
        blockers.append("版本号三处不一致")
    elif version and versions and next(v for v in versions.values() if v) != version:
        blockers.append(f"版本号三处 = {next(v for v in versions.values() if v)}，与参数 {version} 不一致")
    code, out = run([sys.executable, "-X", "utf8", "-m", "unittest", "discover", "-s", "tests"], root)
    if code != 0:
        blockers.append("测试未全绿（tag/push 前必须全绿）")
    return blockers


def tag(root: Path = ROOT, version: str = "") -> int:
    if not SEMVER.match(version):
        print(f"[tag] 版本号必须是 X.Y.Z 数字格式，当前：{version!r}")
        return 1
    blockers = _require_release_state(root, version)
    if blockers:
        print("[tag] 阻塞项：")
        for item in blockers:
            print(f"  - {item}")
        return 1
    tag_name = f"v{version}"
    code, out = run(["git", "tag", tag_name], root)
    if code != 0:
        print(f"[tag] 打 tag 失败：{out}")
        return 1
    print(f"[tag] 已打 {tag_name}。下一步：--push {version} 推送 main + tag + dev（推送后自动验证远端 SHA）")
    return 0


def remote_sha(root: Path, ref: str) -> str:
    """远端引用的当前 SHA；不存在返回空串。"""
    code, out = run(["git", "ls-remote", "origin", ref], root)
    if code != 0 or not out:
        return ""
    return out.split()[0]


def local_sha(root: Path, ref: str) -> str:
    code, out = run(["git", "rev-parse", ref], root)
    return out if code == 0 else ""


def push(root: Path = ROOT, version: str = "") -> int:
    """SOP 推送 + 推送成功检测（ls-remote 比对 SHA，不检测 CI 部署）。失败即停。"""
    blockers = _require_release_state(root, version)
    if blockers:
        print("[push] 阻塞项：")
        for item in blockers:
            print(f"  - {item}")
        return 1
    tag_name = f"v{version}"
    if not local_sha(root, tag_name):
        print(f"[push] 本地没有 {tag_name}，先 --tag {version}")
        return 1

    steps = [
        (["git", "checkout", "main"], "切到 main"),
        (["git", "merge", "dev"], "merge dev"),
        (["git", "push", "origin", "main", "--tags"], "推送 main + tags"),
        (["git", "checkout", "dev"], "切回 dev"),
        (["git", "push", "origin", "dev"], "推送 dev"),
    ]
    for cmd, desc in steps:
        code, out = run(cmd, root)
        tail = out.splitlines()[-3:] if out else []
        print(f"[push] {desc}: {'OK' if code == 0 else 'FAILED'}")
        for line in tail:
            print(f"    {line}")
        if code != 0:
            branch = git_branch(root)
            print(f"\n[push] 在「{desc}」一步失败，已停止（当前分支 {branch}）。")
            if "merge" in desc:
                print("[push] 若是冲突：git merge --abort 后解决冲突重试。")
            print("[push] 网络类失败：确认网络后重跑 --push（已推送的部分不会重复推）。")
            return 1

    # 推送成功检测：远端 SHA 必须与本地一致
    checks = [
        ("refs/heads/main", local_sha(root, "main")),
        ("refs/heads/dev", local_sha(root, "dev")),
        (f"refs/tags/{tag_name}", local_sha(root, tag_name)),
    ]
    failed = False
    print("\n[push] 推送成功检测（远端 SHA 比对，不检测 CI 部署）：")
    for ref, expected in checks:
        actual = remote_sha(root, ref)
        ok = bool(actual) and actual == expected
        print(f"  {ref}: {'OK' if ok else 'MISMATCH'}（远端 {actual[:12] or '不存在'} / 本地 {expected[:12]}）")
        failed = failed or not ok
    if failed:
        print("\n[push] 推送结果不一致：检查网络/权限后重跑 --push（幂等，已上去的不会重复）。")
        return 1
    print(f"\n[push] v{version} 发版推送完成并已验证远端。发版后冒烟：python -m miniagent --version / --list-models 真实端点。")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MiniAgent 发版半自动脚本（方案 A）")
    parser.add_argument("--check", action="store_true", help="只读体检：分支/工作区/版本一致/分叉；--with-tests 附带测试")
    parser.add_argument("--with-tests", action="store_true", help="--check 时附带跑全量测试")
    parser.add_argument("--bump", metavar="X.Y.Z", help="版本号三处同步 + 测试 + 打印基线数字")
    parser.add_argument("--skip-tests", action="store_true", help="--bump 时跳过测试（迭代用）")
    parser.add_argument("--tag", metavar="X.Y.Z", help="打 tag vX.Y.Z（前置：发版提交完成、测试绿）")
    parser.add_argument("--push", metavar="X.Y.Z", help="SOP 推送 main+tag+dev 并验证远端 SHA")
    args = parser.parse_args(argv)

    if args.check:
        return check(with_tests=args.with_tests)
    if args.bump:
        return bump(version=args.bump, skip_tests=args.skip_tests)
    if args.tag:
        return tag(version=args.tag)
    if args.push:
        return push(version=args.push)
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
