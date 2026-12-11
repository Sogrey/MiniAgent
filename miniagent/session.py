"""会话与检查点：把"可恢复"当成一等公民。

- transcript.jsonl：追加式事件日志，出问题可完整回放；
- messages.json：上下文快照，支持 --resume；
- backup/：每次写文件前的原文件快照，/undo 可回滚。
"""
from __future__ import annotations

import json
import shutil
import time
import uuid
from datetime import datetime
from pathlib import Path


class Session:
    def __init__(self, workspace: Path, root: Path, session_id: str | None = None) -> None:
        self.workspace = workspace.resolve()
        self.root = root
        self.id = session_id or (datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4])
        self.dir = (self.root / self.id).resolve()
        self.dir.mkdir(parents=True, exist_ok=True)
        self.transcript = self.dir / "transcript.jsonl"
        self.messages_file = self.dir / "messages.json"
        self.checkpoint_log = self.dir / "checkpoints.jsonl"
        self.read_files: set[str] = set()
        self.usage: dict = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        self.turn = 0

    # ---------- 事件日志 ----------

    def append(self, event: dict) -> None:
        payload = {"ts": time.time(), **event}
        with self.transcript.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False) + "\n")

    def save_messages(self, messages: list[dict]) -> None:
        self.messages_file.write_text(json.dumps(messages, ensure_ascii=False, indent=1), encoding="utf-8")

    def load_messages(self) -> list[dict]:
        if not self.messages_file.is_file():
            return []
        try:
            return json.loads(self.messages_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return []

    # ---------- 读取追踪 ----------

    def mark_read(self, path: Path) -> None:
        self.read_files.add(str(path.resolve()))

    def was_read(self, path: Path) -> bool:
        return str(path.resolve()) in self.read_files

    # ---------- 检查点 ----------

    def checkpoint(self, path: Path) -> None:
        path = path.resolve()
        seq = 1
        if self.checkpoint_log.is_file():
            seq = sum(1 for _ in self.checkpoint_log.open(encoding="utf-8")) + 1
        existed = path.exists()
        backup = ""
        if existed:
            try:
                rel = path.relative_to(self.workspace).as_posix()
            except ValueError:
                rel = path.name
            dest = self.dir / "backup" / f"{seq:04d}" / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dest)
            backup = str(dest)

        record = {
            "seq": seq,
            "path": str(path),
            "existed": existed,
            "backup": backup,
            "ts": time.time(),
        }
        with self.checkpoint_log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def undo_last(self) -> str:
        if not self.checkpoint_log.is_file():
            return "没有可回滚的修改"
        records = [json.loads(line) for line in self.checkpoint_log.read_text(encoding="utf-8").splitlines() if line.strip()]
        if not records:
            return "没有可回滚的修改"
        record = records[-1]
        path = Path(record["path"])
        if record["existed"]:
            shutil.copy2(record["backup"], path)
            action = "已恢复"
        else:
            if path.exists():
                path.unlink()
            action = "已删除新建文件"
        # 重写日志，弹出最后一条
        remaining = records[:-1]
        self.checkpoint_log.write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in remaining) + ("\n" if remaining else ""),
            encoding="utf-8",
        )
        return f"{action}: {path}"

    # ---------- 用量 ----------

    def add_usage(self, usage: dict) -> None:
        for key in self.usage:
            self.usage[key] += int(usage.get(key) or 0)


def latest(root: Path) -> str | None:
    if not root.is_dir():
        return None
    dirs = [d for d in root.iterdir() if d.is_dir()]
    if not dirs:
        return None
    return max(dirs, key=lambda d: d.stat().st_mtime).name


def list_sessions(root: Path, limit: int = 20) -> list[dict]:
    """列出会话（新→旧）：ID、修改时间、首条用户消息摘要。供 /sessions 展示。"""
    if not root.is_dir():
        return []
    rows = []
    for d in sorted((x for x in root.iterdir() if x.is_dir()),
                    key=lambda x: x.stat().st_mtime, reverse=True)[:limit]:
        summary = ""
        messages_file = d / "messages.json"
        if messages_file.is_file():
            try:
                messages = json.loads(messages_file.read_text(encoding="utf-8"))
                summary = next(
                    (" ".join(str(m.get("content", "")).split())[:60]
                     for m in messages
                     if m.get("role") == "user"),
                    "",
                )
            except (json.JSONDecodeError, OSError):
                pass
        rows.append({
            "id": d.name,
            "mtime": datetime.fromtimestamp(d.stat().st_mtime).strftime("%m-%d %H:%M"),
            "summary": summary,
        })
    return rows


def fork_session(root: Path, session_id: str) -> str:
    """复制一份会话快照作为分叉起点，返回新会话 ID。

    检查点日志清空：fork 出的会话从新序列号记备份，避免与原会话混淆。
    """
    import uuid as _uuid

    source = root / session_id
    if not source.is_dir():
        raise FileNotFoundError(f"会话不存在: {session_id}")
    new_id = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-fork{_uuid.uuid4().hex[:4]}"
    dest = root / new_id
    shutil.copytree(source, dest)
    checkpoint_log = dest / "checkpoints.jsonl"
    if checkpoint_log.is_file():
        checkpoint_log.write_text("", encoding="utf-8")
    return new_id
