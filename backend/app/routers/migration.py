"""巡护路线 / 违法线索的迁移配套接口。

- 交接回执：/api/patrol_route/{id}/handovers
- 线索回执：/api/illegal_clue/{id}/receipts
- 续办审核移交：/api/illegal_clue/{id}/handover
- 迁移联：/api/migration...
所有接口在内存旧端和 SQLite 新端都可用，切换前后路径不变。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException

from app.schemas import ActionResult
from app.services import migration
from app.services.illegal_clue import IllegalClueService
from app.services.patrol_route import PatrolRouteService
from app.runtime import runtime

router = APIRouter(prefix="/api", tags=["迁移与回执"])

route_service = PatrolRouteService()
clue_service = IllegalClueService()


# ---------------------------------------------------------------------------
# 巡护交接
# ---------------------------------------------------------------------------
@router.get("/patrol_route/{route_id}/handovers")
def list_route_handovers(route_id: int) -> dict[str, Any]:
    route = route_service.get_entry(route_id)
    if route is None:
        raise HTTPException(status_code=404, detail=f"路线 {route_id} 不存在")
    records = route_service.handovers(route_id)
    return {
        "ok": True,
        "route_id": route_id,
        "route_code": route.get("路线编号"),
        "handovers": records,
        "accepted": [item for item in records if item.get("handover_state") == "已接收"],
    }


@router.get("/patrol_route/handovers/{receipt_no}")
def get_route_handover(receipt_no: str) -> dict[str, Any]:
    record = route_service.get_handover(receipt_no)
    if record is None:
        raise HTTPException(status_code=404, detail=f"交接回执 {receipt_no} 不存在")
    return {"ok": True, "handover": record}


@router.post("/patrol_route/{route_id}/handovers", response_model=ActionResult)
def record_route_handover(route_id: int, payload: dict[str, Any] = Body(...)) -> ActionResult:
    route = route_service.get_entry(route_id)
    if route is None:
        raise HTTPException(status_code=404, detail=f"路线 {route_id} 不存在")
    values = dict(payload)
    values.setdefault("route_code", route.get("路线编号"))
    record, message = route_service.record_handover(values)
    return ActionResult(ok=record is not None, message=message, entry=record)


# ---------------------------------------------------------------------------
# 线索回执
# ---------------------------------------------------------------------------
@router.get("/illegal_clue/{clue_id}/receipts")
def list_clue_receipts(clue_id: int) -> dict[str, Any]:
    clue = clue_service.get_entry(clue_id)
    if clue is None:
        raise HTTPException(status_code=404, detail=f"线索 {clue_id} 不存在")
    records = clue_service.receipts(clue_id)
    return {
        "ok": True,
        "clue_id": clue_id,
        "clue_code": clue.get("线索编号"),
        "clue_status": clue.get("status"),
        "evidence_state": clue_service.evidence_state_of(str(clue.get("线索编号") or "")),
        "receipts": records,
    }


@router.get("/illegal_clue/receipts/{receipt_no}")
def get_clue_receipt(receipt_no: str) -> dict[str, Any]:
    record = clue_service.get_receipt(receipt_no)
    if record is None:
        raise HTTPException(status_code=404, detail=f"线索回执 {receipt_no} 不存在")
    return {"ok": True, "receipt": record}


@router.post("/illegal_clue/{clue_id}/receipts", response_model=ActionResult)
def submit_clue_receipt(clue_id: int, payload: dict[str, Any] = Body(...)) -> ActionResult:
    clue = clue_service.get_entry(clue_id)
    if clue is None:
        raise HTTPException(status_code=404, detail=f"线索 {clue_id} 不存在")
    values = dict(payload)
    values.setdefault("clue_code", clue.get("线索编号"))
    record, message = clue_service.submit_receipt(values)
    return ActionResult(ok=record is not None, message=message, entry=record)


@router.post("/illegal_clue/{clue_id}/handover", response_model=ActionResult)
def confirm_clue_handover(clue_id: int, payload: dict[str, Any] = Body(...)) -> ActionResult:
    """凭原回执续办审核移交（审核回信到达后的确认动作）。"""
    receipt_no = str(payload.get("receipt_no") or "").strip()
    handed_to = str(payload.get("handed_to") or "").strip()
    if not receipt_no:
        raise HTTPException(status_code=422, detail="缺少回执号 receipt_no")
    if not handed_to:
        raise HTTPException(status_code=422, detail="缺少移交单位 handed_to")
    clue, receipt, message = clue_service.register_handover(
        clue_id,
        receipt_no=receipt_no,
        handed_to=handed_to,
        evidence=payload.get("evidence"),
        operator=payload.get("operator"),
        replay=bool(payload.get("replay")),
    )
    if clue is None:
        raise HTTPException(status_code=404, detail=message)
    confirmed = str((receipt or {}).get("evidence_state")) == "已确认移交"
    return ActionResult(ok=confirmed, message=message, entry={
        "clue": clue,
        "receipt": receipt,
        "backend": runtime.backend,
    })


# ---------------------------------------------------------------------------
# 迁移联与切换
# ---------------------------------------------------------------------------
@router.get("/migration/status")
def migration_status() -> dict[str, Any]:
    return {
        "ok": True,
        "backend": runtime.backend,
        "db_path": str(runtime.db_path),
        "journal_seq": runtime.journal.last_seq(),
        "links": migration.list_links(),
    }


@router.get("/migration/links")
def migration_links() -> dict[str, Any]:
    return {"ok": True, "links": migration.list_links()}


@router.get("/migration/links/{link_no}")
def migration_link_detail(link_no: str) -> dict[str, Any]:
    result, message = migration.reconcile(link_no)
    if result is None:
        raise HTTPException(status_code=404, detail=message)
    return {"ok": True, "message": message, **result}


@router.post("/migration/start")
def migration_start(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    try:
        link = migration.start_cutover(
            route_code=payload.get("route_code"),
            note=payload.get("note"),
        )
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    return {"ok": True, "message": "存量已导入新库，等待提交切换", "link": link}


@router.post("/migration/verify")
def migration_verify(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """切换前核对新库与旧端存量；发现问题时不翻转运行期后端。"""
    link_no = str(payload.get("link_no") or _latest_link_no())
    result, message = migration.verify(link_no)
    if result is None:
        raise HTTPException(status_code=404, detail=message)
    return {"ok": result["ok"], "message": message, **result}


@router.post("/migration/commit")
def migration_commit(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    link_no = str(payload.get("link_no") or _latest_link_no())
    link, message = migration.commit(link_no)
    if link is None:
        raise HTTPException(status_code=404, detail=message)
    switched = runtime.backend == "sqlite" and link.get("status") in (
        migration.COMMITTED, migration.RECOVERED,
    )
    if not switched:
        raise HTTPException(status_code=409, detail={"message": message, "link": link})
    return {"ok": True, "message": message, "link": link}


@router.post("/migration/recover")
def migration_recover(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    link_no = str(payload.get("link_no") or _latest_link_no())
    link, message = migration.recover(link_no)
    if link is None:
        raise HTTPException(status_code=404, detail=message)
    return {"ok": True, "message": message, "link": link}


@router.post("/migration/rollback")
def migration_rollback(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    link_no = str(payload.get("link_no") or _latest_link_no())
    link, message = migration.rollback(link_no)
    if link is None:
        raise HTTPException(status_code=404, detail=message)
    return {"ok": True, "message": message, "link": link}


@router.post("/migration/reimport")
def migration_reimport(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    link_no = str(payload.get("link_no") or _latest_link_no())
    link, message = migration.reimport(link_no)
    if link is None:
        raise HTTPException(status_code=404, detail=message)
    return {"ok": True, "message": message, "link": link}


@router.post("/migration/resume")
def migration_resume(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """凭原回执从新端续办审核移交（也可直接用 /api/illegal_clue/{id}/handover）。"""
    link_no = str(payload.get("link_no") or _latest_link_no())
    receipt_no = str(payload.get("receipt_no") or "").strip()
    if not receipt_no:
        raise HTTPException(status_code=422, detail="缺少回执号 receipt_no")
    result, message = migration.resume(
        link_no,
        receipt_no,
        handed_to=payload.get("handed_to"),
        evidence=payload.get("evidence"),
        operator=payload.get("operator"),
    )
    if result is None:
        raise HTTPException(status_code=409, detail=message)
    return {"ok": True, "message": message, **result}


@router.post("/migration/simulate-crash")
def migration_simulate_crash() -> dict[str, Any]:
    """模拟切换进程中断：只落运行期状态到磁盘，然后让进程按磁盘状态“失忆”。

    状态仍是 pending_commit 的迁移联不会丢，可调 /api/migration/recover 续办；
    已经受理但审核回信还没确认的回执会随 pending_receipts 一起返回。
    """
    links = migration.list_links()
    pending = [link for link in links if link.get("status") == "pending_commit"]
    if not pending:
        raise HTTPException(status_code=409, detail="当前没有待提交的迁移联可中断")
    store_state = runtime.reload_from_disk()
    target = pending[-1]
    return {
        "ok": True,
        "message": "已模拟进程中断；请调用 /api/migration/recover 续办",
        "backend": store_state,
        "pending_link": target["link_no"],
        "resumable_receipts": target.get("pending_receipts", []),
    }


def _latest_link_no() -> str:
    links = migration.list_links()
    if not links:
        raise HTTPException(status_code=404, detail="没有可用的迁移联，请先 /api/migration/start")
    return links[-1]["link_no"]
