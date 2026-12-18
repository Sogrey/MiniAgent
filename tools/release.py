"""发版半自动脚本（方案 A，2026-12-13）：机械步代码化，判断步留给模型/人。

对应 DEV-STATUS「提交与发版规则」的 SOP：
 - --check        只读体检：分支/工作区/版本号两处一致性（pyproject dynamic 化）/与远端分叉/最近 tag
 - --bump X.Y.Z   版本号两处同步（pyproject 动态取）+ 全量测试 + 打印文档要用的基线数字
 - --tag          版本一致 + 测试绿 + 工作区干净后打 tag vX.Y.Z（发版提交由人/模型先做好）
- --push         SOP 推送：checkout main → merge dev → push main --tags → checkout dev → push dev；
                 每步失败即停，最后用 git ls-remote 比对远端 SHA 验证推送成功（不检测 CI 部署）

确定性步骤全部脚本化；README/status/roadmap/DEV-STATUS 四件套文档仍由模型/人写
（措辞与取舍是判断步）。Windows 下建议 python -X utf8 tools/release.py …
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GREEN_MARKER = ROOT / ".temp" / "release-green.json"  # 测试全绿指纹（.temp 已 gitignore）

# 版本号两处（v0.8.2 起：pyproject 改 dynamic 从 __init__.py 取，不再手写
# 静态 version 字段——B 阶段版本单一来源收官）：文件 → (提取正则, 替换模板)
VERSION_PATTERNS = {
    "agmind/__init__.py": (re.compile(r'__version__ = "([^"]+)"'), '__version__ = "{}"'),
    "agmind/mcp.py": (re.compile(r'"version": "([^"]+)"'), '"version": "{}"'),
}

# pyproject dynamic 声明（写入/校验用；release.py 首此迁移时补写）
DYNAMIC_VERSION_BLOCK = (
    "[tool.setuptools.dynamic]\nversion = { attr = \"agmind.__version__\" }\n"
)

SEMVER = re.compile(r"^\d+\.\d+\.\d+$")

# README 双语徽章：--bump 顺带同步（v0.6.8 发版复盘：手工改 4 处 badge 易漏）
BADGE_VERSION = re.compile(r"version-\d+\.\d+\.\d+-olive\.svg")
BADGE_TESTS = re.compile(r"tests-\d+%20passing-brightgreen\.svg")
BADGE_FILES = ("README.md", "README.en.md")

# status.md 模块行数表的描述映射：--bump 直接生成可粘贴文本块（根治手工搬运/链式编辑事故）
MODULE_DESC = {
    "loop.py": "Agent Loop、系统提示词、审批、钩子接入、Stop 门禁、中断续跑   ← 编排心脏",
    "tools.py": "15 个工具 + JSON Schema + 按配置门控（gated）",
    "cli.py": "命令行与 REPL、斜杠命令分发、--init 厂商向导、--resume 就地拦截、/provider 交互切换、清单缓存与 /model status",
    "editor.py": "输入框（边框、原始键事件、补全、历史、软折行）",
    "mcp.py": "MCP 客户端（stdio + StreamableHTTP、动态注册、生命周期）",
    "session.py": "JSONL 事件日志、快照、检查点、列表/fork",
    "tui.py": "终端输出层（banner、工具树形合并、思考直显、执行期转圈、footer、状态栏、diff 着色视图）",
    "hooks.py": "生命周期钩子（5 事件、退出码语义、零开销）",
    "config.py": "配置加载（用户级/工作区按字段合并 + 厂商解析 + --init 写盘）",
    "policy.py": "权限决策、路径沙箱、项目级规则、危险命令分级",
    "memory.py": "跨对话长期记忆（MEMORY.md + 每日日志 + 归并遗忘）",
    "providers.py": "厂商预设、多厂商配置合并、模型清单缓存与 /models 清单拉取",
    "menu.py": "终端单选菜单（↑↓/回车/Esc/键入序号/视口滚动；非终端退回编号输入）",
    "plugins.py": "插件（manifest + 五积木聚合：commands/skills/hooks/mcp/权限）",
    "markdown.py": "流式 Markdown 渲染",
    "theme.py": "颜色、CJK 宽字符、折行、路径中间省略",
    "context.py": "token 估算、截断、压缩（含辅助模型摘要底稿）、协议清理",
    "llm.py": "双协议模型客户端（OpenAI Chat Completions / Anthropic Messages，SSE / tool_calls / 主备 fallbacks）",
    "commands.py": "斜杠命令表与补全（子序列模糊匹配）",
    "skills.py": "技能渐进披露（内置兑底库 + 用户级 + 工作区索引 + skill_read）",
    "subagent.py": "子代理（explore/review/research/write 四角色、白名单工具、轮数预算、审查模型分工、worktree 并行编排）",
    "worktree.py": "git worktree 隔离：可写子代理沙箱、副本改动收集、冲突判定与合并、清理",
    "websearch.py": "网页搜索引擎层（bing HTML 解析 / searxng JSON / custom 模板+字段映射，零 key 默认可用）",
    "modelmeta.py": "模型元数据（经典规格内置表 + config.model_meta 字段级覆盖、族前缀、溯源）",
    "openclaw.py": "OpenClaw 迁移（openclaw.json JSON5 解析 → providers/model_meta/默认模型 一键导入用户级配置）",
    "highlight.py": "代码块语法高亮（py/js/ts/json/bash/diff，diff 为行级语义着色）",
    "filecommands.py": ".agmind/commands 文件命令加载",
    "__init__.py": "包入口（版本号单一来源之一）",
    "__main__.py": "python -m agmind 入口",
}


def run(cmd: list[str], cwd: Path = ROOT) -> tuple[int, str]:
    """跑命令：返回 (exit_code, 合并后的输出)。不抛异常，由调用方判断。"""
    proc = subprocess.run(
        cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    return proc.returncode, out.strip()


def read_versions(root: Path = ROOT) -> dict[str, str | None]:
    """读版本号两处的当前值（pyproject 已 dynamic 化）；缺失为 None。"""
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
        blockers.append("版本号两处不一致（--bump 可修复）")
    else:
        print(f"[check] 版本号两处一致：{next(v for v in versions.values() if v)}"
              "（pyproject 已 dynamic 化，从 __init__.py 取）")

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
        ran = re.search(r"Ran (\d+) tests?", out)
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


def replace_badges(root: Path, version: str, tests_count: int) -> int:
    """README 双语徽章同步（version + tests）；返回更新文件数，异常模式缺失不阻塞。"""
    updated = 0
    for rel in BADGE_FILES:
        path = root / rel
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        new_text = BADGE_VERSION.sub(f"version-{version}-olive.svg", text)
        new_text = BADGE_TESTS.sub(f"tests-{tests_count}%20passing-brightgreen.svg", new_text)
        if new_text != text:
            path.write_text(new_text, encoding="utf-8")
            updated += 1
    return updated


def runner_counts(root: Path = ROOT) -> tuple[int, dict[str, int]]:
    """跑一次 unittest discover -v，解析每模块真实用例数（v0.6.8 复盘：
    def test_ 静态计数会被重名覆盖，与 runner 差 3——只认 runner 实测）。"""
    code, out = run([sys.executable, "-X", "utf8", "-m", "unittest", "discover", "-s", "tests", "-v"], root)
    per_module: dict[str, int] = {}
    for m in re.finditer(r"\((?:tests\.)?(test_\w+)\.", out):
        per_module[m.group(1)] = per_module.get(m.group(1), 0) + 1
    ran = re.search(r"Ran (\d+) tests?", out)
    total = int(ran.group(1)) if ran else sum(per_module.values())
    return total, per_module


def module_table(root: Path = ROOT) -> str:
    """生成 status.md 模块行数表整块文本（描述映射固化，可粘贴，不手工拼）。"""
    lines = ["agmind/"]
    unknown = []
    for path in sorted((root / "agmind").glob("*.py"), key=lambda p: -len(p.read_text(encoding="utf-8").splitlines())):
        name = path.name
        count = len(path.read_text(encoding="utf-8").splitlines())
        desc = MODULE_DESC.get(name)
        if desc is None:
            unknown.append(name)
            desc = "（新模块：请补描述）"
        pad = max(1, 16 - len(name) - 1)
        lines.append("  " + name + " " * pad + f"{count} 行  {desc}")
    if unknown:
        lines.append(f"  （未在 MODULE_DESC 里的模块：{', '.join(unknown)}）")
    return "\n".join(lines)


def code_fingerprint(root: Path = ROOT) -> str:
    """代码内容指纹：agmind/tests/evals 全部 .py + pyproject——
    tag/push 判断「自上次全绿后代码是否变过」，变了才重跑测试。"""
    h = hashlib.sha256()
    for base in ("agmind", "tests", "evals"):
        for p in sorted((root / base).rglob("*.py")):
            if "__pycache__" in p.parts:
                continue
            h.update(p.relative_to(root).as_posix().encode())
            h.update(p.read_bytes())
    h.update((root / "pyproject.toml").read_bytes())
    # evals fixtures 是回放测试的直接输入（tests/test_evals.py 读它），必须进指纹；
    # 但只扫 fixtures/——evals/ 下的报告与 traces 是运行产物，进来会把缓存变成每次重跑
    for p in sorted((root / "evals" / "fixtures").glob("*.json")):
        h.update(p.relative_to(root).as_posix().encode())
        h.update(p.read_bytes())
    return h.hexdigest()[:16]


def _read_green_marker(root: Path = ROOT) -> dict | None:
    try:
        return json.loads((root / ".temp" / "release-green.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _write_green_marker(root: Path, version: str, total: int = 0) -> None:
    try:
        (root / ".temp").mkdir(exist_ok=True)
        (root / ".temp" / "release-green.json").write_text(
            json.dumps({"version": version, "fingerprint": code_fingerprint(root),
                        "total": total, "ts": time.strftime("%Y-%m-%d %H:%M:%S")}), encoding="utf-8")
    except OSError:
        pass  # 标记写不进去只是退化成每次重跑测试


def run_full_tests(root: Path = ROOT, version: str = "", force: bool = False) -> tuple[bool, int]:
    """全量测试 + 全绿指纹缓存：代码指纹与版本号未变且非 force 则复用上次结果。"""
    marker = _read_green_marker(root)
    if not force and marker and marker.get("fingerprint") == code_fingerprint(root) \
            and marker.get("version") == version:
        print(f"[tests] 代码指纹未变且版本一致，复用 {marker.get('ts', '?')} 的全绿结果（--force-tests 可强制重跑）")
        return True, int(marker.get("total") or 0)
    code, out = run([sys.executable, "-X", "utf8", "-m", "unittest", "discover", "-s", "tests"], root)
    ran = re.search(r"Ran (\d+) tests?", out)
    total = int(ran.group(1)) if ran else 0
    if code != 0:
        print(out[-1500:])  # 失败时回传输出尾部，免得另花一轮全量重跑去定位
        return False, total
    _write_green_marker(root, version, total)
    return True, total


def bump(root: Path = ROOT, version: str = "", skip_tests: bool = False) -> int:
    """版本号两处同步（pyproject 动态取）+ 测试 + 打印基线数字。失败不改文件（先检后写）。"""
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
        print("[bump] 写入后两处不一致，请手工检查（这就是 --check 的用途）")
        return 1
    first_old = next(v for v in old_versions.values() if v)
    print(f"[bump] 版本号两处已同步（pyproject 动态取）：{first_old} → {version}")

    total = 0
    if not skip_tests:
        print("[bump] 跑全量测试 …")
        ok_tests, total = run_full_tests(root, version)
        if not ok_tests:
            print("[bump] 测试未全绿。版本号已改未提交：修复后重跑 --bump，或 git checkout 撤销两处版本号。")
            return 1
        print(f"[bump] 测试 {total} 例全绿")
        replaced = replace_badges(root, version, total)
        print(f"[bump] README 双语徽章已同步（{replaced} 个文件）")

    print("\n[bump] 文档基线数字（runner 实测，写 README/status/DEV-STATUS 直接引用）：")
    _, per_module = runner_counts(root)
    for name, count in sorted(per_module.items()):
        print(f"  {name}: {count} 例")
    print("\n[bump] status.md 模块行数表（整块可粘贴，替换 ``` 围栏内内容）：")
    print(module_table(root))
    print(f"\n[bump] 完成。下一步：写 docs 四件套（README 双语/status/roadmap/DEV-STATUS）→ 提交 → --tag {version} → --push")
    return 0


def _require_release_state(root: Path, version: str, force_tests: bool = False) -> list[str]:
    """tag/push 前置检查，返回阻塞项。测试用全绿指纹缓存：代码未变则复用。"""
    blockers: list[str] = []
    branch = git_branch(root)
    if branch != "dev":
        blockers.append(f"当前在 {branch or '?'} 分支，SOP 要求在 dev 上打 tag/推送")
    if git_dirty(root):
        blockers.append("工作区不干净（发版提交没做完？）")
    ok, versions = versions_consistent(root)
    if not ok:
        blockers.append("版本号两处不一致（--bump 可修复）")
    elif version and versions and next(v for v in versions.values() if v) != version:
        blockers.append(f"版本号两处 = {next(v for v in versions.values() if v)}，与参数 {version} 不一致")
    tests_ok, _ = run_full_tests(root, version, force=force_tests)
    if not tests_ok:
        blockers.append("测试未全绿（tag/push 前必须全绿）")
    return blockers


def tag(root: Path = ROOT, version: str = "", force_tests: bool = False) -> int:
    if not SEMVER.match(version):
        print(f"[tag] 版本号必须是 X.Y.Z 数字格式，当前：{version!r}")
        return 1
    blockers = _require_release_state(root, version, force_tests=force_tests)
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


def push(root: Path = ROOT, version: str = "", force_tests: bool = False) -> int:
    """SOP 推送 + 推送成功检测（ls-remote 比对 SHA，不检测 CI 部署）。失败即停。"""
    blockers = _require_release_state(root, version, force_tests=force_tests)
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
        (["git", "merge", "--no-ff", "dev"], "merge dev（--no-ff 保证 main 每版本一个 merge 节点）"),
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
    print(f"\n[push] v{version} 发版推送完成并已验证远端。发版后冒烟：python -m agmind --version / --list-models 真实端点。")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="agmind 发版半自动脚本（方案 A）")
    parser.add_argument("--check", action="store_true", help="只读体检：分支/工作区/版本一致/分叉；--with-tests 附带测试")
    parser.add_argument("--with-tests", action="store_true", help="--check 时附带跑全量测试")
    parser.add_argument("--bump", metavar="X.Y.Z", help="版本号两处同步（pyproject 动态取）+ 测试 + 打印基线数字")
    parser.add_argument("--skip-tests", action="store_true", help="--bump 时跳过测试（迭代用）")
    parser.add_argument("--tag", metavar="X.Y.Z", help="打 tag vX.Y.Z（前置：发版提交完成、测试绿）")
    parser.add_argument("--push", metavar="X.Y.Z", help="SOP 推送 main+tag+dev 并验证远端 SHA")
    parser.add_argument("--force-tests", action="store_true", help="tag/push 强制重跑全量测试（默认代码指纹未变则复用全绿结果）")
    args = parser.parse_args(argv)

    if args.check:
        return check(with_tests=args.with_tests)
    if args.bump:
        return bump(version=args.bump, skip_tests=args.skip_tests)
    if args.tag:
        return tag(version=args.tag, force_tests=args.force_tests)
    if args.push:
        return push(version=args.push, force_tests=args.force_tests)
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
