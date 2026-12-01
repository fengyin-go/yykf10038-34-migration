"""跨模块业务联动 API 路由。

提供模块间数据流查询与聚合端点，暴露真实业务联动数据给前端。
前缀：/api/cross
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.runtime import runtime
from app.services.cross_service import (
    camera_yielded_observations,
    cross_dashboard,
    disease_triggered_incidents,
    fire_prevention_routes,
    observation_driven_habitats,
    observation_linked_samples,
    report_cross_summary,
    route_illegal_clues,
    route_observations,
)
from app.services.illegal_clue import IllegalClueService
from app.services.patrol_route import PatrolRouteService

router = APIRouter(prefix="/api/cross", tags=["跨模块联动"])

route_service = PatrolRouteService()
clue_service = IllegalClueService()


@router.get("/route/{route_id}/observations")
def get_route_observations(route_id: int) -> dict:
    """查询指定巡护路线上报的物种观测记录。"""
    records, message = route_observations(route_id)
    return {"ok": True, "message": message, "route_id": route_id, "observations": records}


@router.get("/route/{route_id}/illegal-clues")
def get_route_illegal_clues(route_id: int) -> dict:
    """查询指定巡护路线上报的违法线索。"""
    records, message = route_illegal_clues(route_id)
    return {"ok": True, "message": message, "route_id": route_id, "illegal_clues": records}


@router.get("/route/{route_id}/evidence")
def get_route_evidence(route_id: int) -> dict:
    """巡护路线反查：迁移后实际迁入的证据、回执，以及迁移时仍待补的项。"""
    route = route_service.get_entry(route_id)
    if route is None:
        raise HTTPException(status_code=404, detail=f"路线 {route_id} 不存在")
    route_code = str(route.get("路线编号") or "")
    clues = route_illegal_clues(route_id)[0]
    evidence: list[dict] = []
    for clue in clues:
        clue_code = str(clue.get("线索编号") or "")
        for receipt in clue_service.receipts(clue_code=clue_code):
            evidence.append({
                "clue_code": clue_code,
                "clue_status": clue.get("status"),
                "receipt_no": receipt.get("receipt_no"),
                "evidence_state": receipt.get("evidence_state"),
                "evidence": receipt.get("evidence"),
                "accepted_at": receipt.get("accepted_at"),
                "handed_to": receipt.get("handed_to"),
            })
    return {
        "ok": True,
        "route_id": route_id,
        "route_code": route_code,
        "route_name": route.get("路线名称"),
        "backends": runtime.backend,
        "handovers": route_service.handovers(route_id),
        "clues": [
            {
                "id": clue.get("id"),
                "线索编号": clue.get("线索编号"),
                "clue_code": clue.get("线索编号"),
                "status": clue.get("status"),
                "evidence_state": clue_service.evidence_state_of(str(clue.get("线索编号") or "")),
                "linked_route_id": clue.get("linked_route_id"),
            }
            for clue in clues
        ],
        "evidence": evidence,
        "pending_evidence": [
            item for item in evidence if item.get("evidence_state") == "待补证据"
        ],
    }


@router.get("/observation/{observation_id}/habitats")
def get_observation_habitats(observation_id: int) -> dict:
    """查询由物种观测驱动的栖息地评估。"""
    records, message = observation_driven_habitats(observation_id)
    return {
        "ok": True,
        "message": message,
        "observation_id": observation_id,
        "habitat_records": records,
    }


@router.get("/observation/{observation_id}/samples")
def get_observation_samples(observation_id: int) -> dict:
    """查询物种观测关联的样本采集记录。"""
    records, message = observation_linked_samples(observation_id)
    return {
        "ok": True,
        "message": message,
        "observation_id": observation_id,
        "samples": records,
    }


@router.get("/camera/{camera_id}/observations")
def get_camera_observations(camera_id: int) -> dict:
    """查询红外相机数据回收产生的物种观测记录。"""
    records, message = camera_yielded_observations(camera_id)
    return {
        "ok": True,
        "message": message,
        "camera_id": camera_id,
        "observations": records,
    }


@router.get("/fire-prevention/{fire_id}/route")
def get_fire_prevention_route(fire_id: int) -> dict:
    """查询防火监测记录关联的巡护路线。"""
    route, message = fire_prevention_routes(fire_id)
    if route is None:
        raise HTTPException(status_code=404, detail=message)
    return {"ok": True, "message": message, "fire_id": fire_id, "route": route}


@router.get("/disease/{disease_id}/incidents")
def get_disease_incidents(disease_id: int) -> dict:
    """查询疫病监测触发的突发事件。"""
    records, message = disease_triggered_incidents(disease_id)
    return {
        "ok": True,
        "message": message,
        "disease_id": disease_id,
        "incidents": records,
    }


@router.get("/report/{report_id}/summary")
def get_report_summary(report_id: int) -> dict:
    """获取年度报告跨模块汇总数据。"""
    summary, message = report_cross_summary(report_id)
    if not summary:
        raise HTTPException(status_code=404, detail=message)
    return {"ok": True, "message": message, "report_id": report_id, "summary": summary}


@router.get("/dashboard")
def get_cross_dashboard() -> dict:
    """全局跨模块联动看板。"""
    dashboard = cross_dashboard()
    return {"ok": True, "dashboard": dashboard}