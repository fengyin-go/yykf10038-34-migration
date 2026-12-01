"""运行期存储状态：内存仓库与 SQLite 新库之间的切换点。

设计要点：
- 存储后端（memory / sqlite）写进 ``storage_state.json``，进程重启后仍然生效；
- SQLite 文件、切换快照、内存侧回执流水都放在同一个 ``var`` 目录里；
- 内存侧受理回执时会追加一条持久化流水，切换中断后可以据此续办；
- 所有路径都可以用环境变量覆盖，方便本地演练和测试隔离。
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BACKEND_MEMORY = "memory"
BACKEND_SQLITE = "sqlite"

_DEFAULT_VAR_DIR = Path(__file__).resolve().parent.parent / "var"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Journal:
    """内存侧变更流水（append-only JSONL）。

    只在内存后端写；SQLite 后端本身持久化，不需要再记流水。
    每条记录是一个批次，包含若干 upsert，切换恢复时按 ``seq`` 重放。
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._cached_seq: int | None = None

    def _ensure(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.touch()

    def last_seq(self) -> int:
        with self._lock:
            if self._cached_seq is not None:
                return self._cached_seq
            self._ensure()
            last = 0
            with self.path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        last = max(last, int(json.loads(line).get("seq", 0)))
                    except (ValueError, TypeError, json.JSONDecodeError):
                        continue
            self._cached_seq = last
            return last

    def append(self, event: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._ensure()
            payload = dict(event)
            payload["seq"] = self.last_seq() + 1
            payload.setdefault("at", utc_now())
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            self._cached_seq = int(payload["seq"])
            return payload

    def read(self, after_seq: int = 0) -> list[dict[str, Any]]:
        self._ensure()
        events: list[dict[str, Any]] = []
        with self.path.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if int(event.get("seq", 0)) > after_seq:
                    events.append(event)
        events.sort(key=lambda item: int(item.get("seq", 0)))
        return events


class Runtime:
    """持有当前存储后端与运行期文件路径。"""

    def __init__(
        self,
        var_dir: str | os.PathLike[str] | None = None,
        db_path: str | os.PathLike[str] | None = None,
        backend: str | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.configure(var_dir=var_dir, db_path=db_path, backend=backend, persist=False)

    # -- 配置 ---------------------------------------------------------
    def configure(
        self,
        *,
        var_dir: str | os.PathLike[str] | None = None,
        db_path: str | os.PathLike[str] | None = None,
        backend: str | None = None,
        persist: bool = True,
    ) -> None:
        with self._lock:
            resolved_var = Path(
                var_dir
                or os.getenv("PATROL_VAR_DIR")
                or _DEFAULT_VAR_DIR
            ).expanduser()
            resolved_var.mkdir(parents=True, exist_ok=True)
            self.var_dir = resolved_var
            self.state_file = resolved_var / "storage_state.json"
            self.journal_file = resolved_var / "memory_journal.jsonl"
            self.journal = Journal(self.journal_file)
            self.db_path = Path(
                db_path
                or os.getenv("PATROL_DB_PATH")
                or (resolved_var / "patrol.sqlite3")
            ).expanduser()

            state = self._read_state()
            if state.get("db_path"):
                # 状态文件记录的是切换时真正使用的库，避免换环境变量后接错库。
                self.db_path = Path(state["db_path"])

            forced = os.getenv("PATROL_STORE")
            if backend is not None:
                self._backend = backend
            elif state.get("backend") in (BACKEND_MEMORY, BACKEND_SQLITE):
                self._backend = state["backend"]
            elif forced in (BACKEND_MEMORY, BACKEND_SQLITE):
                self._backend = forced
            else:
                self._backend = BACKEND_MEMORY
            if persist:
                self._write_state()

    def _read_state(self) -> dict[str, Any]:
        if not self.state_file.exists():
            return {}
        try:
            return json.loads(self.state_file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}

    def _write_state(self) -> None:
        payload = {
            "backend": self._backend,
            "db_path": str(self.db_path),
            "updated_at": utc_now(),
        }
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.state_file)

    # -- 后端 ---------------------------------------------------------
    @property
    def backend(self) -> str:
        with self._lock:
            return self._backend

    @property
    def using_sqlite(self) -> bool:
        return self.backend == BACKEND_SQLITE

    def set_backend(self, backend: str, *, persist: bool = True) -> None:
        if backend not in (BACKEND_MEMORY, BACKEND_SQLITE):
            raise ValueError(f"未知存储后端：{backend}")
        with self._lock:
            self._backend = backend
            if persist:
                self._write_state()

    def reload_from_disk(self) -> str:
        """模拟进程重启：重新读取状态文件，回到磁盘上记录的后端。"""
        with self._lock:
            state = self._read_state()
            backend = state.get("backend")
            if backend in (BACKEND_MEMORY, BACKEND_SQLITE):
                self._backend = backend
            if state.get("db_path"):
                self.db_path = Path(state["db_path"])
            return self._backend


runtime = Runtime()
