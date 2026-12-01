"""违法线索领域服务：审核移交时生成办理回执，重复导入按回执号去重。"""
from __future__ import annotations

from typing import Any

from app.runtime import utc_now
from app.services.base import BaseModuleService
from app.store import store

PENDING_EVIDENCE = "待补证据"
ACCEPTED = "已受理"
CONFIRMED = "已确认移交"
ACCEPTED_STATES = (ACCEPTED, CONFIRMED)
RESUMABLE_STATES = (ACCEPTED, PENDING_EVIDENCE)


class IllegalClueService(BaseModuleService):
    MODULE = "illegal_clue"
    ENTITY = "线索"
    OPERATION_TERM = "审核移交"
    LIST_FIELDS = ["线索编号", "违法类型", "发现地点", "发现时间", "取证情况", "移交单位", "线索状态", "备注说明"]
    REQUIRED_FIELDS = ["线索编号", "违法类型", "发现地点"]
    STATUS_ORDER = ["草稿", "待审核", "已移交", "已反馈"]
    ACTION_RULES = {"审核移交": "已移交", "补充取证": "草稿", "确认反馈": "已反馈"}
    NEGATIVE_ACTIONS = []

    def next_clue_code(self) -> str:
        numbers: list[int] = []
        for row in store.rows(self.MODULE):
            tail = str(row.get("线索编号") or "").rsplit("-", 1)[-1]
            if tail.isdigit():
                numbers.append(int(tail))
        return f"ILLE-2026-{max(numbers, default=0) + 1:03d}"

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        prepared = dict(values)
        if not str(prepared.get("线索编号") or "").strip():
            prepared["线索编号"] = self.next_clue_code()
        return super().create_entry(prepared)

    def clue_by_code(self, clue_code: str) -> dict[str, Any] | None:
        for row in store.rows(self.MODULE):
            if str(row.get("线索编号") or "") == clue_code:
                return row
        return None

    # -- 回执 ---------------------------------------------------------
    def receipts(self, clue_id: int | None = None, *, clue_code: str | None = None) -> list[dict[str, Any]]:
        code = clue_code
        if code is None and clue_id is not None:
            clue = store.find(self.MODULE, clue_id)
            if clue is None:
                return []
            code = str(clue.get("线索编号") or "")
        return store.receipts(code)

    def get_receipt(self, receipt_no: str) -> dict[str, Any] | None:
        return store.find_receipt(receipt_no)

    def submit_receipt(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        """登记/'受理'一条线索办理回执（不直接改变线索状态）。

        旧页面审核移交时先受理回执（evidence_state=已受理），随后才送出审核回信。
        如果回信在路上、服务发生切换，回执已经落库，持原回执就能在新端续办。
        已受理回执重复提交不会覆盖已落库的证据。
        """
        receipt_no = str(values.get("receipt_no") or "").strip()
        clue_code = str(values.get("clue_code") or "").strip()
        if not receipt_no:
            return None, "缺少回执号 receipt_no"
        if not clue_code:
            return None, "缺少线索编号 clue_code"
        clue = self.clue_by_code(clue_code)
        if clue is None:
            return None, f"线索编号 {clue_code} 不存在"
        existing = store.find_receipt(receipt_no)
        payload = dict(values)
        payload["receipt_no"] = receipt_no
        payload["clue_code"] = clue_code
        payload.setdefault("action", "审核移交")
        payload.setdefault("operator", "管理局")
        payload.setdefault("source", "app")
        state = str(payload.get("evidence_state") or ACCEPTED)
        if existing is not None:
            current_state = str(existing.get("evidence_state") or "")
            if current_state == CONFIRMED:
                # 已确认移交是历史留痕，重复导入只补齐说明字段
                payload["evidence_state"] = CONFIRMED
                payload.setdefault("evidence", existing.get("evidence"))
                payload.setdefault("accepted_at", existing.get("accepted_at"))
            elif current_state == ACCEPTED:
                # 已受理证据不得被后续导入覆盖
                payload["evidence_state"] = ACCEPTED
                payload["evidence"] = existing.get("evidence")
                payload["accepted_at"] = existing.get("accepted_at")
                if not payload.get("evidence"):
                    payload["evidence"] = str(clue.get("取证情况") or "")
            else:
                payload["evidence_state"] = state
        else:
            payload["evidence_state"] = state
        if payload["evidence_state"] in ACCEPTED_STATES and not payload.get("accepted_at"):
            payload["accepted_at"] = utc_now()
        saved = store.upsert_receipt(payload)
        return saved, "线索办理回执已记录"

    def register_handover(
        self,
        clue_id: int,
        *,
        receipt_no: str,
        handed_to: str,
        evidence: str | None = None,
        operator: str | None = None,
        replay: bool = False,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str]:
        """审核移交：更新线索状态并写回执。

        返回 (线索, 回执, 消息)。同一回执号重复提交时，线索不会重复流转，
        回执证据保持首次受理的内容。
        """
        clue = store.find(self.MODULE, clue_id)
        if clue is None:
            return None, None, f"线索 {clue_id} 不存在或已归档"
        clue_code = str(clue.get("线索编号") or "")
        existing = store.find_receipt(receipt_no)
        if existing is not None and str(existing.get("clue_code")) not in ("", clue_code):
            return None, None, f"回执 {receipt_no} 已用于线索 {existing.get('clue_code')}，不能跨线索复用"
        if existing is not None:
            receipt = existing
            # 待补证据的回执要先补齐证据才能确认移交
            if str(receipt.get("evidence_state")) == PENDING_EVIDENCE and not replay:
                return clue, receipt, "该回执仍待补证据，补齐后再确认移交"
            if str(receipt.get("evidence_state")) != CONFIRMED:
                store.upsert_receipt({
                    **receipt,
                    "evidence_state": CONFIRMED,
                    "evidence": evidence or receipt.get("evidence") or str(clue.get("取证情况") or ""),
                    "handed_to": handed_to or receipt.get("handed_to") or "",
                    "accepted_at": receipt.get("accepted_at") or utc_now(),
                })
        else:
            store.upsert_receipt({
                "receipt_no": receipt_no,
                "clue_code": clue_code,
                "action": "审核移交",
                "evidence_state": CONFIRMED,
                "evidence": evidence or str(clue.get("取证情况") or ""),
                "handed_to": handed_to,
                "operator": operator or "管理局",
                "accepted_at": utc_now(),
                "note": f"审核移交给{handed_to}",
                "source": "app",
                "created_at": utc_now(),
            })

        if str(clue.get("status")) != "已移交":
            updated = store.update_entry(
                self.MODULE,
                clue_id,
                {
                    "status": "已移交",
                    "pending": False,
                    "线索状态": "已移交待立案" if str(clue.get("线索状态")) == "现场保护中" else clue.get("线索状态"),
                    "移交单位": handed_to,
                    "备注说明": f"回执 {receipt_no} 审核移交给{handed_to}",
                },
                action="审核移交",
                expected_status=clue_code,
                extra={"receipt_no": receipt_no},
            )
            assert updated is not None
            clue = updated
        return clue, store.find_receipt(receipt_no), f"线索已审核移交（回执 {receipt_no}）"

    def next_receipt_no(self) -> str:
        numbers: list[int] = []
        for row in store.receipts():
            tail = str(row.get("receipt_no") or "").rsplit("-", 1)[-1]
            if tail.isdigit():
                numbers.append(int(tail))
        return f"RC-2026-{max(numbers, default=0) + 1:03d}"

    def accept_receipt(self, clue: dict[str, Any]) -> dict[str, Any]:
        """旧页面审核移交时先受理回执；同一线索只保留一份“办理中”的受理回执。"""
        code = str(clue.get("线索编号") or "")
        for receipt in store.receipts(code):
            if (
                str(receipt.get("action")) == "审核移交"
                and str(receipt.get("evidence_state")) in ACCEPTED_STATES
            ):
                return receipt
        receipt = {
            "receipt_no": self.next_receipt_no(),
            "clue_code": code,
            "action": "审核移交",
            "evidence_state": ACCEPTED,
            "evidence": str(clue.get("取证情况") or ""),
            "handed_to": str(clue.get("移交单位") or ""),
            "operator": "管理局",
            "accepted_at": utc_now(),
            "note": "旧页面受理审核移交，审核回信待确认",
            "source": "app",
            "created_at": utc_now(),
        }
        return store.upsert_receipt(receipt)

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action != "审核移交":
            return super().run_action(entry_id, action)
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        # 兼容原接口：审核移交仍然把线索推进到“已移交”，
        # 同时落一份已受理回执，供切换中断后凭原回执续办。
        self.accept_receipt(entry)
        updated = store.update_entry(
            self.MODULE,
            entry_id,
            {"status": "已移交", "pending": False, "abnormal": False},
            action=action,
        )
        return updated, f"{self.ENTITY}已审核移交（回执待确认）"

    def evidence_state_of(self, clue_code: str) -> str:
        receipts = store.receipts(clue_code)
        states = {str(item.get("evidence_state") or "") for item in receipts}
        if CONFIRMED in states:
            return CONFIRMED
        if ACCEPTED in states:
            return ACCEPTED
        if PENDING_EVIDENCE in states:
            return PENDING_EVIDENCE
        return ""
