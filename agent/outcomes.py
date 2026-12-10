"""Where call outcomes go: confirmed orders (OMS-ready JSON), callbacks, complaints,
escalations, do-not-call requests, market insights and call summaries.

Each outcome is written twice: a row in SQLite (for the API and dashboard) and a file in
the output folder (orders/<order_id>.json, <kind>.jsonl) that an OMS or a person can pick up.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from agent import config

EVENT_KINDS = {"callback", "complaint", "escalation", "do_not_call", "market_insight",
               "call_summary", "wrong_person", "unclear_speech", "language_update"}

OUTCOME_SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY, retailer_id TEXT, distributor_id TEXT, call_id TEXT,
    order_value_inr REAL, confirmation_status TEXT, confirmed_at TEXT, record_json TEXT);
CREATE TABLE IF NOT EXISTS call_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, call_id TEXT, retailer_id TEXT,
    created_at TEXT, payload_json TEXT);
-- The distributor's order system confirming it has picked an order up (Phase 5, Order API).
CREATE TABLE IF NOT EXISTS order_acks (
    id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT, status TEXT, oms_reference TEXT,
    note TEXT, at TEXT);
-- A person marking a follow-up (callback, complaint, escalation...) as handled.
CREATE TABLE IF NOT EXISTS event_resolutions (
    event_id INTEGER PRIMARY KEY, resolved_by TEXT, note TEXT, at TEXT);

-- One row per retailer: the workbook's Do_Not_Call flag combined with requests made on
-- calls. `do_not_call` is 'Yes' if either source says so. A view (not a column update)
-- so the answer survives the master tables being rebuilt from the workbook.
CREATE VIEW IF NOT EXISTS retailer_do_not_call AS
SELECT p.retailer_id,
       CASE WHEN p.do_not_call = 1 OR r.retailer_id IS NOT NULL THEN 'Yes' ELSE 'No' END
           AS do_not_call,
       CASE WHEN p.do_not_call = 1 THEN 'Yes' ELSE 'No' END AS flag_in_workbook,
       CASE WHEN r.retailer_id IS NOT NULL THEN 'Yes' ELSE 'No' END AS requested_on_call,
       r.first_requested_at, r.call_id
FROM preferences p
LEFT JOIN (SELECT retailer_id, MIN(created_at) AS first_requested_at, MIN(call_id) AS call_id
           FROM call_events WHERE kind = 'do_not_call' GROUP BY retailer_id) r
       ON r.retailer_id = p.retailer_id;
"""


class OutcomeStore:
    def __init__(self, db_path: Path | str | None = None, output_dir: Path | str | None = None):
        self.db_path = Path(db_path or config.DB_PATH)
        self.output_dir = Path(output_dir or config.OUTPUT_DIR)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._con() as con:
            con.executescript(OUTCOME_SCHEMA)

    def _con(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path)

    # ------------------------------------------------------------------ writes
    def save_order(self, record: dict) -> Path:
        with self._con() as con:
            con.execute("INSERT OR REPLACE INTO orders VALUES (?,?,?,?,?,?,?,?)", (
                record["order_id"], record["retailer_id"], record["distributor_id"],
                record["call_id"], record["order_value_inr"], record["confirmation_status"],
                record["confirmed_at"], json.dumps(record, ensure_ascii=False)))
        path = self.output_dir / "orders" / f"{record['order_id']}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, indent=2, ensure_ascii=False))
        return path

    def record_event(self, kind: str, call_id: str, retailer_id: str, payload: dict,
                     at: datetime | None = None) -> dict:
        if kind not in EVENT_KINDS:
            raise ValueError(f"Unknown outcome kind {kind!r}")
        created = (at or datetime.now()).isoformat(timespec="seconds")
        with self._con() as con:
            cur = con.execute(
                "INSERT INTO call_events (kind, call_id, retailer_id, created_at, payload_json) "
                "VALUES (?,?,?,?,?)",
                (kind, call_id, retailer_id, created, json.dumps(payload, ensure_ascii=False)))
            event_id = cur.lastrowid
        row = {"id": event_id, "kind": kind, "call_id": call_id, "retailer_id": retailer_id,
               "created_at": created, **payload}
        self.output_dir.mkdir(parents=True, exist_ok=True)
        with open(self.output_dir / f"{kind}.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        return row

    ACK_STATUSES = ("received", "rejected")

    def ack_order(self, order_id: str, status: str = "received", oms_reference: str = "",
                  note: str = "", at: datetime | None = None) -> dict:
        """The order system has picked the order up (or rejected it, with a note)."""
        if status not in self.ACK_STATUSES:
            raise ValueError(f"status must be one of {self.ACK_STATUSES}")
        if self.order(order_id) is None:
            raise KeyError(order_id)
        row = {"order_id": order_id, "status": status, "oms_reference": oms_reference, "note": note,
               "at": (at or datetime.now()).isoformat(timespec="seconds")}
        with self._con() as con:
            con.execute("INSERT INTO order_acks (order_id, status, oms_reference, note, at) VALUES (?,?,?,?,?)",
                        tuple(row.values()))
        return row

    def order_acks(self) -> dict[str, dict]:
        """Latest acknowledgement per order."""
        with self._con() as con:
            con.row_factory = sqlite3.Row
            rows = con.execute("SELECT * FROM order_acks ORDER BY id").fetchall()
        return {r["order_id"]: {k: r[k] for k in r.keys() if k != "id"} for r in rows}

    def resolve_event(self, event_id: int, resolved_by: str = "", note: str = "",
                      at: datetime | None = None) -> dict:
        if self.event(event_id) is None:
            raise KeyError(event_id)
        row = {"event_id": event_id, "resolved_by": resolved_by, "note": note,
               "at": (at or datetime.now()).isoformat(timespec="seconds")}
        with self._con() as con:
            con.execute("INSERT OR REPLACE INTO event_resolutions VALUES (?,?,?,?)", tuple(row.values()))
        return row

    def resolutions(self) -> dict[int, dict]:
        with self._con() as con:
            con.row_factory = sqlite3.Row
            return {r["event_id"]: dict(r) for r in con.execute("SELECT * FROM event_resolutions")}

    # ------------------------------------------------------------------ reads
    def event(self, event_id: int) -> dict | None:
        with self._con() as con:
            con.row_factory = sqlite3.Row
            r = con.execute("SELECT * FROM call_events WHERE id = ?", (event_id,)).fetchone()
        return None if r is None else {**{k: r[k] for k in r.keys() if k != "payload_json"},
                                       **json.loads(r["payload_json"])}

    def order(self, order_id: str) -> dict | None:
        with self._con() as con:
            r = con.execute("SELECT record_json FROM orders WHERE order_id = ?", (order_id,)).fetchone()
        return json.loads(r[0]) if r else None

    def events(self, kind: str | None = None, retailer_id: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM call_events WHERE 1=1", []
        if kind:
            sql, args = sql + " AND kind = ?", args + [kind]
        if retailer_id:
            sql, args = sql + " AND retailer_id = ?", args + [retailer_id]
        with self._con() as con:
            con.row_factory = sqlite3.Row
            rows = con.execute(sql + " ORDER BY id", args).fetchall()
        return [{**{k: r[k] for k in r.keys() if k != "payload_json"}, **json.loads(r["payload_json"])}
                for r in rows]

    def orders(self, retailer_id: str | None = None) -> list[dict]:
        sql, args = "SELECT record_json FROM orders", []
        if retailer_id:
            sql, args = sql + " WHERE retailer_id = ?", [retailer_id]
        with self._con() as con:
            return [json.loads(r[0]) for r in con.execute(sql + " ORDER BY confirmed_at", args)]

    def dnc_retailers(self) -> set[str]:
        return {e["retailer_id"] for e in self.events("do_not_call")}

    def learned_language(self, retailer_id: str) -> str | None:
        """The language the retailer actually spoke on their latest call, when it differed from
        the workbook (see CallSession.switch_language)."""
        events = self.events("language_update", retailer_id)
        return events[-1]["language"] if events else None

    def pending_callbacks(self) -> dict[str, datetime]:
        """Latest requested callback time per retailer, leaving out callbacks a person marked as
        handled and those followed by a later call to the shop (the callback call itself)."""
        resolved = self.resolutions()
        later_calls: dict[str, list[tuple[str, str]]] = {}
        for c in self.events("call_summary"):
            later_calls.setdefault(c["retailer_id"], []).append((c["created_at"], c["call_id"]))
        out: dict[str, datetime] = {}
        for e in self.events("callback"):
            if not e.get("callback_at") or e["id"] in resolved:
                continue
            if any(at >= e["created_at"] and cid != e["call_id"] for at, cid in later_calls.get(e["retailer_id"], [])):
                out.pop(e["retailer_id"], None)
                continue
            out[e["retailer_id"]] = datetime.fromisoformat(e["callback_at"])
        return out
