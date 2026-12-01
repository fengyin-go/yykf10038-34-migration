"""存量迁移：内存旧端 → SQLite 新端的两阶段切换、恢复与回滚。

流程：
1. ``start_cutover`` 建迁移联，把巡护路线、巡护交接、违法线索和线索回执
   按自然键/回执号幂等写入新库；此时还不切换读路径（status=pending_commit）。
2. ``commit`` 重放切换窗口内旧端产生的流水，翻转运行期后端，迁移联置 committed。
   这一步可以重复调用，不会产生重复记录。
3. 进程在 1 和 2 之间中断时，``recover`` 可以接着完成，并把旧端已受理但
   尚未确认的回执列出来，供持原回执从新端续办。
4. ``rollback`` 重建内存旧端（种子 + 流水）并切回内存，新库文件保留备查；
   回滚后可核对旧端当时接收的交接。
"""
from __future__ import annotations

import json
from typing import Any

from app.runtime import BACKEND_MEMORY, BACKEND_SQLITE, runtime, utc_now
from app.services.illegal_clue import IllegalClueService
from app.services.patrol_route import PatrolRouteService
from app.sqlite_store import natural_key
from app.store import store

PENDING = "pending_commit"
MIGRATING = "migrating"
COMMITTED = "committed"
RECOVERED = "recovered"
ROLLED_BACK = "rolled_back"

route_service = PatrolRouteService()
clue_service = IllegalClueService()


def _new_link_no() -> str:
    stamp = utc_now()[:10].replace("-", "")
    existing = {item["link_no"] for item in store.sqlite.list_links()}
    index = 1
    while f"MIG-{stamp}-{index:03d}" in existing:
        index += 1
    return f"MIG-{stamp}-{index:03d}"


def _legacy_source() -> dict[str, Any]:
    """从内存旧端读出待迁移的存量（路线、交接、线索、回执）。"""
    routes = [dict(row) for row in store.memory.rows("patrol_route")]
    clues = [dict(row) for row in store.memory.rows("illegal_clue")]
    handovers = [dict(row) for row in store.memory.handovers()]
    receipts = [dict(row) for row in store.memory.receipts()]
    return {
        "routes": routes,
        "clues": clues,
        "handovers": handovers,
        "receipts": receipts,
    }


def _route_code_map(routes: list[dict[str, Any]]) -> dict[int, str]:
    return {int(row.get("id", 0)): str(row.get("路线编号") or "") for row in routes}


def start_cutover(*, route_code: str | None = None, note: str | None = None) -> dict[str, Any]:
    """导入存量到新库，进入待切换状态。重复调用只补缺，不重复建记录。"""
    store.sqlite.ensure_schema()
    source = _legacy_source()
    routes = source["routes"]
    if route_code:
        routes = [row for row in routes if str(row.get("路线编号") or "") == route_code]
        if not routes:
            raise ValueError(f"路线编号 {route_code} 不存在于旧端")
    route_ids = {int(row.get("id", 0)) for row in routes}
    route_codes = {str(row.get("路线编号") or "") for row in routes}
    clues = [row for row in source["clues"] if int(row.get("linked_route_id") or 0) in route_ids]
    handovers = [row for row in source["handovers"] if str(row.get("route_code") or "") in route_codes]
    clue_codes = {str(row.get("线索编号") or "") for row in clues}
    receipts = [row for row in source["receipts"] if str(row.get("clue_code") or "") in clue_codes]

    link_no = _new_link_no()
    snapshot_seq = runtime.journal.last_seq()
    link = store.sqlite.ensure_link(
        link_no,
        kind="batch",
        route_code=route_code,
        original_route_id=int(routes[0]["id"]) if route_code and routes else None,
        status=MIGRATING,
        snapshot_seq=snapshot_seq,
        started_at=utc_now(),
        note=note or "巡护路线与违法线索存量迁移",
    )

    now = utc_now()
    imported = {"route": 0, "clue": 0, "handover": 0, "receipt": 0}
    codes = _route_code_map(routes)
    for route in routes:
        saved, created = store.sqlite.upsert_row(
            "patrol_route", route, source="memory", link_no=link_no, migrated_at=now
        )
        imported["route"] += int(created)
        code = str(route.get("路线编号") or natural_key("patrol_route", route))
        store.sqlite.add_item(
            link_no, "route", code,
            original_id=int(route.get("id", 0)),
            imported_id=int(saved.get("id", 0)),
            state="migrated",
            detail={"route_name": route.get("路线名称"), "status": route.get("status")},
            updated_at=now,
        )
    for handover in handovers:
        saved, created = store.sqlite.upsert_handover(
            handover, source="memory", link_no=link_no, migrated_at=now
        )
        imported["handover"] += int(created)
        store.sqlite.add_item(
            link_no, "handover", str(handover.get("receipt_no")),
            original_id=None,
            imported_id=None,
            state="migrated",
            detail={
                "route_code": handover.get("route_code"),
                "handover_state": saved.get("handover_state"),
                "received_at": saved.get("received_at"),
                "accepted": str(saved.get("handover_state")) == "已接收",
            },
            updated_at=now,
        )
    for clue in clues:
        saved, created = store.sqlite.upsert_row(
            "illegal_clue", clue, source="memory", link_no=link_no, migrated_at=now
        )
        imported["clue"] += int(created)
        code = str(clue.get("线索编号") or natural_key("illegal_clue", clue))
        linked_route_id = clue.get("linked_route_id")
        store.sqlite.add_item(
            link_no, "clue", code,
            original_id=int(clue.get("id", 0)),
            imported_id=int(saved.get("id", 0)),
            state="migrated",
            detail={
                "status": clue.get("status"),
                "linked_route_id": linked_route_id,
                "linked_route_code": codes.get(int(linked_route_id or 0), ""),
            },
            updated_at=now,
        )
    for receipt in receipts:
        saved, created = store.sqlite.upsert_receipt(
            receipt, source="memory", link_no=link_no, migrated_at=now
        )
        imported["receipt"] += int(created)
        store.sqlite.add_item(
            link_no, "receipt", str(receipt.get("receipt_no")),
            original_id=None,
            imported_id=None,
            state="migrated",
            detail={
                "clue_code": receipt.get("clue_code"),
                "evidence_state": saved.get("evidence_state"),
                "accepted_at": saved.get("accepted_at"),
            },
            updated_at=now,
        )

    stats = {
        "route_count": len(routes),
        "clue_count": len(clues),
        "handover_count": len(handovers),
        "receipt_count": len(receipts),
        "new_records": imported,
        "snapshot_seq": snapshot_seq,
    }
    store.sqlite.save_link(link_no, status=PENDING, stats=stats)
    return get_link(link_no) or link


def _replay_journal(link_no: str, snapshot_seq: int) -> int:
    """把切换窗口内旧端流水重放到新库，返回重放条数。"""
    events = runtime.journal.read(after_seq=snapshot_seq)
    applied = 0
    now = utc_now()
    for event in events:
        kind = event.get("kind")
        if kind in ("entry_upsert", "action"):
            module = event.get("module")
            entry = event.get("entry")
            if module not in ("patrol_route", "illegal_clue") or not isinstance(entry, dict):
                continue
            saved, _ = store.sqlite.upsert_row(
                module, entry, source="memory-replay", link_no=link_no,
                migrated_at=now, force=True,
            )
            code = str(
                entry.get("路线编号") or entry.get("线索编号")
                or natural_key(module, entry)
            )
            item_type = "route" if module == "patrol_route" else "clue"
            store.sqlite.add_item(
                link_no, item_type, code,
                original_id=int(entry.get("id", 0)),
                imported_id=int(saved.get("id", 0)),
                state="replayed",
                detail={"status": saved.get("status"), "seq": event.get("seq")},
                updated_at=now,
            )
            applied += 1
        elif kind == "handover_upsert":
            handover = event.get("handover")
            if not isinstance(handover, dict):
                continue
            saved, _ = store.sqlite.upsert_handover(
                handover, source="memory-replay", link_no=link_no,
                migrated_at=now, force=True,
            )
            store.sqlite.add_item(
                link_no, "handover", str(handover.get("receipt_no")),
                original_id=None,
                imported_id=None,
                state="replayed",
                detail={
                    "route_code": saved.get("route_code"),
                    "handover_state": saved.get("handover_state"),
                    "received_at": saved.get("received_at"),
                    "accepted": str(saved.get("handover_state")) == "已接收",
                    "seq": event.get("seq"),
                },
                updated_at=now,
            )
            applied += 1
        elif kind == "receipt_upsert":
            receipt = event.get("receipt")
            if not isinstance(receipt, dict):
                continue
            saved, _ = store.sqlite.upsert_receipt(
                receipt, source="memory-replay", link_no=link_no,
                migrated_at=now, force=True,
            )
            store.sqlite.add_item(
                link_no, "receipt", str(receipt.get("receipt_no")),
                original_id=None,
                imported_id=None,
                state="replayed",
                detail={
                    "clue_code": saved.get("clue_code"),
                    "evidence_state": saved.get("evidence_state"),
                    "accepted_at": saved.get("accepted_at"),
                    "seq": event.get("seq"),
                },
                updated_at=now,
            )
            applied += 1
    return applied


def commit(link_no: str, *, recovered: bool = False) -> tuple[dict[str, Any] | None, str]:
    link = get_link(link_no)
    if link is None:
        return None, f"迁移联 {link_no} 不存在"
    if link["status"] == ROLLED_BACK:
        # 回滚后再次导入：存量已在新库，补齐切换窗口流水即可
        pass
    if link["status"] in (COMMITTED, RECOVERED) and runtime.backend == BACKEND_SQLITE:
        return public_link(link), "迁移已提交（幂等）"
    snapshot_seq = int(link.get("snapshot_seq") or 0)
    # 先把切换窗口内旧端流水重放到新库，再整体校验；重放本身是幂等的，
    # 校验不通过时进程仍停留在旧端，可修复后重复调用。
    replayed = _replay_journal(link_no, snapshot_seq)
    check, check_message = verify(link_no)
    if check is not None and not check["ok"]:
        return public_link(link), f"切换中止：{check_message}；仍停留在{link.get('status')}状态"
    runtime.set_backend(BACKEND_SQLITE)
    target = RECOVERED if recovered else COMMITTED
    stats = dict(link.get("stats") or {})
    stats["replayed"] = replayed
    if recovered:
        stats["recovered_at"] = utc_now()
    store.sqlite.save_link(
        link_no,
        status=target,
        committed_at=link.get("committed_at") or utc_now(),
        stats=stats,
    )
    updated = get_link(link_no)
    assert updated is not None
    message = "切换已恢复并完成" if recovered else "切换已提交"
    if replayed:
        message += f"，重放旧端流水 {replayed} 条"
    return public_link(updated), message


def recover(link_no: str) -> tuple[dict[str, Any] | None, str]:
    link = get_link(link_no)
    if link is None:
        return None, f"迁移联 {link_no} 不存在"
    if link["status"] == MIGRATING:
        # 导入过程本身被打断：重新做一遍幂等导入
        start_cutover(route_code=link.get("route_code"), note=link.get("note"))
        store.sqlite.save_link(
            link_no,
            status=PENDING,
            snapshot_seq=int(link.get("snapshot_seq") or 0),
        )
    return commit(link_no, recovered=True)


def _receipt_rank(receipt: dict[str, Any]) -> int:
    state = str(receipt.get("evidence_state") or "")
    return {"待补证据": 1, "已受理": 2, "已确认移交": 3}.get(state, 0)


def rollback(link_no: str) -> tuple[dict[str, Any] | None, str]:
    link = get_link(link_no)
    if link is None:
        return None, f"迁移联 {link_no} 不存在"
    if link["status"] == ROLLED_BACK and runtime.backend == BACKEND_MEMORY:
        return public_link(link), "已回滚到内存旧端（幂等）"
    applied = store.rebuild_memory_from_journal()
    # 新端在切换后新增/推进的交接与回执带回旧端：回滚不丢审计留痕；
    # 只能升级（待补证据 → 已受理 → 已确认移交、待接收 → 已接收），不降级。
    carried = {"handover": 0, "receipt": 0}
    for handover in store.sqlite.list_handovers():
        payload = dict(handover)
        existing = store.memory.find_handover(str(handover.get("receipt_no")))
        if existing is not None:
            if (
                str(existing.get("handover_state")) != "已接收"
                and str(payload.get("handover_state")) == "已接收"
            ):
                payload["source"] = "sqlite-rollback"
                store.memory.insert_handover(payload)
                runtime.journal.append({
                    "kind": "handover_upsert",
                    "receipt_no": payload.get("receipt_no"),
                    "handover": payload,
                })
                carried["handover"] += 1
            continue
        payload["source"] = "sqlite-rollback"
        store.memory.insert_handover(payload)
        runtime.journal.append({
            "kind": "handover_upsert",
            "receipt_no": payload.get("receipt_no"),
            "handover": payload,
        })
        carried["handover"] += 1
    for receipt in store.sqlite.list_receipts():
        payload = dict(receipt)
        existing = store.memory.find_receipt(str(receipt.get("receipt_no")))
        if existing is not None:
            if _receipt_rank(payload) > _receipt_rank(existing):
                payload["source"] = "sqlite-rollback"
                store.memory.upsert_receipt(payload)
                runtime.journal.append({
                    "kind": "receipt_upsert",
                    "receipt_no": payload.get("receipt_no"),
                    "receipt": payload,
                })
                carried["receipt"] += 1
            continue
        payload["source"] = "sqlite-rollback"
        store.memory.upsert_receipt(payload)
        runtime.journal.append({
            "kind": "receipt_upsert",
            "receipt_no": payload.get("receipt_no"),
            "receipt": payload,
        })
        carried["receipt"] += 1
    runtime.set_backend(BACKEND_MEMORY)
    stats = dict(link.get("stats") or {})
    stats["rollback_at"] = utc_now()
    stats["journal_rebuilt"] = applied
    stats["carried_over"] = carried
    stats["rollback_links"] = int(stats.get("rollback_links", 0)) + 1
    store.sqlite.save_link(link_no, status=ROLLED_BACK, stats=stats)
    updated = get_link(link_no)
    assert updated is not None
    return (
        public_link(updated),
        f"已回滚到内存旧端，重建旧端流水 {applied.get('applied', 0)} 条，"
        f"带回新端交接 {carried['handover']} 条、回执 {carried['receipt']} 条；新库文件保留备查",
    )


def reimport(link_no: str) -> tuple[dict[str, Any] | None, str]:
    """重复导入同一批存量：只补齐缺失记录，不覆盖新端已受理的证据。"""
    link = get_link(link_no)
    if link is None:
        return None, f"迁移联 {link_no} 不存在"
    store.rebuild_memory_from_journal()
    route_code = link.get("route_code")
    source = _legacy_source()
    routes = source["routes"]
    if route_code:
        routes = [row for row in routes if str(row.get("路线编号") or "") == route_code]
    route_ids = {int(row.get("id", 0)) for row in routes}
    route_codes = {str(row.get("路线编号") or "") for row in routes}
    clues = [row for row in source["clues"] if int(row.get("linked_route_id") or 0) in route_ids]
    clue_codes = {str(row.get("线索编号") or "") for row in clues}
    handovers = [row for row in source["handovers"] if str(row.get("route_code") or "") in route_codes]
    receipts = [row for row in source["receipts"] if str(row.get("clue_code") or "") in clue_codes]

    before = store.sqlite.counts()
    now = utc_now()
    imported = {"route": 0, "clue": 0, "handover": 0, "receipt": 0}
    for route in routes:
        _, created = store.sqlite.upsert_row(
            "patrol_route", route, source="memory-reimport", link_no=link_no, migrated_at=now
        )
        imported["route"] += int(created)
    for handover in handovers:
        _, created = store.sqlite.upsert_handover(
            handover, source="memory-reimport", link_no=link_no, migrated_at=now
        )
        imported["handover"] += int(created)
    for clue in clues:
        _, created = store.sqlite.upsert_row(
            "illegal_clue", clue, source="memory-reimport", link_no=link_no, migrated_at=now
        )
        imported["clue"] += int(created)
    for receipt in receipts:
        _, created = store.sqlite.upsert_receipt(
            receipt, source="memory-reimport", link_no=link_no, migrated_at=now
        )
        imported["receipt"] += int(created)
    after = store.sqlite.counts()
    stats = dict(link.get("stats") or {})
    stats["reimport"] = {
        "at": utc_now(),
        "inserted": imported,
        "before": before,
        "after": after,
    }
    store.sqlite.save_link(link_no, stats=stats)
    updated = get_link(link_no)
    assert updated is not None
    return public_link(updated), "重复导入完成：已存在的记录未重复写入"


def verify(link_no: str) -> tuple[dict[str, Any] | None, str]:
    """切换前验证：新库记录数、自然键、交接接收状态、回执证据都与旧端一致。

    验证不通过就报错，由调用方决定停留在内存旧端还是修复后重试。
    """
    link = get_link(link_no)
    if link is None:
        return None, f"迁移联 {link_no} 不存在"
    route_code = link.get("route_code")
    source = _legacy_source()
    routes = source["routes"]
    if route_code:
        routes = [row for row in routes if str(row.get("路线编号") or "") == route_code]
    route_ids = {int(row.get("id", 0)) for row in routes}
    route_codes = {str(row.get("路线编号") or "") for row in routes}
    clues = [row for row in source["clues"] if int(row.get("linked_route_id") or 0) in route_ids]
    clue_codes = {str(row.get("线索编号") or "") for row in clues}
    handovers = [row for row in source["handovers"] if str(row.get("route_code") or "") in route_codes]
    receipts = [row for row in source["receipts"] if str(row.get("clue_code") or "") in clue_codes]

    problems: list[str] = []
    for route in routes:
        key = natural_key("patrol_route", route)
        saved = store.sqlite.find_row_by_key("patrol_route", key)
        if saved is None:
            problems.append(f"路线 {key} 未迁入")
        elif str(saved.get("路线名称")) != str(route.get("路线名称")):
            problems.append(f"路线 {key} 名称不一致")
    for clue in clues:
        key = natural_key("illegal_clue", clue)
        saved = store.sqlite.find_row_by_key("illegal_clue", key)
        if saved is None:
            problems.append(f"线索 {key} 未迁入")
        elif int(saved.get("linked_route_id") or 0) != int(clue.get("linked_route_id") or 0):
            problems.append(f"线索 {key} 原路线引用不一致")
    for handover in handovers:
        saved = store.sqlite.find_handover(str(handover.get("receipt_no")))
        if saved is None:
            problems.append(f"交接 {handover.get('receipt_no')} 未迁入")
        elif str(handover.get("handover_state")) == "已接收":
            if str(saved.get("handover_state")) != "已接收" or not saved.get("received_at"):
                problems.append(f"交接 {handover.get('receipt_no')} 接收状态丢失")
    for receipt in receipts:
        saved = store.sqlite.find_receipt(str(receipt.get("receipt_no")))
        if saved is None:
            problems.append(f"回执 {receipt.get('receipt_no')} 未迁入")
        elif _receipt_rank(saved) < _receipt_rank(receipt):
            problems.append(f"回执 {receipt.get('receipt_no')} 证据被降级")

    result = {
        "link_no": link_no,
        "ok": not problems,
        "problems": problems,
        "checked": {
            "routes": len(routes),
            "clues": len(clues),
            "handovers": len(handovers),
            "receipts": len(receipts),
        },
        "counts": store.sqlite.counts(),
    }
    return result, "验证通过" if not problems else f"验证发现 {len(problems)} 个问题"


def get_link(link_no: str) -> dict[str, Any] | None:
    return store.sqlite.get_link(link_no)


def list_links() -> list[dict[str, Any]]:
    return [public_link(link) for link in store.sqlite.list_links()]


def public_link(link: dict[str, Any]) -> dict[str, Any]:
    """迁移联的对外视图：补上当前后端和可续办回执。"""
    view = dict(link)
    view["current_backend"] = runtime.backend
    if view.get("status") in (PENDING, COMMITTED, RECOVERED, ROLLED_BACK):
        view["pending_receipts"] = pending_receipts(link["link_no"])
    return view


def _merge_window_receipts(link_no: str, snapshot_seq: int, clue_codes: list[str]) -> list[dict[str, Any]]:
    """新库回执 + 切换窗口内旧端流水，得到“当前实际状态”。

    切换中断时新库还停在导入快照，旧主页刚受理的回执只在流水里；
    把它叠加上来，恢复前也能看到哪张回执可以续办。
    """
    merged: dict[str, dict[str, Any]] = {
        str(receipt.get("receipt_no")): dict(receipt)
        for receipt in store.sqlite.list_receipts()
        if str(receipt.get("clue_code") or "") in clue_codes
    }
    for event in runtime.journal.read(after_seq=snapshot_seq):
        if event.get("kind") != "receipt_upsert":
            continue
        receipt = event.get("receipt")
        if not isinstance(receipt, dict):
            continue
        receipt_no = str(receipt.get("receipt_no"))
        if str(receipt.get("clue_code") or "") not in clue_codes:
            continue
        current = merged.get(receipt_no)
        candidate = dict(receipt)
        if current is not None and current.get("evidence_state") == "已确认移交":
            candidate["evidence_state"] = "已确认移交"
            candidate["evidence"] = current.get("evidence")
            candidate["accepted_at"] = current.get("accepted_at")
        merged[receipt_no] = candidate
    return list(merged.values())


def pending_receipts(link_no: str) -> list[dict[str, Any]]:
    """迁移联下仍可续办的回执：以新库 + 切换窗口流水为准。

    返回两类，``resumable`` 标出能否直接续办审核移交：
    - 已受理：审核已受理、回信未确认，可持原回执续办；
    - 待补证据：迁移时证据还不齐，需先补证据。
    """
    link = get_link(link_no)
    snapshot_seq = int((link or {}).get("snapshot_seq") or 0)
    items = store.sqlite.list_items(link_no)
    clue_codes = sorted({
        str(item.get("original_code"))
        for item in items
        if item.get("item_type") == "clue"
    })
    result: list[dict[str, Any]] = []
    for receipt in _merge_window_receipts(link_no, snapshot_seq, clue_codes):
        state = str(receipt.get("evidence_state") or "")
        if state not in ("已受理", "待补证据"):
            continue
        result.append({
            "receipt_no": receipt.get("receipt_no"),
            "clue_code": receipt.get("clue_code"),
            "evidence_state": state,
            "evidence": receipt.get("evidence"),
            "accepted_at": receipt.get("accepted_at"),
            "action": "续办审核移交",
            "resumable": state == "已受理",
        })
    result.sort(key=lambda item: (not item["resumable"], str(item["receipt_no"])))
    return result


def resume(link_no: str, receipt_no: str, *, handed_to: str | None = None,
           evidence: str | None = None, operator: str | None = None) -> tuple[dict[str, Any] | None, str]:
    """凭迁移联里的原回执，从新端按原线索编号续办审核移交。"""
    link = get_link(link_no)
    if link is None:
        return None, f"迁移联 {link_no} 不存在"
    receipt = store.sqlite.find_receipt(receipt_no)
    if receipt is None:
        return None, f"新库中没有回执 {receipt_no}"
    clue_code = str(receipt.get("clue_code") or "")
    item = next(
        (
            item for item in store.sqlite.list_items(link_no)
            if item.get("item_type") == "clue" and item.get("original_code") == clue_code
        ),
        None,
    )
    if item is None:
        return None, f"回执 {receipt_no} 对应的线索 {clue_code} 不在迁移联 {link_no} 内"
    clue = clue_service.clue_by_code(clue_code)
    if clue is None:
        return None, f"新库中没有线索 {clue_code}"
    target_unit = handed_to or str(clue.get("移交单位") or "")
    if not target_unit or target_unit == "待移交":
        return None, "缺少移交单位 handed_to"
    clue_row, receipt_row, message = clue_service.register_handover(
        int(clue.get("id", 0)),
        receipt_no=receipt_no,
        handed_to=target_unit,
        evidence=evidence,
        operator=operator,
    )
    if clue_row is None:
        return None, message
    return {
        "link_no": link_no,
        "original_clue_code": clue_code,
        "original_clue_id": item.get("original_id"),
        "clue": clue_row,
        "receipt": receipt_row,
        "backend": runtime.backend,
    }, message


def reconcile(link_no: str) -> tuple[dict[str, Any] | None, str]:
    """凭迁移联核对：原编号、迁入记录、原路线引用、交接与证据状态。"""
    link = get_link(link_no)
    if link is None:
        return None, f"迁移联 {link_no} 不存在"
    items = store.sqlite.list_items(link_no)
    routes: list[dict[str, Any]] = []
    route_index: dict[str, dict[str, Any]] = {}
    for item in items:
        if item.get("item_type") != "route":
            continue
        code = item.get("original_code")
        detail = item.get("detail") or {}
        current = store.sqlite.find_row("patrol_route", int(item.get("imported_id") or 0))
        handovers = [
            {
                "receipt_no": h.get("receipt_no"),
                "handover_state": h.get("handover_state"),
                "received_at": h.get("received_at"),
                "from_operator": h.get("from_operator"),
                "to_operator": h.get("to_operator"),
            }
            for h in store.sqlite.list_handovers(code)
        ]
        clues: list[dict[str, Any]] = []
        for clue_item in items:
            if clue_item.get("item_type") != "clue":
                continue
            clue_detail = clue_item.get("detail") or {}
            if str(clue_detail.get("linked_route_code") or "") != str(code):
                continue
            clue_code = clue_item.get("original_code")
            clue_row = store.sqlite.find_row("illegal_clue", int(clue_item.get("imported_id") or 0))
            receipts = [
                {
                    "receipt_no": r.get("receipt_no"),
                    "evidence_state": r.get("evidence_state"),
                    "accepted_at": r.get("accepted_at"),
                    "evidence": r.get("evidence"),
                    "handed_to": r.get("handed_to"),
                }
                for r in store.sqlite.list_receipts(clue_code)
            ]
            clues.append({
                "original_code": clue_code,
                "original_id": clue_item.get("original_id"),
                "imported_id": clue_item.get("imported_id"),
                "original_route_id": clue_detail.get("linked_route_id"),
                "original_route_code": clue_detail.get("linked_route_code"),
                "status": (clue_row or {}).get("status"),
                "receipts": receipts,
                "pending_evidence_items": [
                    r for r in receipts if r.get("evidence_state") == "待补证据"
                ],
            })
        entry = {
            "original_code": code,
            "original_id": item.get("original_id"),
            "imported_id": item.get("imported_id"),
            "route_name": detail.get("route_name"),
            "current_status": (current or {}).get("status"),
            "handovers": handovers,
            "accepted_handovers": [h for h in handovers if h.get("handover_state") == "已接收"],
            "clues": clues,
        }
        routes.append(entry)
        route_index[str(code)] = entry
    return {
        "link": public_link(link),
        "routes": routes,
        "counts": store.sqlite.counts(),
    }, f"迁移联 {link_no} 核对完成"
