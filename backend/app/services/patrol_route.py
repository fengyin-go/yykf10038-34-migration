"""巡护路线领域服务：在通用骨架之上补充路线编号和巡护交接记录。"""
from __future__ import annotations

from typing import Any

from app.runtime import utc_now
from app.services.base import BaseModuleService
from app.store import store


class PatrolRouteService(BaseModuleService):
    MODULE = "patrol_route"
    ENTITY = "路线"
    OPERATION_TERM = "确认启用"
    LIST_FIELDS = ["路线编号", "路线名称", "覆盖区域", "路线长度", "巡护频率", "起止点位", "负责人", "路线状态", "备注说明"]
    REQUIRED_FIELDS = ["路线名称", "覆盖区域", "路线长度"]
    STATUS_ORDER = ["草稿", "待确认", "已启用", "已废止"]
    ACTION_RULES = {"确认启用": "已启用", "调整路线": "草稿", "废止路线": "已废止"}
    NEGATIVE_ACTIONS = []

    def next_route_code(self) -> str:
        numbers: list[int] = []
        for row in store.rows(self.MODULE):
            tail = str(row.get("路线编号") or "").rsplit("-", 1)[-1]
            if tail.isdigit():
                numbers.append(int(tail))
        return f"ROUTE-2026-{max(numbers, default=0) + 1:03d}"

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        prepared = dict(values)
        if not str(prepared.get("路线编号") or "").strip():
            prepared["路线编号"] = self.next_route_code()
        return super().create_entry(prepared)

    def route_by_code(self, route_code: str) -> dict[str, Any] | None:
        for row in store.rows(self.MODULE):
            if str(row.get("路线编号") or "") == route_code:
                return row
        return None

    # -- 巡护交接 -----------------------------------------------------
    def handovers(
        self,
        route_id: int | None = None,
        *,
        route_code: str | None = None,
    ) -> list[dict[str, Any]]:
        code = route_code
        if code is None and route_id is not None:
            route = store.find(self.MODULE, route_id)
            if route is None:
                return []
            code = str(route.get("路线编号") or "")
        return store.handovers(code)

    def get_handover(self, receipt_no: str) -> dict[str, Any] | None:
        return store.find_handover(receipt_no)

    def record_handover(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        """登记/更新一条巡护交接。

        已接收的交接再次提交只更新说明类字段，保留原接收状态和接收时间；
        新交接没有显式状态时默认按“已接收”记录。
        """
        receipt_no = str(values.get("receipt_no") or "").strip()
        if not receipt_no:
            return None, "缺少交接回执号 receipt_no"
        code = str(values.get("route_code") or "").strip()
        if not code:
            return None, "缺少路线编号 route_code"
        route = self.route_by_code(code)
        if route is None:
            return None, f"路线编号 {code} 不存在"
        existing = store.find_handover(receipt_no)
        payload = dict(values)
        payload["receipt_no"] = receipt_no
        payload["route_code"] = code
        payload.setdefault("route_name", route.get("路线名称"))
        payload.setdefault("source", "app")
        if existing is not None and str(existing.get("handover_state")) == "已接收":
            payload["handover_state"] = "已接收"
            payload.setdefault("received_at", existing.get("received_at"))
        else:
            payload["handover_state"] = str(payload.get("handover_state") or "已接收")
        if payload["handover_state"] == "已接收" and not payload.get("received_at"):
            payload["received_at"] = utc_now()
        saved = store.upsert_handover(payload)
        return saved, "巡护交接已记录"
