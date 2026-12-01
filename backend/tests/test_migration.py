"""存量迁移核心流程测试：导入、切换、恢复、回滚、回查与幂等。"""
from __future__ import annotations

from app.runtime import BACKEND_MEMORY, BACKEND_SQLITE, runtime
from app.services import migration
from app.services.illegal_clue import IllegalClueService
from app.services.patrol_route import PatrolRouteService
from app.store import store

route_service = PatrolRouteService()
clue_service = IllegalClueService()


def test_start_imports_routes_handovers_clues_receipts():
    link = migration.start_cutover()
    assert link["status"] == migration.PENDING
    assert link["stats"]["route_count"] == 4
    assert link["stats"]["clue_count"] == 4
    assert link["stats"]["handover_count"] == 2
    assert link["stats"]["receipt_count"] == 2
    # 切换前读路径仍然是内存
    assert runtime.backend == BACKEND_MEMORY


def test_commit_switches_reads_to_sqlite_and_keeps_codes():
    link = migration.start_cutover()
    committed, message = migration.commit(link["link_no"])
    assert runtime.backend == BACKEND_SQLITE
    assert committed["status"] == migration.COMMITTED

    routes = store.rows("patrol_route")
    codes = {row["路线编号"] for row in routes}
    assert {"ROUTE-2026-001", "ROUTE-2026-002", "ROUTE-2026-003", "ROUTE-2026-004"} <= codes
    clue = clue_service.clue_by_code("ILLE-2026-004")
    assert clue is not None
    assert clue["linked_route_id"] == 2


def test_handovers_survive_migration_with_received_time():
    link = migration.start_cutover()
    migration.commit(link["link_no"])
    handovers = route_service.handovers(route_code="ROUTE-2026-002")
    assert len(handovers) == 1
    assert handovers[0]["receipt_no"] == "HO-2026-002"
    assert handovers[0]["handover_state"] == "已接收"
    assert handovers[0]["received_at"] == "2026-11-20T09:30:00+00:00"


def test_reconcile_links_original_and_imported_numbers():
    link = migration.start_cutover()
    migration.commit(link["link_no"])
    result, _ = migration.reconcile(link["link_no"])
    assert result is not None
    by_code = {route["original_code"]: route for route in result["routes"]}
    wetland = by_code["ROUTE-2026-002"]
    assert wetland["original_id"] == 2
    assert wetland["imported_id"] == 2
    assert wetland["accepted_handovers"][0]["receipt_no"] == "HO-2026-002"
    clue_codes = {clue["original_code"]: clue for clue in wetland["clues"]}
    assert clue_codes["ILLE-2026-001"]["original_route_id"] == 2
    assert clue_codes["ILLE-2026-001"]["receipts"][0]["evidence_state"] == "已确认移交"
    assert clue_codes["ILLE-2026-004"]["pending_evidence_items"][0]["receipt_no"] == "RC-2026-004"


def test_reimport_does_not_duplicate_or_override_accepted_evidence():
    link = migration.start_cutover()
    migration.commit(link["link_no"])
    before = store.sqlite.counts()
    first = store.sqlite.find_receipt("RC-2026-001")
    migration.reimport(link["link_no"])
    migration.reimport(link["link_no"])
    after = store.sqlite.counts()
    assert after == before
    second = store.sqlite.find_receipt("RC-2026-001")
    assert second["evidence"] == first["evidence"]
    assert second["accepted_at"] == first["accepted_at"]
    assert second["evidence_state"] == "已确认移交"


def test_rollback_restores_memory_and_legacy_handovers():
    link = migration.start_cutover()
    migration.commit(link["link_no"])
    # 新端确认一条交接被接收
    route_service.record_handover({
        "receipt_no": "HO-2026-050",
        "route_code": "ROUTE-2026-002",
        "from_operator": "保护站值班组",
        "to_operator": "巡护员王永康",
    })
    rolled, message = migration.rollback(link["link_no"])
    assert runtime.backend == BACKEND_MEMORY
    assert rolled["status"] == migration.ROLLED_BACK
    # 回滚后旧端仍能核对原来接受的交接
    handovers = route_service.handovers(route_code="ROUTE-2026-002")
    receipts = {item["receipt_no"] for item in handovers}
    assert "HO-2026-002" in receipts
    assert "HO-2026-050" in receipts
    wetland = route_service.handovers(route_code="ROUTE-2026-002")
    assert all(item["handover_state"] == "已接收" for item in wetland)
    # 内存旧端依旧是完整存量
    assert len(store.rows("patrol_route")) == 4
    assert len(store.rows("illegal_clue")) == 4


def test_commit_replays_legacy_changes_made_during_cutover_window():
    link = migration.start_cutover()
    # 切换窗口内旧端又受理了一条回执（尚未提交）
    clue = clue_service.clue_by_code("ILLE-2026-004")
    assert clue is not None
    clue_service.accept_receipt(clue)
    migration.commit(link["link_no"])
    receipt = store.sqlite.find_receipt("RC-2026-005")
    assert receipt is not None
    assert receipt["evidence_state"] == "已受理"
    assert receipt["clue_code"] == "ILLE-2026-004"
