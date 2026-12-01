"""存储后端可观测性接口：当前内存/ SQLite 后端、各端计数与旧端流水。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app.runtime import runtime
from app.store import store

router = APIRouter(prefix="/api/storage", tags=["存储后端"])


@router.get("/status")
def storage_status() -> dict[str, Any]:
    memory = {
        "patrol_route": len(store.memory.rows("patrol_route")),
        "illegal_clue": len(store.memory.rows("illegal_clue")),
        "route_handover": len(store.memory.handovers()),
        "clue_receipt": len(store.memory.receipts()),
    }
    try:
        sqlite_counts = store.sqlite.counts()
    except Exception as error:  # pragma: no cover - 仅用于诊断
        sqlite_counts = {"error": str(error)}
    return {
        "ok": True,
        "backend": runtime.backend,
        "db_path": str(runtime.db_path),
        "var_dir": str(runtime.var_dir),
        "journal_seq": runtime.journal.last_seq(),
        "memory": memory,
        "sqlite": sqlite_counts,
    }
