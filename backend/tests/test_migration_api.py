"""切换/恢复/回滚与幂等导入的 API 级测试。"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app
from app.runtime import BACKEND_MEMORY, BACKEND_SQLITE, runtime
from app.store import store


def _start(client: TestClient, **payload) -> str:
    body = client.post("/api/migration/start", json=payload).json()
    assert body["ok"] is True
    return body["link"]["link_no"]


def test_verify_passes_before_commit(client: TestClient):
    link_no = _start(client)
    body = client.post("/api/migration/verify", json={"link_no": link_no}).json()
    assert body["ok"] is True
    assert body["checked"] == {"routes": 4, "clues": 4, "handovers": 2, "receipts": 2}
    assert body["problems"] == []


def test_verify_detects_missing_record_and_commit_is_blocked(client: TestClient):
    link_no = _start(client)
    # 人为把新库里的某条线索删掉，模拟导入不完整
    with store.sqlite.connect() as conn:
        conn.execute(
            "DELETE FROM module_rows WHERE module = 'illegal_clue' AND natural_key = ?",
            ("ILLE-2026-004",),
        )
        conn.commit()
    check = client.post("/api/migration/verify", json={"link_no": link_no}).json()
    assert check["ok"] is False
    assert any("ILLE-2026-004" in problem for problem in check["problems"])

    resp = client.post("/api/migration/commit", json={"link_no": link_no})
    assert resp.status_code == 409
    assert runtime.backend == BACKEND_MEMORY
    # 修复后可以照常提交
    store.sqlite.upsert_row(
        "illegal_clue", store.memory.find("illegal_clue", 4), source="memory"
    )
    resp = client.post("/api/migration/commit", json={"link_no": link_no})
    assert resp.status_code == 200
    assert runtime.backend == BACKEND_SQLITE


def test_commit_is_idempotent(client: TestClient):
    link_no = _start(client)
    assert client.post("/api/migration/commit", json={"link_no": link_no}).status_code == 200
    counts = store.sqlite.counts()
    assert client.post("/api/migration/commit", json={"link_no": link_no}).status_code == 200
    assert store.sqlite.counts() == counts


def test_start_twice_only_fills_gaps(client: TestClient):
    first = _start(client)
    counts = store.sqlite.counts()
    second = _start(client)
    assert second != first
    assert store.sqlite.counts() == counts


def test_receipt_cross_clue_reuse_rejected(client: TestClient):
    # RC-2026-004 属于 ILLE-2026-004，不能拿去给 ILLE-2026-002 续办
    resp = client.post(
        "/api/illegal_clue/2/handover",
        json={"receipt_no": "RC-2026-004", "handed_to": "XX森林公安分局"},
    )
    assert resp.status_code == 404
    assert "不能跨线索复用" in resp.json()["detail"]
    # 原线索状态没有被改动
    assert client.get("/api/illegal_clue/2").json()["status"] == "待审核"
    assert client.get("/api/illegal_clue/4").json()["status"] == "待审核"


def test_handover_requires_evidence_completion(client: TestClient):
    # 待补证据回执不能直接确认移交
    resp = client.post(
        "/api/illegal_clue/4/handover",
        json={"receipt_no": "RC-2026-004", "handed_to": "XX县自然资源局"},
    ).json()
    assert resp["ok"] is False
    assert "待补证据" in resp["message"]


def test_handover_duplicate_does_not_double_transition(client: TestClient):
    link_no = _start(client)
    client.post(
        "/api/illegal_clue/4/receipts",
        json={"receipt_no": "RC-2026-004", "evidence_state": "已受理", "evidence": "齐备"},
    )
    client.post("/api/migration/commit", json={"link_no": link_no})
    first = client.post(
        "/api/illegal_clue/4/handover",
        json={"receipt_no": "RC-2026-004", "handed_to": "XX县自然资源局"},
    ).json()
    assert first["ok"] is True
    before = store.sqlite.find_row("illegal_clue", 4)
    second = client.post(
        "/api/illegal_clue/4/handover",
        json={"receipt_no": "RC-2026-004", "handed_to": "XX县自然资源局"},
    ).json()
    assert second["ok"] is True
    after = store.sqlite.find_row("illegal_clue", 4)
    assert after["status"] == before["status"] == "已移交"
    receipts = client.get("/api/illegal_clue/4/receipts").json()["receipts"]
    assert len([r for r in receipts if r["receipt_no"] == "RC-2026-004"]) == 1


def test_route_evidence_endpoint_works_on_memory_and_sqlite(client: TestClient):
    memory_view = client.get("/api/cross/route/2/evidence").json()
    assert memory_view["backends"] == "memory"
    assert memory_view["route_code"] == "ROUTE-2026-002"
    assert {item["clue_code"] for item in memory_view["clues"]} == {
        "ILLE-2026-001", "ILLE-2026-004",
    }
    assert memory_view["pending_evidence"][0]["receipt_no"] == "RC-2026-004"

    link_no = _start(client)
    client.post("/api/migration/commit", json={"link_no": link_no})
    sqlite_view = client.get("/api/cross/route/2/evidence").json()
    assert sqlite_view["backends"] == "sqlite"
    assert sqlite_view["route_code"] == "ROUTE-2026-002"
    assert sqlite_view["handovers"][0]["receipt_no"] == "HO-2026-002"


def test_storage_status_reports_both_ends(client: TestClient):
    body = client.get("/api/storage/status").json()
    assert body["backend"] == "memory"
    assert body["memory"]["patrol_route"] == 4
    link_no = _start(client)
    client.post("/api/migration/commit", json={"link_no": link_no})
    body = client.get("/api/storage/status").json()
    assert body["backend"] == "sqlite"
    assert body["sqlite"]["patrol_route"] == 4


def test_partial_route_migration_keeps_other_routes_queryable(client: TestClient):
    link_no = _start(client, route_code="ROUTE-2026-002")
    assert client.post("/api/migration/commit", json={"link_no": link_no}).status_code == 200
    # 只迁了河谷湿地；其余旧端路线仍然可查，且编号不变
    codes = {row["路线编号"] for row in store.rows("patrol_route")}
    assert codes == {
        "ROUTE-2026-001", "ROUTE-2026-002", "ROUTE-2026-003", "ROUTE-2026-004",
    }
    assert client.get("/api/patrol_route/1").json()["路线编号"] == "ROUTE-2026-001"
    # 未迁移路线的跨模块线索查询仍走旧端
    clues = client.get("/api/cross/route/1/illegal-clues").json()["illegal_clues"]
    assert [item["线索编号"] for item in clues] == ["ILLE-2026-003"]
