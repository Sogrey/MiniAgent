"""会话与检查点：把"可恢复"当成一等公民。

- transcript.jsonl：追加式事件日志，出问题可完整回放；
- messages.json：上下文快照，支持 --resume；
- backup/：每次写文件前的原文件快照，/undo 可回滚；
- turns/：对话轮次快照，/tree 查看、/rewind 回退（对话或对话+文件）。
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
        self.usage: dict = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "cache_hit_tokens": 0}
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

    def invalidate_read(self, path: Path) -> None:
        """文件被回滚/修改到缓存之外：失效已读标记，过时印象不能再当依据。"""
        self.read_files.discard(str(path.resolve()))

    # ---------- 检查点 ----------

    def checkpoint(self, path: Path) -> None:
        path = path.resolve()
        seq = 1
        if self.checkpoint_log.is_file():
            seq = sum(1 for line in self.checkpoint_log.read_text(encoding="utf-8").splitlines() if line.strip()) + 1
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

    def list_checkpoints(self) -> list[dict]:
        """本会话全部写操作记录（ seq / 文件 / 相对路径 / 时间 ），供 /changes 展示。"""
        if not self.checkpoint_log.is_file():
            return []
        records = []
        for line in self.checkpoint_log.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            path = Path(record["path"])
            try:
                rel = path.relative_to(self.workspace).as_posix()
            except ValueError:
                rel = path.name
            records.append({
                "seq": record["seq"],
                "path": rel,
                "existed": record["existed"],
                "mtime": datetime.fromtimestamp(record["ts"]).strftime("%H:%M:%S"),
            })
        return records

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
        # 内容已变：读过的印象作废，再改必须先重读
        self.invalidate_read(path)
        remaining = len(records) - 1
        # 重写日志，弹出最后一条
        remaining_records = records[:-1]
        self.checkpoint_log.write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in remaining_records) + ("\n" if remaining_records else ""),
            encoding="utf-8",
        )
        tail = f"（剩余 {remaining} 次可回滚）" if remaining else "（已全部回滚）"
        return f"{action}: {path} {tail}"

    # ---------- 用量 ----------

    def add_usage(self, usage: dict) -> None:
        for key in self.usage:
            self.usage[key] += int(usage.get(key) or 0)
        # 缓存命中统计（v0.6.8）：兼容三种端点字段——DeepSeek prompt_cache_hit_tokens、
        # Anthropic 风格 cache_read_input_tokens、OpenAI prompt_tokens_details.cached_tokens
        details = usage.get("prompt_tokens_details") or {}
        hit = (int(usage.get("prompt_cache_hit_tokens") or 0)
               or int(usage.get("cache_read_input_tokens") or 0)
               or int(details.get("cached_tokens") or 0))
        self.usage["cache_hit_tokens"] += hit

    # ---------- 对话轮次快照（/tree /rewind） ----------

    TURN_SNAPSHOT_LIMIT = 30  # 最多保留的轮次快照数，超出删最老

    def _checkpoint_count(self) -> int:
        if not self.checkpoint_log.is_file():
            return 0
        return sum(1 for line in self.checkpoint_log.read_text(encoding="utf-8").splitlines() if line.strip())

    def save_turn_snapshot(self, messages: list[dict], turn_no: int, user_text: str) -> None:
        """一轮对话开始前存快照：messages + 当时写操作水位（checkpoint 条数）。

        回退到轮次 N = 恢复 messages + （可选）把 N 之后的写操作反向重放。
        """
        turns_dir = self.dir / "turns"
        turns_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "turn": turn_no,
            "preview": " ".join(user_text.split())[:80],
            "ts": time.time(),
            "checkpoint_cursor": self._checkpoint_count(),
            "messages": messages,
        }
        (turns_dir / f"{turn_no:04d}.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )
        # 滚动清理：只留最近 N 份
        snaps = sorted(turns_dir.glob("*.json"))
        for stale in snaps[:-self.TURN_SNAPSHOT_LIMIT]:
            stale.unlink(missing_ok=True)

    def _load_turn(self, turn_no: int) -> dict | None:
        path = self.dir / "turns" / f"{turn_no:04d}.json"
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None

    def list_turns(self) -> list[dict]:
        """轮次节点列表（供 /tree）：序号、时间、用户消息摘要、该轮写操作数。"""
        turns_dir = self.dir / "turns"
        if not turns_dir.is_dir():
            return []
        rows = []
        snaps = sorted(turns_dir.glob("*.json"))
        cursor_now = self._checkpoint_count()
        for i, path in enumerate(snaps):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            cursor_next = (
                json.loads(snaps[i + 1].read_text(encoding="utf-8")).get("checkpoint_cursor", cursor_now)
                if i + 1 < len(snaps)
                else cursor_now
            )
            rows.append({
                "turn": data["turn"],
                "mtime": datetime.fromtimestamp(data["ts"]).strftime("%H:%M:%S"),
                "preview": data.get("preview", ""),
                "writes": max(0, cursor_next - data.get("checkpoint_cursor", cursor_now)),
            })
        return rows

    def rewind_files_to(self, cursor: int) -> list[dict]:
        """把 cursor 之后的写操作反向重放（从新到旧恢复/删除），日志截断到 cursor。

        返回结构化清单 [{action, path}]，供回退提示与终端展示共用。
        不存在的备份（日志缺行）跳过并继续。
        """
        if not self.checkpoint_log.is_file():
            return []
        records = [json.loads(line) for line in
                   self.checkpoint_log.read_text(encoding="utf-8").splitlines() if line.strip()]
        rolled: list[dict] = []
        for record in reversed(records[cursor:]):
            path = Path(record["path"])
            try:
                if record["existed"]:
                    shutil.copy2(record["backup"], path)
                    rolled.append({"action": "恢复", "path": str(path)})
                elif path.exists():
                    path.unlink()
                    rolled.append({"action": "删除新建", "path": str(path)})
                self.invalidate_read(path)
            except (OSError, KeyError) as exc:
                rolled.append({"action": "跳过", "path": f"{path}（备份不可用: {exc}）"})
        self.checkpoint_log.write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in records[:cursor]) + ("\n" if records[:cursor] else ""),
            encoding="utf-8",
        )
        return rolled

    def rewind(self, turn_no: int, with_files: bool) -> dict:
        """回退到轮次 turn_no 开始之前。返回 {"ok":…, "messages":…, "rolled":…, "message":…}。"""
        snap = self._load_turn(turn_no)
        if snap is None:
            return {"ok": False, "message": f"找不到轮次 {turn_no} 的快照（用 /tree 查看可回退节点）"}
        messages = snap["messages"]
        rolled: list[str] = []
        if with_files:
            rolled = self.rewind_files_to(snap.get("checkpoint_cursor", 0))
        self.save_messages(messages)
        # 回退到的轮次及其后节点一并清除：当前状态已就是"第 turn_no 轮开始前"，
        # 保留它会让再次 /rewind（撤销一步）原地踏步；连续撤销应逐步往回走
        turns_dir = self.dir / "turns"
        for stale in sorted(turns_dir.glob("*.json")):
            try:
                if json.loads(stale.read_text(encoding="utf-8")).get("turn", 0) >= turn_no:
                    stale.unlink()
            except (json.JSONDecodeError, OSError):
                pass
        self.append({"type": "rewind", "turn": turn_no, "with_files": with_files})
        return {
            "ok": True,
            "messages": messages,
            "rolled": rolled,
            "message": f"已回到第 {turn_no} 轮开始前" + ("（含文件回滚）" if with_files else "（仅对话，文件未动）"),
        }


def latest(root: Path) -> str | None:
    if not root.is_dir():
        return None
    dirs = [d for d in root.iterdir() if d.is_dir()]
    if not dirs:
        return None
    return max(dirs, key=lambda d: d.stat().st_mtime).name


def recent_other(root: Path, exclude: str, within_hours: float = 24.0) -> dict | None:
    """最近一个其它会话（供启动提示 --resume）。超时窗口外不提示，避免噪音。"""
    if not root.is_dir():
        return None
    now = time.time()
    best = None
    for d in root.iterdir():
        if not d.is_dir() or d.name == exclude:
            continue
        mtime = d.stat().st_mtime
        if now - mtime > within_hours * 3600:
            continue
        if best is None or mtime > best[1]:
            best = (d, mtime)
    if best is None:
        return None
    d, mtime = best
    return {
        "id": d.name,
        "mtime": datetime.fromtimestamp(mtime).strftime("%m-%d %H:%M"),
    }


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
