"""SQLite 新库：巡护路线、违法线索、巡护交接和线索回执的持久化实现。

设计取舍：
- 业务字段仍然放在 JSON payload 里，避免为每个模块建一套列；
  线路号/线索号作为自然键单独成列，用于幂等导入和回查。
- 巡护交接、线索回执各自成表，按 receipt_no 去重；
  已受理（accepted=1）的证据一旦落库，后续重复导入不得降级或清空。
- 迁移联（migration_link）与迁移明细（migration_item）记录原编号与原 ID，
  迁移后仍可核对“这条线路原来叫什么号、当时接收了哪些线索”。
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS module_rows (
    module        TEXT    NOT NULL,
    id            INTEGER NOT NULL,
    natural_key   TEXT    NOT NULL,
    status        TEXT    NOT NULL DEFAULT '',
    pending       INTEGER NOT NULL DEFAULT 0,
    abnormal      INTEGER NOT NULL DEFAULT 0,
    payload       TEXT    NOT NULL,
    source        TEXT    NOT NULL DEFAULT 'memory',
    migration_link TEXT,
    migrated_at   TEXT,
    updated_at    TEXT,
    PRIMARY KEY (module, id)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_module_rows_natural
    ON module_rows (module, natural_key);

CREATE TABLE IF NOT EXISTS route_handover (
    receipt_no    TEXT PRIMARY KEY,
    route_code    TEXT NOT NULL,
    route_name    TEXT,
    handover_state TEXT NOT NULL DEFAULT '',
    accepted      INTEGER NOT NULL DEFAULT 0,
    received_at   TEXT,
    payload       TEXT NOT NULL,
    source        TEXT NOT NULL DEFAULT 'memory',
    migration_link TEXT,
    migrated_at   TEXT,
    updated_at    TEXT
);
CREATE INDEX IF NOT EXISTS ix_route_handover_route
    ON route_handover (route_code);

CREATE TABLE IF NOT EXISTS clue_receipt (
    receipt_no    TEXT PRIMARY KEY,
    clue_code     TEXT NOT NULL,
    action        TEXT NOT NULL DEFAULT '',
    evidence_state TEXT NOT NULL DEFAULT '',
    accepted      INTEGER NOT NULL DEFAULT 0,
    evidence      TEXT,
    accepted_at   TEXT,
    handed_to     TEXT,
    operator      TEXT,
    payload       TEXT NOT NULL,
    source        TEXT NOT NULL DEFAULT 'memory',
    migration_link TEXT,
    migrated_at   TEXT,
    updated_at    TEXT
);
CREATE INDEX IF NOT EXISTS ix_clue_receipt_clue
    ON clue_receipt (clue_code);

CREATE TABLE IF NOT EXISTS migration_link (
    link_no        TEXT PRIMARY KEY,
    kind           TEXT NOT NULL,
    route_code     TEXT,
    original_route_id INTEGER,
    status         TEXT NOT NULL,
    snapshot_seq   INTEGER NOT NULL DEFAULT 0,
    started_at     TEXT,
    committed_at   TEXT,
    note           TEXT,
    stats          TEXT
);

CREATE TABLE IF NOT EXISTS migration_item (
    link_no        TEXT NOT NULL,
    item_type      TEXT NOT NULL,
    original_code  TEXT NOT NULL,
    original_id    INTEGER,
    imported_id    INTEGER,
    state          TEXT NOT NULL,
    detail         TEXT,
    updated_at     TEXT,
    PRIMARY KEY (link_no, item_type, original_code)
);
"""


def natural_key(module: str, row: dict[str, Any]) -> str:
    """业务自然键：路线用路线编号、线索用线索编号，缺失时退回原 ID。"""
    if module == "patrol_route":
        return str(row.get("路线编号") or f"id:{row.get('id')}")
    if module == "illegal_clue":
        return str(row.get("线索编号") or f"id:{row.get('id')}")
    return f"id:{row.get('id')}"


def row_code(module: str, row: dict[str, Any]) -> str:
    if module == "patrol_route":
        return str(row.get("路线编号") or "")
    if module == "illegal_clue":
        return str(row.get("线索编号") or "")
    return ""


class SQLiteStore:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self._write_lock = threading.RLock()
        self._schema_ready = False

    # -- 连接与建表 ---------------------------------------------------
    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
        finally:
            conn.close()

    def ensure_schema(self) -> None:
        with self._write_lock:
            if self._schema_ready and self.db_path.exists():
                return
            with self.connect() as conn:
                conn.execute("PRAGMA journal_mode = WAL")
                conn.executescript(SCHEMA)
                conn.commit()
            self._schema_ready = True

    # -- 模块行 -------------------------------------------------------
    def _record_to_row(self, record: sqlite3.Row) -> dict[str, Any]:
        row = json.loads(record["payload"] or "{}")
        row["id"] = int(record["id"])
        row["status"] = record["status"]
        row["pending"] = bool(record["pending"])
        row["abnormal"] = bool(record["abnormal"])
        return row

    def list_rows(self, module: str) -> list[dict[str, Any]]:
        self.ensure_schema()
        with self.connect() as conn:
            records = conn.execute(
                "SELECT * FROM module_rows WHERE module = ? ORDER BY id", (module,)
            ).fetchall()
        return [self._record_to_row(record) for record in records]

    def find_row(self, module: str, entry_id: int) -> dict[str, Any] | None:
        self.ensure_schema()
        with self.connect() as conn:
            record = conn.execute(
                "SELECT * FROM module_rows WHERE module = ? AND id = ?", (module, entry_id)
            ).fetchone()
        return self._record_to_row(record) if record else None

    def find_row_by_key(self, module: str, key: str) -> dict[str, Any] | None:
        self.ensure_schema()
        with self.connect() as conn:
            record = conn.execute(
                "SELECT * FROM module_rows WHERE module = ? AND natural_key = ?",
                (module, key),
            ).fetchone()
        return self._record_to_row(record) if record else None

    def upsert_row(
        self,
        module: str,
        row: dict[str, Any],
        *,
        source: str = "memory",
        link_no: str | None = None,
        migrated_at: str | None = None,
        force: bool = False,
    ) -> tuple[dict[str, Any], bool]:
        """幂等写入一行；返回 (落库后的行, 是否新建)。

        force=False 时，已存在的自然键不覆盖（重复导入只记一次）；
        force=True 用于重放内存流水，把更新后的状态写到新库。
        """
        self.ensure_schema()
        key = natural_key(module, row)
        entry_id = int(row.get("id") or 0)
        payload = {k: v for k, v in row.items() if k not in ("id", "status", "pending", "abnormal")}
        now = migrated_at
        with self._write_lock, self.connect() as conn:
            existing = conn.execute(
                "SELECT * FROM module_rows WHERE module = ? AND natural_key = ?",
                (module, key),
            ).fetchone()
            if existing is None and entry_id:
                existing = conn.execute(
                    "SELECT * FROM module_rows WHERE module = ? AND id = ?",
                    (module, entry_id),
                ).fetchone()
            if existing is not None and not force:
                return self._record_to_row(existing), False
            if existing is not None:
                # force 重放：保持原 ID 不变，按自然键更新内容
                entry_id = int(existing["id"])
            if not entry_id:
                max_id = conn.execute(
                    "SELECT COALESCE(MAX(id), 0) FROM module_rows WHERE module = ?", (module,)
                ).fetchone()[0]
                entry_id = int(max_id) + 1
                row = dict(row)
                row["id"] = entry_id
            conn.execute(
                """
                INSERT INTO module_rows
                    (module, id, natural_key, status, pending, abnormal, payload,
                     source, migration_link, migrated_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(module, id) DO UPDATE SET
                    natural_key = excluded.natural_key,
                    status = excluded.status,
                    pending = excluded.pending,
                    abnormal = excluded.abnormal,
                    payload = excluded.payload,
                    source = excluded.source,
                    migration_link = COALESCE(module_rows.migration_link, excluded.migration_link),
                    migrated_at = COALESCE(module_rows.migrated_at, excluded.migrated_at),
                    updated_at = excluded.updated_at
                """,
                (
                    module,
                    entry_id,
                    key,
                    str(row.get("status") or ""),
                    1 if row.get("pending") else 0,
                    1 if row.get("abnormal") else 0,
                    json.dumps(payload, ensure_ascii=False, sort_keys=True),
                    source,
                    link_no,
                    now,
                    now,
                ),
            )
            conn.commit()
            saved = conn.execute(
                "SELECT * FROM module_rows WHERE module = ? AND id = ?", (module, entry_id)
            ).fetchone()
        return self._record_to_row(saved), existing is None

    # -- 巡护交接 -----------------------------------------------------
    def list_handovers(self, route_code: str | None = None) -> list[dict[str, Any]]:
        self.ensure_schema()
        query = "SELECT * FROM route_handover"
        params: tuple[Any, ...] = ()
        if route_code is not None:
            query += " WHERE route_code = ?"
            params = (route_code,)
        query += " ORDER BY receipt_no"
        with self.connect() as conn:
            records = conn.execute(query, params).fetchall()
        return [json.loads(record["payload"]) for record in records]

    def find_handover(self, receipt_no: str) -> dict[str, Any] | None:
        self.ensure_schema()
        with self.connect() as conn:
            record = conn.execute(
                "SELECT * FROM route_handover WHERE receipt_no = ?", (receipt_no,)
            ).fetchone()
        return json.loads(record["payload"]) if record else None

    def upsert_handover(
        self,
        row: dict[str, Any],
        *,
        source: str = "memory",
        link_no: str | None = None,
        migrated_at: str | None = None,
        force: bool = False,
    ) -> tuple[dict[str, Any], bool]:
        self.ensure_schema()
        receipt_no = str(row.get("receipt_no") or "")
        if not receipt_no:
            raise ValueError("巡护交接缺少回执号")
        with self._write_lock, self.connect() as conn:
            existing = conn.execute(
                "SELECT * FROM route_handover WHERE receipt_no = ?", (receipt_no,)
            ).fetchone()
            if existing is not None and not force:
                return json.loads(existing["payload"]), False
            if existing is not None:
                current = json.loads(existing["payload"])
                # 已接收的交接不得被后续重复导入降级或清空接收时间
                if existing["accepted"] and row.get("handover_state") != "已接收":
                    row = dict(row)
                    row["handover_state"] = current.get("handover_state")
                    row["received_at"] = current.get("received_at")
                elif existing["accepted"] and not row.get("received_at"):
                    row = dict(row)
                    row["received_at"] = current.get("received_at")
            state = str(row.get("handover_state") or "")
            accepted = 1 if (state == "已接收" or row.get("received_at")) else 0
            conn.execute(
                """
                INSERT INTO route_handover
                    (receipt_no, route_code, route_name, handover_state, accepted,
                     received_at, payload, source, migration_link, migrated_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(receipt_no) DO UPDATE SET
                    route_code = excluded.route_code,
                    route_name = excluded.route_name,
                    handover_state = excluded.handover_state,
                    accepted = excluded.accepted,
                    received_at = excluded.received_at,
                    payload = excluded.payload,
                    source = excluded.source,
                    migration_link = COALESCE(route_handover.migration_link, excluded.migration_link),
                    migrated_at = COALESCE(route_handover.migrated_at, excluded.migrated_at),
                    updated_at = excluded.updated_at
                """,
                (
                    receipt_no,
                    str(row.get("route_code") or ""),
                    row.get("route_name"),
                    state,
                    accepted,
                    row.get("received_at"),
                    json.dumps(row, ensure_ascii=False, sort_keys=True),
                    source,
                    link_no,
                    migrated_at,
                    migrated_at,
                ),
            )
            conn.commit()
            saved = conn.execute(
                "SELECT * FROM route_handover WHERE receipt_no = ?", (receipt_no,)
            ).fetchone()
        return json.loads(saved["payload"]), existing is None

    # -- 线索回执 -----------------------------------------------------
    def list_receipts(self, clue_code: str | None = None) -> list[dict[str, Any]]:
        self.ensure_schema()
        query = "SELECT * FROM clue_receipt"
        params: tuple[Any, ...] = ()
        if clue_code is not None:
            query += " WHERE clue_code = ?"
            params = (clue_code,)
        query += " ORDER BY receipt_no"
        with self.connect() as conn:
            records = conn.execute(query, params).fetchall()
        return [json.loads(record["payload"]) for record in records]

    def find_receipt(self, receipt_no: str) -> dict[str, Any] | None:
        self.ensure_schema()
        with self.connect() as conn:
            record = conn.execute(
                "SELECT * FROM clue_receipt WHERE receipt_no = ?", (receipt_no,)
            ).fetchone()
        return json.loads(record["payload"]) if record else None

    def upsert_receipt(
        self,
        row: dict[str, Any],
        *,
        source: str = "memory",
        link_no: str | None = None,
        migrated_at: str | None = None,
        force: bool = False,
    ) -> tuple[dict[str, Any], bool]:
        """幂等写入回执。

        已受理（accepted=1）的回执，后续重复导入不得清空/改写证据和受理时间；
        只有新的受理动作或流水重放才能更新非证据字段。
        """
        self.ensure_schema()
        receipt_no = str(row.get("receipt_no") or "")
        if not receipt_no:
            raise ValueError("线索回执缺少回执号")
        incoming = dict(row)
        with self._write_lock, self.connect() as conn:
            existing = conn.execute(
                "SELECT * FROM clue_receipt WHERE receipt_no = ?", (receipt_no,)
            ).fetchone()
            if existing is not None and not force:
                return json.loads(existing["payload"]), False
            if existing is not None:
                current = json.loads(existing["payload"])
                if existing["accepted"]:
                    # 已受理证据是审计留痕：不被重复导入或滞后流水覆盖
                    incoming["evidence"] = current.get("evidence")
                    incoming["accepted_at"] = current.get("accepted_at")
                    incoming["accepted"] = True
                    if current.get("evidence_state") == "已确认移交":
                        incoming["evidence_state"] = "已确认移交"
                    elif incoming.get("evidence_state") not in ("已受理", "已确认移交"):
                        incoming["evidence_state"] = current.get("evidence_state")
                if not incoming.get("handed_to"):
                    incoming["handed_to"] = current.get("handed_to")
            state = str(incoming.get("evidence_state") or "")
            accepted = 1 if (incoming.get("accepted") or state == "已确认移交") else 0
            accepted_at = incoming.get("accepted_at")
            if accepted and not accepted_at:
                accepted_at = migrated_at
                incoming["accepted_at"] = accepted_at
            conn.execute(
                """
                INSERT INTO clue_receipt
                    (receipt_no, clue_code, action, evidence_state, accepted, evidence,
                     accepted_at, handed_to, operator, payload, source, migration_link,
                     migrated_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(receipt_no) DO UPDATE SET
                    clue_code = excluded.clue_code,
                    action = excluded.action,
                    evidence_state = excluded.evidence_state,
                    accepted = excluded.accepted,
                    evidence = excluded.evidence,
                    accepted_at = COALESCE(excluded.accepted_at, clue_receipt.accepted_at),
                    handed_to = excluded.handed_to,
                    operator = excluded.operator,
                    payload = excluded.payload,
                    source = excluded.source,
                    migration_link = COALESCE(clue_receipt.migration_link, excluded.migration_link),
                    migrated_at = COALESCE(clue_receipt.migrated_at, excluded.migrated_at),
                    updated_at = excluded.updated_at
                """,
                (
                    receipt_no,
                    str(incoming.get("clue_code") or ""),
                    str(incoming.get("action") or ""),
                    state,
                    accepted,
                    incoming.get("evidence"),
                    accepted_at,
                    incoming.get("handed_to"),
                    incoming.get("operator"),
                    json.dumps(incoming, ensure_ascii=False, sort_keys=True),
                    source,
                    link_no,
                    migrated_at,
                    migrated_at,
                ),
            )
            conn.commit()
            saved = conn.execute(
                "SELECT * FROM clue_receipt WHERE receipt_no = ?", (receipt_no,)
            ).fetchone()
        return json.loads(saved["payload"]), existing is None

    # -- 迁移联与明细 -------------------------------------------------
    def get_link(self, link_no: str) -> dict[str, Any] | None:
        self.ensure_schema()
        with self.connect() as conn:
            record = conn.execute(
                "SELECT * FROM migration_link WHERE link_no = ?", (link_no,)
            ).fetchone()
        return self._link_to_dict(record) if record else None

    def list_links(self) -> list[dict[str, Any]]:
        self.ensure_schema()
        with self.connect() as conn:
            records = conn.execute(
                "SELECT * FROM migration_link ORDER BY link_no"
            ).fetchall()
        return [self._link_to_dict(record) for record in records]

    def _link_to_dict(self, record: sqlite3.Row) -> dict[str, Any]:
        item = dict(record)
        item["stats"] = json.loads(item.get("stats") or "{}")
        return item

    def save_link(self, link_no: str, **values: Any) -> dict[str, Any]:
        self.ensure_schema()
        created = {
            key: values[key]
            for key in ("kind", "route_code", "original_route_id", "status",
                        "snapshot_seq", "started_at", "note")
            if key in values
        }
        self.ensure_link(link_no, **created)
        with self._write_lock, self.connect() as conn:
            conn.execute(
                """
                UPDATE migration_link SET
                    status = COALESCE(?, status),
                    snapshot_seq = COALESCE(?, snapshot_seq),
                    committed_at = COALESCE(?, committed_at),
                    note = COALESCE(?, note),
                    stats = COALESCE(?, stats)
                WHERE link_no = ?
                """,
                (
                    values.get("status"),
                    values.get("snapshot_seq"),
                    values.get("committed_at"),
                    values.get("note"),
                    json.dumps(values["stats"], ensure_ascii=False)
                    if "stats" in values else None,
                    link_no,
                ),
            )
            conn.commit()
        link = self.get_link(link_no)
        assert link is not None
        return link

    def ensure_link(
        self,
        link_no: str,
        *,
        kind: str = "route",
        route_code: str | None = None,
        original_route_id: int | None = None,
        status: str = "migrating",
        snapshot_seq: int = 0,
        started_at: str | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        self.ensure_schema()
        with self._write_lock, self.connect() as conn:
            conn.execute(
                """
                INSERT INTO migration_link
                    (link_no, kind, route_code, original_route_id, status,
                     snapshot_seq, started_at, note)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(link_no) DO NOTHING
                """,
                (link_no, kind, route_code, original_route_id, status,
                 snapshot_seq, started_at, note),
            )
            conn.commit()
        link = self.get_link(link_no)
        assert link is not None
        return link

    def add_item(
        self,
        link_no: str,
        item_type: str,
        original_code: str,
        *,
        original_id: int | None,
        imported_id: int | None,
        state: str,
        detail: dict[str, Any] | None = None,
        updated_at: str | None = None,
    ) -> None:
        self.ensure_schema()
        with self._write_lock, self.connect() as conn:
            conn.execute(
                """
                INSERT INTO migration_item
                    (link_no, item_type, original_code, original_id, imported_id,
                     state, detail, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(link_no, item_type, original_code) DO UPDATE SET
                    original_id = COALESCE(migration_item.original_id, excluded.original_id),
                    imported_id = COALESCE(excluded.imported_id, migration_item.imported_id),
                    state = excluded.state,
                    detail = excluded.detail,
                    updated_at = excluded.updated_at
                """,
                (
                    link_no,
                    item_type,
                    original_code,
                    original_id,
                    imported_id,
                    state,
                    json.dumps(detail or {}, ensure_ascii=False, sort_keys=True),
                    updated_at,
                ),
            )
            conn.commit()

    def list_items(self, link_no: str) -> list[dict[str, Any]]:
        self.ensure_schema()
        with self.connect() as conn:
            records = conn.execute(
                "SELECT * FROM migration_item WHERE link_no = ? ORDER BY item_type, original_code",
                (link_no,),
            ).fetchall()
        items: list[dict[str, Any]] = []
        for record in records:
            item = dict(record)
            item["detail"] = json.loads(item.get("detail") or "{}")
            items.append(item)
        return items

    def counts(self) -> dict[str, int]:
        self.ensure_schema()
        with self.connect() as conn:
            result = {}
            for table in ("patrol_route", "illegal_clue"):
                result[table] = conn.execute(
                    "SELECT COUNT(*) FROM module_rows WHERE module = ?", (table,)
                ).fetchone()[0]
            result["route_handover"] = conn.execute(
                "SELECT COUNT(*) FROM route_handover"
            ).fetchone()[0]
            result["clue_receipt"] = conn.execute(
                "SELECT COUNT(*) FROM clue_receipt"
            ).fetchone()[0]
        return result
