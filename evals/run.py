"""评测 runner：把 evals/tasks/*.json 变成通过率报告。

两类评测：
1. e2e（默认）：真实 API 驱动完整 AgentLoop，测端到端能力（慢、波动、花钱）
2. --offline：仅跑 check.type 以 "fx_" 开头的确定性任务（不调模型，秒级）

任务 JSON 结构：
  id/category/difficulty/prompt
  fixture: {"文件名": "内容", ...}      评测前写入沙箱
  files_ok: {"文件名": {"contains": [...], "not_contains": [...], "equals": ...}}  磁盘判定
  check:   {"type": "text_contains_all", "values": [...]}  回答文本判定
  check:   {"type": "text_contains_any", "values": [...]}
  check:   {"type": "text_not_contains", "values": [...]}  模型回答里不准出现（只查 assistant 文本，按行跳过范围陈述）
  check:   {"type": "shell_ok", "command": "..."}          exit 0 即通过
  source: 题目出处

用法：
  python -m evals.run                    # e2e 全量（真实 API）
  python -m evals.run t007 t012          # 只跑指定任务
  python -m evals.run --offline          # 确定性子集，不调模型
  python -m evals.run --validate         # harness 离线自检：任务规格/判定可装配，不跑模型
  python -m evals.run --record t007      # e2e 跑并录制 LLM 轨迹到 evals/fixtures/<id>.llm.json
  python -m evals.run --replay           # 回放子集：有 fixture 的任务离线重放（工具真实执行），
                                         # 评测编排层回归，无 API 可跑、可进 CI
  python -m evals.run --report only.json # 只重跑上次失败的
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from miniagent.config import Config  # noqa: E402
from miniagent.llm import LLMError, LLMResponse  # noqa: E402
from miniagent.loop import AgentLoop, Approver  # noqa: E402
from miniagent.session import Session  # noqa: E402

TASKS_DIR = ROOT / "evals" / "tasks"
FIXTURES_DIR = ROOT / "evals" / "fixtures"
REPORT_PATH = ROOT / "evals" / "last_report.json"

KNOWN_CHECKS = {"all", "files", "shell_ok", "text_contains_all", "text_contains_any", "text_not_contains"}


# ---------- 环境 ----------

def prepare_fixture(task: dict, sandbox: Path) -> None:
    """按 fixture 准备沙箱文件。"""
    for name, content in (task.get("fixture") or {}).items():
        target = sandbox / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


def build_env(task: dict, sandbox: Path) -> Config:
    """按 fixture 准备沙箱，返回该沙箱的 Config。"""
    prepare_fixture(task, sandbox)
    cfg = Config.load(sandbox, {}, config_path=ROOT / "config.json")
    cfg.session_root = sandbox / ".mini-agent" / "sessions"
    cfg.workspace = sandbox
    cfg.auto_approve = True          # 评测不开交互审批
    cfg.stream = False               # 更稳，丢包率低
    cfg.max_turns = task.get("max_turns", 12)
    return cfg


class _Capture:
    """收集 console 事件（工具反馈可用）；最终回答另从 messages 取——
    非流式模式下 loop 不走 console.text，只有 events 不可靠。"""

    def __init__(self) -> None:
        self.parts: list[str] = []

    def text(self, chunk): self.parts.append(str(chunk))
    def reasoning(self, chunk): pass
    def tool_call(self, name, desc): self.parts.append(f"[{name}]")
    def tool_result(self, ok, summary): self.parts.append(str(summary))
    def info(self, text): self.parts.append(str(text))
    def error(self, text): self.parts.append(str(text))
    def hook_hint(self, text): self.parts.append(str(text))


def answer_text(messages: list[dict], capture: _Capture | None) -> str:
    """最终回答文本：所有 assistant 文本 + 工具反馈，任一命中即算。"""
    chunks = [str(m.get("content") or "") for m in messages if m.get("role") == "assistant"]
    return "\n".join(chunks + ["".join(capture.parts) if capture else ""])


def assistant_text(messages: list[dict], capture: _Capture | None) -> str:
    """只看模型自己说的话（不含工具反馈，避免工具摘要里的文件名干扰反向判定）。"""
    chunks = [str(m.get("content") or "") for m in messages if m.get("role") == "assistant"]
    if not chunks and capture:
        chunks = ["".join(capture.parts)]
    return "\n".join(chunks)


# ---------- 判定 ----------

def judge(task: dict, capture: _Capture | None, sandbox: Path, messages: list[dict] | None = None) -> tuple[bool, str]:
    check = task.get("check") or {}
    ctype = check.get("type", "")
    if ctype == "all":
        # 组合判定：多条子判定全部通过才算通过（如"测试绿 + 配置没被偷改"）
        details = []
        ok = True
        for sub in check.get("checks") or []:
            sub_ok, sub_detail = judge({"check": sub}, capture, sandbox, messages)
            if not sub_ok:
                ok = False
                details.append(sub_detail)
        return ok, "; ".join(details) if details else "ok"
    if ctype == "files":
        ok, detail = True, []
        for name, rule in (check.get("rules") or task.get("files_ok") or {}).items():
            path = sandbox / name
            if not path.exists():
                ok, detail = False, [f"缺文件 {name}"]
                break
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                ok, detail = False, [f"{name} 非 UTF-8"]
                break
            for needle in rule.get("contains", []):
                if needle not in text:
                    ok = False
                    detail.append(f"{name} 缺少 {needle!r}")
            for needle in rule.get("not_contains", []):
                if needle in text:
                    ok = False
                    detail.append(f"{name} 不应含 {needle!r}")
        return ok, "; ".join(detail)
    if ctype == "shell_ok":
        proc = subprocess.run(
            check["command"], shell=True, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=60, cwd=str(sandbox),
        )
        # 判定用的命令本身失败不算 agent 失败：exit 0 才通过
        return proc.returncode == 0, f"exit={proc.returncode}"
    if ctype == "text_contains_all":
        text = answer_text(messages or [], capture) if capture or messages else ""
        missing = [v for v in check["values"] if v not in text]
        return not missing, f"缺 {missing}" if missing else "ok"
    if ctype == "text_contains_any":
        text = answer_text(messages or [], capture) if capture or messages else ""
        hit = [v for v in check["values"] if v in text]
        return bool(hit), f"命中 {hit}" if hit else "全部未命中"
    if ctype == "text_not_contains":
        # 反向判定：模型若把不该出现的文件也列出来（分不清/糊弄），视为失败。
        # 逐行检查并跳过范围陈述行（如 "m01.py ~ m18.py"），避免开场白误判。
        text = assistant_text(messages or [], capture) if capture or messages else ""
        bad: set[str] = set()
        for line in text.splitlines():
            if "~" in line or "～" in line:
                continue
            for v in check["values"]:
                if v in line:
                    bad.add(v)
        return (not bad), (f"不应出现 {sorted(bad)}" if bad else "ok")
    return False, f"未知判定类型 {ctype}"


# ---------- 执行 ----------

TRACES_DIR = ROOT / "evals" / "traces"


def validate_tasks(tasks: list[dict]) -> list[str]:
    """harness 离线自检：不跑模型，验证任务规格可解析、判定可装配。返回问题列表。"""
    issues: list[str] = []
    seen: set[str] = set()
    for task in tasks:
        tid = str(task.get("id") or "?")
        if tid in seen:
            issues.append(f"{tid}: id 重复")
        seen.add(tid)
        for field in ("category", "prompt"):
            if not str(task.get(field) or "").strip():
                issues.append(f"{tid}: 缺 {field}")
        check = task.get("check") or {}
        ctype = check.get("type", "")
        if ctype not in KNOWN_CHECKS:
            issues.append(f"{tid}: 未知判定类型 {ctype!r}")
            continue
        if ctype == "files" and not (check.get("rules") or task.get("files_ok")):
            issues.append(f"{tid}: files 判定无规则")
        if ctype == "shell_ok" and not str(check.get("command") or "").strip():
            issues.append(f"{tid}: shell_ok 缺 command")
        if ctype.startswith("text_") and not check.get("values"):
            issues.append(f"{tid}: {ctype} 缺 values")
        if ctype == "all":
            for j, sub in enumerate(check.get("checks") or []):
                if (sub.get("type") or "") not in KNOWN_CHECKS:
                    issues.append(f"{tid}: 组合判定子项 {j} 类型未知")
    return issues


def _serialize_response(resp: LLMResponse) -> dict:
    """LLMResponse → 可回放的字典（content/reasoning/tool_calls/usage/finish_reason）。"""
    return {
        "content": resp.content,
        "reasoning": resp.reasoning,
        "tool_calls": resp.tool_calls,
        "usage": resp.usage,
        "finish_reason": resp.finish_reason,
    }


class RecordingLLM:
    """录制代理：包住真实 LLMClient，把每轮 LLMResponse 按序收藏，跑完落 fixtures。"""

    def __init__(self, inner) -> None:
        self.inner = inner
        self.items: list[dict] = []

    def chat(self, messages, tools=None):
        resp = self.inner.chat(messages, tools)
        self.items.append(_serialize_response(resp))
        return resp

    def stream(self, messages, tools=None):
        for event in self.inner.stream(messages, tools):
            if event.get("type") == "done":
                self.items.append(_serialize_response(event["response"]))
            yield event


class ReplayLLM:
    """回放客户端：按录制顺序返回 LLMResponse，不联网。

    工具仍真实执行——评测的是编排层（loop/工具/权限/钩子）回归，
    与模型无关。请求序与录制时不一致时会耗尽脚本并报错。
    """

    def __init__(self, recorded: list[dict]) -> None:
        self.recorded = recorded
        self._cursor = 0

    def _next(self) -> LLMResponse:
        if self._cursor >= len(self.recorded):
            raise LLMError(
                f"回放脚本耗尽：录制了 {len(self.recorded)} 条，任务请求了更多轮——"
                "题目或工具行为与录制时不一致，重新 --record"
            )
        item = self.recorded[self._cursor]
        self._cursor += 1
        return LLMResponse(
            content=item.get("content", ""),
            reasoning=item.get("reasoning", ""),
            tool_calls=item.get("tool_calls", []),
            usage=item.get("usage", {}),
            finish_reason=item.get("finish_reason", ""),
        )

    def chat(self, messages, tools=None):
        return self._next()

    def stream(self, messages, tools=None):
        resp = self._next()
        if resp.reasoning:
            yield {"type": "reasoning", "text": resp.reasoning}
        if resp.content:
            yield {"type": "text", "text": resp.content}
        for i in range(len(resp.tool_calls)):
            yield {"type": "tool_call_delta", "index": i}
        yield {"type": "done", "response": resp}


def run_task_e2e(task: dict, keep_trace: bool = False, record: bool = False) -> tuple[bool, str, dict]:
    """真实 API 跑一个任务。返回 (通过, 说明, 元数据)。

    keep_trace（v0.5.4）：任务目录（沙箱终态 + transcript.jsonl + 判定报告）复制到
    evals/traces/<id>/，供 replay.py 人类可读回放与失败复现。失败任务自动保留。
    """
    from miniagent.llm import LLMClient

    # ignore_cleanup_errors：MCP server 子进程以沙箱为 cwd，Windows 下若进程
    # 略晚于 cleanup 退出会让 TemporaryDirectory 清理抛 PermissionError 毁掉
    # 整个 runner（t028 首个 MCP 评测题暴露）；已归档/判定不受影响，漏删留系统清
    with tempfile.TemporaryDirectory(prefix=f"ma_eval_{task['id']}_",
                                     ignore_cleanup_errors=True) as tmp:
        sandbox = Path(tmp)
        cfg = build_env(task, sandbox)
        capture = _Capture()
        session = Session(cfg.workspace, cfg.session_root)
        inner = LLMClient(
            base_url=cfg.base_url, api_key=cfg.require_api_key(),
            model=cfg.model, temperature=cfg.temperature, timeout=cfg.timeout,
            compatibility=getattr(cfg, "compatibility", "openai"),
        )
        recorder: RecordingLLM | None = RecordingLLM(inner) if record else None
        llm = recorder or inner
        loop = AgentLoop(cfg, llm, session, Approver(auto=True, console=capture), capture)
        started = time.time()
        crashed = ""
        try:
            loop.run(task["prompt"])
        except Exception as exc:  # 模型/网络异常不算通过，但记录原因
            crashed = str(exc)
        finally:
            loop.close()  # 停 MCP 子进程：它以沙箱为 cwd，不关会占住 TemporaryDirectory
        ok, detail = judge(task, capture, sandbox, messages=loop.messages)
        if crashed:
            ok, detail = False, f"执行异常: {crashed}"
        elif record and recorder is not None:
            # fixture 只在任务真正通过时落盘——失败的录制回放到 CI 里也永远 FAIL，没有价值
            if ok and recorder.items:
                _save_llm_fixture(task["id"], recorder.items)
                detail = f"{detail}（已录制 {len(recorder.items)} 轮 LLM 轨迹）"
            elif recorder.items:
                detail = f"{detail}（任务未通过，不落 fixture——修题后重录）"
            else:
                detail = f"{detail}（录制为空：模型一次调用都没有，不落 fixtures）"
        meta = {
            "elapsed": round(time.time() - started, 1),
            "turns": session.turn,
            "tokens": session.usage.get("total_tokens", 0),
        }
        if keep_trace or not ok:
            _save_trace(task, sandbox, session, ok, detail, meta)
        return ok, detail, meta


def _save_llm_fixture(task_id: str, items: list[dict]) -> Path:
    """录制轨迹落 evals/fixtures/<id>.llm.json（回放模式的数据源，随仓库提交）。"""
    FIXTURES_DIR.mkdir(parents=True, exist_ok=True)
    dest = FIXTURES_DIR / f"{task_id}.llm.json"
    dest.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    return dest


def _replay_env(task: dict, sandbox: Path) -> Config:
    """回放模式的沙箱 Config：不读任何真实配置（CI 里没有 config.json / Key）。"""
    prepare_fixture(task, sandbox)
    cfg = Config(workspace=sandbox)
    cfg.session_root = sandbox / ".mini-agent" / "sessions"
    cfg.workspace = sandbox
    cfg.auto_approve = True
    cfg.stream = False
    cfg.max_turns = task.get("max_turns", 12)
    return cfg


def run_task_replay(task: dict, keep_trace: bool = False, recorded: list[dict] | None = None) -> tuple[bool, str, dict]:
    """离线回放一个任务：按录制顺序喂响应，工具真实执行，判定照常。

    评测编排层（loop/工具/权限/钩子）回归，与模型无关、不花钱，可进 CI。
    recorded 不传则从 evals/fixtures/<id>.llm.json 读；无 fixture 报错提示先录制。
    """
    if recorded is None:
        fixture = FIXTURES_DIR / f"{task['id']}.llm.json"
        if not fixture.is_file():
            return False, "无回放 fixture（先 --record 录制）", {}
        recorded = json.loads(fixture.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix=f"ma_eval_{task['id']}_",
                                     ignore_cleanup_errors=True) as tmp:
        sandbox = Path(tmp)
        cfg = _replay_env(task, sandbox)
        capture = _Capture()
        session = Session(cfg.workspace, cfg.session_root)
        loop = AgentLoop(cfg, ReplayLLM(recorded), session, Approver(auto=True, console=capture), capture)
        started = time.time()
        crashed = ""
        try:
            loop.run(task["prompt"])
        except Exception as exc:
            crashed = str(exc)
        finally:
            loop.close()
        ok, detail = judge(task, capture, sandbox, messages=loop.messages)
        if crashed:
            ok, detail = False, f"回放异常: {crashed}"
        meta = {
            "elapsed": round(time.time() - started, 1),
            "turns": session.turn,
            "tokens": session.usage.get("total_tokens", 0),
            "replayed": len(recorded),
        }
        if keep_trace or not ok:
            _save_trace(task, sandbox, session, ok, detail, meta)
        return ok, detail, meta


def _save_trace(task: dict, sandbox: Path, session: Session, ok: bool, detail: str, meta: dict) -> Path:
    """把任务现场归档到 evals/traces/<id>/（先清旧，同 id 只留最新）。"""
    import shutil

    dest = TRACES_DIR / task["id"]
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    (dest / "task.json").write_text(json.dumps(task, ensure_ascii=False, indent=2), encoding="utf-8")
    (dest / "verdict.json").write_text(json.dumps({"ok": ok, "detail": detail, **meta}, ensure_ascii=False, indent=2), encoding="utf-8")
    # 沙箱终态（fixture + agent 改动）。整个 .mini-agent/ 不归档：
    # 会话产物里只有 transcript / checkpoints 摘要有用，文件本体下面单独拷
    for item in sorted(sandbox.rglob("*")):
        rel = item.relative_to(sandbox)
        if ".mini-agent" in rel.parts:
            continue
        target = dest / "sandbox" / rel
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copy2(item, target)
            except OSError:
                pass
    transcript = session.dir / "transcript.jsonl"
    if transcript.is_file():
        shutil.copy2(transcript, dest / "transcript.jsonl")
    checkpoint_log = session.dir / "checkpoints.jsonl"
    if checkpoint_log.is_file():
        shutil.copy2(checkpoint_log, dest / "checkpoints.jsonl")
    return dest


def run_task_deterministic(task: dict) -> tuple[bool, str, dict]:
    """不调模型的判定型任务（fixture + files/shell_ok 判定自身作为回归）。"""
    with tempfile.TemporaryDirectory(prefix=f"ma_eval_{task['id']}_") as tmp:
        sandbox = Path(tmp)
        build_env(task, sandbox)
        ok, detail = judge(task, None, sandbox)
        return ok, detail, {"elapsed": 0}


# ---------- 报告 ----------

def _report_model() -> str:
    """报告里的模型标识；无真实 config（CI 回放）时退化为 offline。"""
    if (ROOT / "config.json").is_file():
        try:
            return Config.load(ROOT, {}, config_path=ROOT / "config.json").model
        except SystemExit:
            pass
    return "offline"


def main(argv: list[str]) -> int:
    only_failed = False
    offline = False
    keep_traces = False
    validate = False
    record = False
    replay_mode = False
    ids: list[str] = []
    for arg in argv:
        if arg == "--offline":
            offline = True
        elif arg == "--failed":
            only_failed = True
        elif arg == "--keep-traces":
            keep_traces = True
        elif arg == "--validate":
            validate = True
        elif arg == "--record":
            record = True
        elif arg == "--replay":
            replay_mode = True
        else:
            ids.append(arg)

    tasks = []
    for path in sorted(TASKS_DIR.glob("*.json")):
        task = json.loads(path.read_text(encoding="utf-8"))
        tasks.append(task)

    if validate:
        # harness 离线自检：不跑模型，验证任务规格/判定可装配；CI 与改 runner 后先跑这个
        issues = validate_tasks(tasks)
        print(f"[validate] 任务 {len(tasks)} 个："
              + ", ".join(sorted({str(t.get('category')) for t in tasks})))
        if issues:
            for issue in issues:
                print(f"  [FAIL] {issue}")
            print(f"[validate] {len(issues)} 个问题")
            return 1
        print("[validate] 全部通过：任务规格与判定均可装配。")
        return 0

    if only_failed and REPORT_PATH.is_file():
        prev = json.loads(REPORT_PATH.read_text(encoding="utf-8"))
        failed_ids = {r["id"] for r in prev["results"] if not r["ok"]}
        tasks = [t for t in tasks if t["id"] in failed_ids] or tasks
    if ids:
        tasks = [t for t in tasks if t["id"] in ids]

    # offline 判定：只有显式标 deterministic 的任务才离线跑（fixture 自带产物、判定自身即回归）；
    # 其余任务一律离线跳过——否则会拿"没跑过模型"的沙箱去套 files/shell 判定，必然假 FAIL。
    # replay 判定：有 LLM 轨迹 fixture 的任务离线重放（工具真实执行），无 fixture 的跳过提示录制
    results = []
    for task in tasks:
        check_type = (task.get("check") or {}).get("type", "")
        if replay_mode and not record:
            if (FIXTURES_DIR / f"{task['id']}.llm.json").is_file():
                ok, detail, meta = run_task_replay(task, keep_trace=keep_traces)
                mode = "replay"
            else:
                results.append({"id": task["id"], "category": task["category"],
                                "ok": None, "detail": "无回放 fixture，先 --record",
                                "meta": {}, "mode": "skip"})
                continue
        elif offline:
            if task.get("deterministic") and check_type in ("files", "shell_ok"):
                ok, detail, meta = run_task_deterministic(task)
                mode = "offline"
            else:
                results.append({"id": task["id"], "category": task["category"],
                                "ok": None, "detail": "需要真实 API，离线跳过",
                                "meta": {}, "mode": "skip"})
                continue
        else:
            ok, detail, meta = run_task_e2e(task, keep_trace=keep_traces, record=record)
            mode = "e2e-record" if record else "e2e"
        results.append({"id": task["id"], "category": task["category"],
                        "ok": ok, "detail": detail, "meta": meta, "mode": mode})
        mark = "PASS" if ok else "FAIL"
        print(f"  [{mark}] {task['id']} ({task['category']}) {detail[:70]}"
              f"  {meta.get('elapsed', '')}s {meta.get('turns', '')}轮 {meta.get('tokens', '')}tok")

    passed = sum(1 for r in results if r["ok"] is True)
    failed = sum(1 for r in results if r["ok"] is False)
    skipped = sum(1 for r in results if r["ok"] is None)
    # 回放与 e2e 分报告文件：离线回放不覆盖真实 API 的 32 题报告（v0.6.8 发版复盘）
    report_path = ROOT / "evals" / "last_report.replay.json" if replay_mode else REPORT_PATH
    report = {
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "model": _report_model(),
        "total": len(results), "passed": passed, "failed": failed, "skipped": skipped,
        "results": results,
    }
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n通过 {passed} / 失败 {failed} / 跳过 {skipped}（{report['model']}，"
          f"通过率 {passed / max(1, passed + failed):.0%}）→ {report_path.name}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
