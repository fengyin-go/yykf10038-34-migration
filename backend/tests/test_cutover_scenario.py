"""演练原任务叙述的完整场景：

1. 旧端打开原材料、凭线路存量迁移联从原号续办审核移交；
2. 保留河谷湿地原线上已移交线索作历史对照；
3. 同一路线准备一条待审线索（ILLE-2026-004）；
4. 旧页对待审线索送出审核，故意暂扣审核回信，让线路切换中断；
5. 恢复后持原回执从新端续办，再重复导入；
6. 重启新库对应的应用进程，检查编号、原链接、实际审核和已移交历史；
7. 回滚后核对旧端当时接受的交接。
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app
from app.runtime import BACKEND_MEMORY, BACKEND_SQLITE, runtime
from app.services.migration import list_links
from app.store import store


def _client() -> TestClient:
    return TestClient(app)


def test_full_cutover_crash_resume_and_rollback_story():
    client = _client()

    # -- 0. 旧端素材：河谷湿地路线 + 历史已移交线索 + 新增待审线索 --------------
    route = client.get("/api/patrol_route/2").json()
    assert route["路线编号"] == "ROUTE-2026-002"
    clue_list = client.get("/api/cross/route/2/illegal-clues").json()["illegal_clues"]
    by_code = {item["线索编号"]: item for item in clue_list}
    assert by_code["ILLE-2026-001"]["status"] == "已移交"   # 历史对照
    assert by_code["ILLE-2026-004"]["status"] == "待审核"   # 本次待审

    # 从违法线索列表页打开原材料（详情 + 回执）
    detail = client.get(f"/api/illegal_clue/{by_code['ILLE-2026-004']['id']}").json()
    assert detail["取证情况"].startswith("南码头外侧新增临时围堰")
    receipts = client.get(f"/api/illegal_clue/{detail['id']}/receipts").json()
    assert receipts["evidence_state"] == "待补证据"
    assert receipts["receipts"][0]["receipt_no"] == "RC-2026-004"

    # -- 1. 建立线路存量迁移联：导入内存存量到新库，尚未提交切换 ---------------
    started = client.post("/api/migration/start", json={"route_code": "ROUTE-2026-002"}).json()
    link_no = started["link"]["link_no"]
    assert started["link"]["status"] == "pending_commit"
    assert started["link"]["stats"]["route_count"] == 1
    assert started["link"]["stats"]["clue_count"] == 2

    # -- 2. 旧页对待审线索送出审核：先受理回执，审核回信被故意暂扣 ------------
    accepted = client.post(
        "/api/illegal_clue/4/receipts",
        json={
            "receipt_no": "RC-2026-004",
            "evidence_state": "已受理",
            "evidence": "临时围堰照片8张，已完成面积测量，施工方已核实为邻村合作社",
            "operator": "管理局张科长",
        },
    ).json()
    assert accepted["ok"] is True
    assert accepted["entry"]["evidence_state"] == "已受理"
    # 审核回信没有送达，线索状态仍是待审核
    assert client.get("/api/illegal_clue/4").json()["status"] == "待审核"

    # -- 3. 线路切换中断：进程按磁盘状态“失忆”，迁移联停在 pending_commit -------
    crash = client.post("/api/migration/simulate-crash").json()
    assert crash["ok"] is True
    assert crash["pending_link"] == link_no
    assert runtime.backend == BACKEND_MEMORY
    resumable = {item["receipt_no"]: item for item in crash["resumable_receipts"]}
    assert resumable["RC-2026-004"]["evidence_state"] == "已受理"
    assert resumable["RC-2026-004"]["resumable"] is True

    # -- 4. 恢复：重放旧端流水，切换到新库，回执仍待续办 -----------------------
    recovered = client.post("/api/migration/recover", json={"link_no": link_no}).json()
    assert recovered["ok"] is True
    assert recovered["link"]["status"] == "recovered"
    assert runtime.backend == BACKEND_SQLITE
    pending = {item["receipt_no"]: item for item in recovered["link"]["pending_receipts"]}
    assert pending["RC-2026-004"]["resumable"] is True
    assert pending["RC-2026-004"]["evidence_state"] == "已受理"

    # -- 5. 持原回执从新端续办审核移交 ---------------------------------------
    resumed = client.post(
        "/api/migration/resume",
        json={
            "link_no": link_no,
            "receipt_no": "RC-2026-004",
            "handed_to": "XX县自然资源局",
            "evidence": "临时围堰照片8张 + 面积测量记录1份",
        },
    ).json()
    assert resumed["ok"] is True
    assert resumed["original_clue_code"] == "ILLE-2026-004"
    assert resumed["clue"]["status"] == "已移交"
    assert resumed["clue"]["移交单位"] == "XX县自然资源局"
    assert resumed["receipt"]["evidence_state"] == "已确认移交"

    # -- 6. 重复导入：不产生重复记录，不覆盖已受理证据 -------------------------
    before = store.sqlite.counts()
    repeated = client.post("/api/migration/reimport", json={"link_no": link_no}).json()
    assert repeated["ok"] is True
    assert repeated["link"]["stats"]["reimport"]["inserted"] == {
        "route": 0, "clue": 0, "handover": 0, "receipt": 0,
    }
    assert store.sqlite.counts() == before

    # 再走一次旧端回执受理（滞后请求）也不覆盖已确认的证据
    stale = client.post(
        "/api/illegal_clue/4/receipts",
        json={"receipt_no": "RC-2026-004", "evidence_state": "待补证据", "evidence": "旧页面滞后请求"},
    ).json()
    assert stale["entry"]["evidence_state"] == "已确认移交"
    assert "面积测量" in stale["entry"]["evidence"]

    # -- 7. 重启新库对应的应用进程，复核编号/原链接/审核/历史 -----------------
    runtime.reload_from_disk()
    assert runtime.backend == BACKEND_SQLITE
    restarted = _client()

    route_after = restarted.get("/api/patrol_route/2").json()
    assert route_after["路线编号"] == "ROUTE-2026-002"
    assert route_after["路线名称"] == "河谷湿地巡护线B段"

    clues_after = {
        item["线索编号"]: item
        for item in restarted.get("/api/cross/route/2/illegal-clues").json()["illegal_clues"]
    }
    assert clues_after["ILLE-2026-001"]["status"] == "已移交"  # 历史对照保留
    assert clues_after["ILLE-2026-004"]["status"] == "已移交"
    assert clues_after["ILLE-2026-004"]["linked_route_id"] == 2  # 原路线引用保持

    history = restarted.get("/api/illegal_clue/1/receipts").json()
    assert history["receipts"][0]["receipt_no"] == "RC-2026-001"
    assert history["receipts"][0]["evidence_state"] == "已确认移交"

    # 巡护路线反查实际迁入的证据与迁移时仍待补的项
    evidence = restarted.get("/api/cross/route/2/evidence").json()
    assert evidence["route_code"] == "ROUTE-2026-002"
    assert evidence["backends"] == "sqlite"
    states = {(item["clue_code"], item["receipt_no"]): item for item in evidence["evidence"]}
    assert states[("ILLE-2026-001", "RC-2026-001")]["evidence_state"] == "已确认移交"
    assert states[("ILLE-2026-004", "RC-2026-004")]["evidence_state"] == "已确认移交"
    assert all(item["receipt_no"] != "RC-2026-004" for item in evidence["pending_evidence"])
    handover_codes = {item["receipt_no"] for item in evidence["handovers"]}
    assert "HO-2026-002" in handover_codes

    # 迁移联核对：原编号与原路线引用
    reconcile = restarted.get(f"/api/migration/links/{link_no}").json()
    wetland = next(r for r in reconcile["routes"] if r["original_code"] == "ROUTE-2026-002")
    assert wetland["original_id"] == 2 and wetland["imported_id"] == 2
    assert wetland["accepted_handovers"][0]["receipt_no"] == "HO-2026-002"
    clue_map = {clue["original_code"]: clue for clue in wetland["clues"]}
    assert clue_map["ILLE-2026-004"]["original_route_id"] == 2

    # -- 8. 回滚：核对旧端当时接受的交接 ------------------------------------
    rollback = restarted.post("/api/migration/rollback", json={"link_no": link_no}).json()
    assert rollback["ok"] is True
    assert runtime.backend == BACKEND_MEMORY
    legacy = restarted.get("/api/patrol_route/2/handovers").json()
    assert [item["receipt_no"] for item in legacy["handovers"]] == ["HO-2026-002"]
    assert legacy["handovers"][0]["handover_state"] == "已接收"
    assert legacy["handovers"][0]["received_at"] == "2026-11-20T09:30:00+00:00"
    # 旧端线索清单完整（回滚不改旧端历史）
    legacy_clues = {
        item["线索编号"]: item
        for item in restarted.get("/api/cross/route/2/illegal-clues").json()["illegal_clues"]
    }
    assert set(legacy_clues) == {"ILLE-2026-001", "ILLE-2026-004"}


def test_links_are_listed_with_backend_visibility():
    client = _client()
    started = client.post("/api/migration/start", json={}).json()
    link_no = started["link"]["link_no"]
    status = client.get("/api/migration/status").json()
    assert status["backend"] == BACKEND_MEMORY
    assert any(link["link_no"] == link_no for link in status["links"])
    assert store.sqlite.counts()["patrol_route"] == 4
    assert len(list_links()) == 1
