"""数据仓库门面：按运行期状态把读写分派到内存旧端或 SQLite 新端。

- 读取：巡护路线 / 违法线索在切换到 SQLite 后走新库，其余模块始终留在内存；
- 写入：内存端负责记持久化流水（给切换中断后的恢复用），SQLite 端直接落库；
- 巡护交接、线索回执由两个后端各自持有，接口保持一致；
- ``rebuild_memory_from_journal`` 用种子数据 + 流水重建旧端，
  进程重启或回滚后仍能核对“旧端当时接受的交接”。
"""
from __future__ import annotations

import threading
from typing import Any

from app.memory_store import MemoryStore
from app.runtime import BACKEND_SQLITE, runtime
from app.sqlite_store import SQLiteStore, natural_key
MIGRATED_MODULES = ("patrol_route", "illegal_clue")


class Store:
    def __init__(self) -> None:
        self.memory = MemoryStore()
        self._sqlite_by_path: dict[str, SQLiteStore] = {}
        self._lock = threading.RLock()

    # -- SQLite 实例 --------------------------------------------------
    @property
    def sqlite(self) -> SQLiteStore:
        path = str(runtime.db_path)
        with self._lock:
            if path not in self._sqlite_by_path:
                self._sqlite_by_path[path] = SQLiteStore(path)
            return self._sqlite_by_path[path]

    def _use_sqlite(self, module: str) -> bool:
        return module in MIGRATED_MODULES and runtime.backend == BACKEND_SQLITE

    # -- 模块表读取 ---------------------------------------------------
    def module_names(self) -> list[str]:
        return sorted(self.memory.module_names())

    def rows(self, module: str) -> list[dict[str, Any]]:
        """新端已迁移的记录 + 旧端尚未迁移的记录。

        支持只迁移部分路线：切换后未迁移的旧端记录仍可查询，
        已迁移记录以新端为准。
        """
        if not self._use_sqlite(module):
            return self.memory.rows(module)
        migrated = self.sqlite.list_rows(module)
        known = {natural_key(module, row) for row in migrated}
        leftovers = [
            row for row in self.memory.rows(module)
            if natural_key(module, row) not in known
        ]
        return migrated + leftovers

    def find(self, module: str, entry_id: int) -> dict[str, Any] | None:
        if self._use_sqlite(module):
            row = self.sqlite.find_row(module, entry_id)
            if row is not None:
                return row
        return self.memory.find(module, entry_id)

    def find_by_field(self, module: str, field: str, value: Any) -> list[dict[str, Any]]:
        return [row for row in self.rows(module) if row.get(field) == value]

    def cross_linked(
        self,
        source_module: str,
        source_id: int,
        target_module: str,
        link_field: str,
    ) -> list[dict[str, Any]]:
        return [row for row in self.rows(target_module) if row.get(link_field) == source_id]

    def cross_aggregate(
        self,
        modules: list[str],
        status_field: str | None = None,
    ) -> dict[str, dict[str, int]]:
        result: dict[str, dict[str, int]] = {}
        for mod in modules:
            rows = self.rows(mod)
            if status_field:
                by_status: dict[str, int] = {}
                for row in rows:
                    st = str(row.get(status_field, ""))
                    by_status[st] = by_status.get(st, 0) + 1
                result[mod] = by_status
            else:
                result[mod] = {"total": len(rows)}
        return result

    def overview(self) -> dict[str, object]:
        modules: list[dict[str, object]] = []
        for name in self.module_names():
            rows = self.rows(name)
            modules.append({
                "name": name,
                "created": len(rows),
                "pending": sum(1 for row in rows if row.get("pending")),
                "abnormal": sum(1 for row in rows if row.get("abnormal")),
            })
        cards = [
            {"label": "业务模块", "value": len(modules)},
            {"label": "今日新增", "value": sum(int(item["created"]) for item in modules)},
            {"label": "待处理", "value": sum(int(item["pending"]) for item in modules)},
            {"label": "异常量", "value": sum(int(item["abnormal"]) for item in modules)},
        ]
        return {"cards": cards, "modules": modules}

    # -- 模块表写入 ---------------------------------------------------
    def insert_entry(self, module: str, entry: dict[str, Any]) -> dict[str, Any]:
        if self._use_sqlite(module):
            saved, _ = self.sqlite.upsert_row(module, entry, source="app")
            return saved
        self.memory.insert_row(module, entry)
        runtime.journal.append({
            "kind": "entry_upsert",
            "module": module,
            "natural_key": natural_key(module, entry),
            "entry": dict(entry),
        })
        return entry

    def update_entry(
        self,
        module: str,
        entry_id: int,
        changes: dict[str, Any],
        *,
        action: str | None = None,
        expected_status: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        if self._use_sqlite(module):
            row = self.sqlite.find_row(module, entry_id)
            if row is None:
                return None
            row.update(changes)
            saved, _ = self.sqlite.upsert_row(module, row, source="app", force=True)
            return saved
        entry = self.memory.update_row(module, entry_id, changes)
        if entry is None:
            return None
        event = {
            "kind": "action" if action else "entry_upsert",
            "module": module,
            "natural_key": natural_key(module, entry),
            "entry_id": entry_id,
            "entry": dict(entry),
        }
        if action:
            event["action"] = action
            event["expected_status"] = expected_status
        if extra:
            event.update(extra)
        runtime.journal.append(event)
        return entry

    # -- 巡护交接 -----------------------------------------------------
    def handovers(self, route_code: str | None = None) -> list[dict[str, Any]]:
        if runtime.backend == BACKEND_SQLITE:
            return self.sqlite.list_handovers(route_code)
        if route_code is None:
            return [dict(row) for row in self.memory.handovers()]
        return [
            dict(row) for row in self.memory.handovers()
            if row.get("route_code") == route_code
        ]

    def find_handover(self, receipt_no: str) -> dict[str, Any] | None:
        if runtime.backend == BACKEND_SQLITE:
            return self.sqlite.find_handover(receipt_no)
        row = self.memory.find_handover(receipt_no)
        return dict(row) if row else None

    def upsert_handover(self, row: dict[str, Any], *, source: str = "app") -> dict[str, Any]:
        if runtime.backend == BACKEND_SQLITE:
            saved, _ = self.sqlite.upsert_handover(row, source=source, force=source != "memory")
            return saved
        saved = self.memory.insert_handover(dict(row))
        runtime.journal.append({
            "kind": "handover_upsert",
            "receipt_no": saved.get("receipt_no"),
            "handover": dict(saved),
        })
        return dict(saved)

    # -- 线索回执 -----------------------------------------------------
    def receipts(self, clue_code: str | None = None) -> list[dict[str, Any]]:
        if runtime.backend == BACKEND_SQLITE:
            return self.sqlite.list_receipts(clue_code)
        if clue_code is None:
            return [dict(row) for row in self.memory.receipts()]
        return [
            dict(row) for row in self.memory.receipts()
            if row.get("clue_code") == clue_code
        ]

    def find_receipt(self, receipt_no: str) -> dict[str, Any] | None:
        if runtime.backend == BACKEND_SQLITE:
            return self.sqlite.find_receipt(receipt_no)
        row = self.memory.find_receipt(receipt_no)
        return dict(row) if row else None

    def upsert_receipt(self, row: dict[str, Any], *, source: str = "app") -> dict[str, Any]:
        if runtime.backend == BACKEND_SQLITE:
            saved, _ = self.sqlite.upsert_receipt(row, source=source, force=source != "memory")
            return saved
        saved = self.memory.upsert_receipt(dict(row))
        runtime.journal.append({
            "kind": "receipt_upsert",
            "receipt_no": saved.get("receipt_no"),
            "receipt": dict(saved),
        })
        return dict(saved)

    # -- 旧端重建 -----------------------------------------------------
    def rebuild_memory_from_journal(self) -> dict[str, int]:
        """用种子数据 + 流水重建内存旧端，供回滚和进程重启后核对。"""
        with self._lock:
            self.memory.reset()
            applied = 0
            for event in runtime.journal.read():
                if apply_event_to_memory(self.memory, event):
                    applied += 1
            return {"applied": applied}

    def reset(self) -> None:
        with self._lock:
            self.memory.reset()
            self._sqlite_by_path.clear()


def apply_event_to_memory(memory: MemoryStore, event: dict[str, Any]) -> bool:
    """把一条内存端流水重放到内存仓库；重复重放保持幂等。"""
    kind = event.get("kind")
    if kind in ("entry_upsert", "action"):
        module = event.get("module")
        entry = event.get("entry")
        if not isinstance(module, str) or not isinstance(entry, dict):
            return False
        target = memory.find(module, int(entry.get("id", 0)))
        key = event.get("natural_key")
        if target is None and key:
            for row in memory.rows(module):
                if natural_key(module, row) == key:
                    target = row
                    break
        if target is None:
            memory.rows(module).append(dict(entry))
        else:
            target.update(entry)
        return True
    if kind == "handover_upsert":
        handover = event.get("handover")
        if isinstance(handover, dict):
            memory.insert_handover(dict(handover))
            return True
    if kind == "receipt_upsert":
        receipt = event.get("receipt")
        if isinstance(receipt, dict):
            memory.upsert_receipt(dict(receipt))
            return True
    return False


store = Store()
