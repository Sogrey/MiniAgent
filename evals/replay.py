"""轨迹回放：把 evals/traces/<id>/ 的 transcript.jsonl 渲染成人类可读的执行时间线。

用法：
  python -m evals.replay t005          回放最近一次 t005 的轨迹
  python -m evals.replay --list        列出全部已归档轨迹
  python -m evals.replay t005 --tools  只看工具调用序列（更快扫轨迹）
  python -m evals.replay t005 --repro  打印失败复现命令

轨迹来源：evals.run 在任务失败时自动归档（--keep-traces 强制全部归档）。
归档内容：task.json（题目）、verdict.json（判定）、sandbox/（终态文件，不含 .mini-agent）、
transcript.jsonl（事件流）、checkpoints.jsonl（写操作记录）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TRACES_DIR = ROOT / "evals" / "traces"

MARKS = {"user": "▶", "assistant": "✻", "tool": "·", "hook": "⌁"}
WIDE = 100


def load_trace(trace_id: str) -> Path | None:
    path = TRACES_DIR / trace_id
    return path if path.is_dir() else None


def list_traces() -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    if not TRACES_DIR.is_dir():
        return rows
    for path in sorted(TRACES_DIR.iterdir()):
        if not path.is_dir():
            continue
        verdict_file = path / "verdict.json"
        try:
            verdict = json.loads(verdict_file.read_text(encoding="utf-8"))
            mark = "PASS" if verdict.get("ok") else "FAIL"
            info = (f"{mark} · {verdict.get('turns', '?')}轮 · "
                    f"{verdict.get('tokens', 0)}tok · {verdict.get('detail', '')[:40]}")
        except (OSError, json.JSONDecodeError):
            info = "（无判定记录）"
        rows.append((path.name, info))
    return rows


def _shorten(text: str, limit: int) -> str:
    text = " ".join(str(text).split())  # 折叠空白（jsonl 里的内容多为单行）
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _load_events(trace: Path) -> list[dict]:
    """transcript 事件 + checkpoints 写操作记录，按时间戳合并成一条时间线。"""
    events: list[dict] = []
    transcript = trace / "transcript.jsonl"
    if transcript.is_file():
        for raw in transcript.read_text(encoding="utf-8").splitlines():
            if not raw.strip():
                continue
            try:
                events.append(json.loads(raw))
            except json.JSONDecodeError:
                continue
    checkpoint_log = trace / "checkpoints.jsonl"
    if checkpoint_log.is_file():
        for raw in checkpoint_log.read_text(encoding="utf-8").splitlines():
            if not raw.strip():
                continue
            try:
                record = json.loads(raw)   # 记录无 type 字段，补上后与事件流同路渲染
                record.setdefault("type", "checkpoint")
                events.append(record)
            except json.JSONDecodeError:
                continue
    events.sort(key=lambda e: e.get("ts", 0))
    return events


def render(trace: Path, tools_only: bool = False) -> str:
    """transcript.jsonl → 时间线文本。未知事件类型原样显示 type + 摘要。"""
    verdict = {}
    verdict_file = trace / "verdict.json"
    if verdict_file.is_file():
        verdict = json.loads(verdict_file.read_text(encoding="utf-8"))

    lines: list[str] = []
    lines.append(f"── 轨迹 {trace.name} ──")
    lines.append(f"判定：{'PASS' if verdict.get('ok') else 'FAIL'}  {verdict.get('detail', '')}")
    lines.append(f"轮数 {verdict.get('turns', '?')} · tokens {verdict.get('tokens', 0)} · "
                 f"耗时 {verdict.get('elapsed', '?')}s")
    prompt_file = trace / "task.json"
    if prompt_file.is_file():
        task = json.loads(prompt_file.read_text(encoding="utf-8"))
        lines.append(f"题目：{_shorten(task.get('prompt', ''), WIDE)}")
    lines.append("")

    if not (trace / "transcript.jsonl").is_file():
        lines.append("（找不到 transcript.jsonl——旧版本轨迹或离线任务）")
        return "\n".join(lines)

    for event in _load_events(trace):
        etype = event.get("type", "?")
        if etype == "user":
            lines.append(f"{MARKS['user']} 用户   {_shorten(event.get('content', ''), WIDE)}")
        elif etype == "assistant":
            thinking = "（思考）" if event.get("reasoning") else ""
            text = _shorten(event.get("content") or "", WIDE)
            calls = event.get("tool_calls") or []
            if (text or not calls) and not tools_only:
                lines.append(f"{MARKS['assistant']} 模型   {thinking}{text}")
            for call in calls:
                fn = call.get("function", {})
                args = _shorten(fn.get("arguments", ""), 70)
                lines.append(f"{MARKS['assistant']} 调用   {fn.get('name', '?')}({args})")
        elif etype == "tool_result":
            ok_mark = "✓" if event.get("ok") else "✗"
            preview = _shorten(event.get("preview", ""), WIDE - 14)
            lines.append(f"  {MARKS['tool']} {ok_mark}     {preview}")
        elif etype == "hook":
            lines.append(f"{MARKS['hook']} 钩子   {event.get('event', '')} exit={event.get('exit_code', '?')} "
                         f"{_shorten(event.get('stderr') or event.get('stdout') or '', 60)}")
        elif etype == "hook_stop_continue":
            lines.append(f"{MARKS['hook']} 钩子   Stop 拦截后继续修：{_shorten(event.get('hint', ''), WIDE - 20)}")
        elif etype == "checkpoint":
            rel = str(event.get("path", "")).replace("\\", "/")
            if "/" in rel:
                rel = rel.rsplit("/", 1)[-1]
            lines.append(f"  ✎ 检查点 #{event.get('seq', '?')} 写 {rel}")
        elif etype == "rewind":
            lines.append(f"  ↺ 回滚   回到第 {event.get('turn', '?')} 轮")
        elif etype == "compact":
            lines.append(f"  ⇲ 压缩   {event.get('before_tokens', '?')} → {event.get('after_tokens', '?')} tok")
        else:
            lines.append(f"  - [{etype}] {_shorten(json.dumps(event, ensure_ascii=False), 70)}")
    return "\n".join(lines)


def repro_command(trace: Path) -> str:
    """失败复现：同一题重跑 + 保留轨迹。"""
    return f"python -X utf8 -m evals.run {trace.name} --keep-traces"


def main(argv: list[str]) -> int:
    args = [a for a in argv if not a.startswith("--")]
    if not args:
        rows = list_traces()
        if not rows:
            print("（暂无归档轨迹：失败任务自动保留，或跑 run --keep-traces）")
            return 0
        print(f"已归档轨迹（{len(rows)}，evals/traces/）：")
        for name, info in rows:
            print(f"  {name:<8} {info}")
        return 0

    trace_id = args[0]
    trace = load_trace(trace_id)
    if trace is None:
        print(f"没有轨迹 {trace_id}（用 --list 查看；失败任务自动归档，或 --keep-traces 强制）")
        return 1

    if "--repro" in argv:
        print(repro_command(trace))
        return 0

    tools_only = "--tools" in argv
    print(render(trace, tools_only=tools_only))
    verdict_ok = False
    verdict_file = trace / "verdict.json"
    if verdict_file.is_file():
        verdict_ok = bool(json.loads(verdict_file.read_text(encoding="utf-8")).get("ok"))
    if not verdict_ok:
        print(f"\n复现：{repro_command(trace)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
