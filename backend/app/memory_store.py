"""内存数据仓库：给每个业务模块准备一份可筛选、可流转的示例数据。

巡护路线、违法线索是可以迁移到 SQLite 的两个模块；其余模块仍留在内存。
巡护交接记录与线索办理回执单独存放，不占用业务模块数量，
但同样会随线路存量迁移一起进入新库。
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from app.seed import SEED_CLUE_RECEIPTS, SEED_ROUTE_HANDOVERS, SEED_ROWS


class MemoryStore:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._tables: dict[str, list[dict[str, Any]]] = {
            name: deepcopy(rows) for name, rows in SEED_ROWS.items()
        }
        self._handovers: list[dict[str, Any]] = deepcopy(SEED_ROUTE_HANDOVERS)
        self._receipts: list[dict[str, Any]] = deepcopy(SEED_CLUE_RECEIPTS)

    # -- 模块表 -------------------------------------------------------
    def module_names(self) -> list[str]:
        return sorted(self._tables)

    def rows(self, module: str) -> list[dict[str, Any]]:
        return self._tables.setdefault(module, [])

    def find(self, module: str, entry_id: int) -> dict[str, Any] | None:
        for row in self.rows(module):
            if int(row.get("id", 0)) == entry_id:
                return row
        return None

    def find_by_field(self, module: str, field: str, value: Any) -> list[dict[str, Any]]:
        """按指定字段值查找模块内的记录列表。"""
        return [row for row in self.rows(module) if row.get(field) == value]

    def cross_linked(
        self,
        source_module: str,
        source_id: int,
        target_module: str,
        link_field: str,
    ) -> list[dict[str, Any]]:
        """跨模块联结查询：给定源模块的源记录ID，在目标模块中查找link_field匹配的记录。"""
        return [row for row in self.rows(target_module) if row.get(link_field) == source_id]

    def cross_aggregate(
        self,
        modules: list[str],
        status_field: str | None = None,
    ) -> dict[str, dict[str, int]]:
        """跨模块聚合统计：对多个模块按状态(或总计数)汇总。"""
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

    # -- 写操作（由 Store 门面在写内存后记流水） ----------------------
    def insert_row(self, module: str, entry: dict[str, Any]) -> dict[str, Any]:
        self.rows(module).append(entry)
        return entry

    def update_row(self, module: str, entry_id: int, changes: dict[str, Any]) -> dict[str, Any] | None:
        entry = self.find(module, entry_id)
        if entry is None:
            return None
        entry.update(changes)
        return entry

    # -- 巡护交接 / 线索回执 -----------------------------------------
    def handovers(self) -> list[dict[str, Any]]:
        return self._handovers

    def receipts(self) -> list[dict[str, Any]]:
        return self._receipts

    def find_handover(self, receipt_no: str) -> dict[str, Any] | None:
        for row in self._handovers:
            if row.get("receipt_no") == receipt_no:
                return row
        return None

    def find_receipt(self, receipt_no: str) -> dict[str, Any] | None:
        for row in self._receipts:
            if row.get("receipt_no") == receipt_no:
                return row
        return None

    def insert_handover(self, row: dict[str, Any]) -> dict[str, Any]:
        existing = self.find_handover(str(row.get("receipt_no")))
        if existing is not None:
            existing.update(row)
            return existing
        self._handovers.append(row)
        return row

    def upsert_receipt(self, row: dict[str, Any]) -> dict[str, Any]:
        existing = self.find_receipt(str(row.get("receipt_no")))
        if existing is None:
            self._receipts.append(row)
            return row
        existing.update(row)
        return existing
