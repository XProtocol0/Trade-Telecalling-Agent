"""The order API and the data behind the operations dashboard.

Two kinds of reader:
- The distributor's order system (OMS) picks confirmed orders up and says it has them:
  GET /api/orders?acked=false, GET /api/orders/{id}, POST /api/orders/{id}/ack.
- The operations team watches calls and handles what needs a person (callbacks, complaints,
  escalations): GET /api/kpis, /api/calls, /api/events, /api/queue, /api/live,
  POST /api/events/{id}/resolve.

Everything reads the same outcome store the agent writes to (agent.outcomes), so nothing is
copied. Orders are also written as JSON files (data/outputs/orders/) for a file-based pickup.

[ASSUMPTION] No authentication: a local prototype. Production needs per-distributor API keys
(an OMS may only see its own distributor's orders) and staff logins for the dashboard.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Callable

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from agent.data_loader import DataStore
from agent.outcomes import OutcomeStore
from agent.scheduler import Scheduler

# Outcomes a person has to act on, and those that are only for information.
ACTION_KINDS = ("callback", "complaint", "escalation")
INFO_KINDS = ("market_insight", "do_not_call", "language_update", "wrong_person", "unclear_speech")
SUGGESTED_SOURCES = ("recommended", "cross_sell", "trade_up", "alternative")


class Ack(BaseModel):
    status: str = "received"          # received | rejected
    oms_reference: str = ""           # the order number in the distributor's system
    note: str = ""


class Resolution(BaseModel):
    resolved_by: str = ""
    note: str = ""


def _seconds(a: str | None, b: str | None) -> float | None:
    try:
        return (datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds()
    except (TypeError, ValueError):
        return None


SOURCE_LABELS = {"real": "Real outcome store",
                 "session": "This server session only (start the voice server with --save to keep calls)",
                 "demo": "Sample day of calls (api.demo_data), not real calls"}


def build_router(outcomes: Callable[[], OutcomeStore], store: Callable[[], DataStore],
                 live: dict | None = None, source: str = "real", voice: bool = False) -> APIRouter:
    """outcomes/store: functions returning the stores to read (so a server can switch stores).
    live: optional {call key: state} kept up to date by the voice server.
    source: which store this is (real | session | demo), shown on the dashboard."""
    r = APIRouter(prefix="/api")

    @r.get("/info")
    def server_info() -> dict:
        return {"source": source, "source_label": SOURCE_LABELS.get(source, source), "voice": voice}

    def name(rid: str) -> str:
        s = store()
        return s.retailer(rid).name if rid in s.retailers else rid

    # ------------------------------------------------------------------ orders (for the OMS)
    def order_row(o: dict, acks: dict) -> dict:
        return {"order_id": o["order_id"], "retailer_id": o["retailer_id"],
                "retailer_name": o.get("retailer_name") or name(o["retailer_id"]),
                "distributor_id": o["distributor_id"], "call_id": o["call_id"], "language": o.get("language"),
                "lines": len(o["lines"]), "order_value_inr": o["order_value_inr"],
                "confirmed_at": o["confirmed_at"], "ack": acks.get(o["order_id"])}

    @r.get("/orders")
    def list_orders(retailer_id: str | None = None, distributor_id: str | None = None,
                    acked: bool | None = None) -> list[dict]:
        """Confirmed orders, newest first. acked=false: those the OMS has not picked up yet."""
        out, acks = outcomes(), outcomes().order_acks()
        rows = [order_row(o, acks) for o in out.orders(retailer_id)
                if distributor_id in (None, o["distributor_id"])]
        if acked is not None:
            rows = [x for x in rows if (x["ack"] is not None) == acked]
        return sorted(rows, key=lambda x: x["confirmed_at"] or "", reverse=True)

    @r.get("/orders/{order_id}")
    def get_order(order_id: str) -> dict:
        """The full OMS record (lines, prices, change log), plus the latest acknowledgement."""
        o = outcomes().order(order_id)
        if o is None:
            raise HTTPException(404, f"No order {order_id}")
        return {**o, "ack": outcomes().order_acks().get(order_id)}

    @r.post("/orders/{order_id}/ack")
    def ack_order(order_id: str, body: Ack) -> dict:
        try:
            return outcomes().ack_order(order_id, body.status, body.oms_reference, body.note)
        except KeyError:
            raise HTTPException(404, f"No order {order_id}")
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    # ------------------------------------------------------------------ outcomes (for operations)
    def event_rows(kind: str | None = None, retailer_id: str | None = None) -> list[dict]:
        out = outcomes()
        resolved = out.resolutions()
        pending = out.pending_callbacks()
        rows = []
        for e in out.events(kind, retailer_id):
            if e["kind"] == "call_summary":
                continue
            status = "info" if e["kind"] in INFO_KINDS else "open"
            if e["id"] in resolved:
                status = "resolved"
            elif e["kind"] == "callback" and pending.get(e["retailer_id"]) != datetime.fromisoformat(e["callback_at"]):
                status = "done"          # called back since (or superseded by a newer callback)
            rows.append({**e, "retailer_name": name(e["retailer_id"]), "status": status,
                         "resolution": resolved.get(e["id"])})
        return rows

    @r.get("/events")
    def list_events(kind: str | None = None, retailer_id: str | None = None,
                    status: str | None = None) -> list[dict]:
        """Callbacks, complaints, escalations, market insights, do-not-call requests, language
        corrections... newest first. status: open | resolved | done | info."""
        rows = event_rows(kind, retailer_id)
        if status:
            rows = [x for x in rows if x["status"] == status]
        return list(reversed(rows))

    @r.post("/events/{event_id}/resolve")
    def resolve_event(event_id: int, body: Resolution) -> dict:
        try:
            return outcomes().resolve_event(event_id, body.resolved_by, body.note)
        except KeyError:
            raise HTTPException(404, f"No event {event_id}")

    @r.get("/calls")
    def list_calls(limit: int = 100) -> list[dict]:
        """One row per finished call, newest first."""
        rows = [{**c, "retailer_name": name(c["retailer_id"]),
                 "duration_s": _seconds(c.get("started_at"), c.get("ended_at"))}
                for c in outcomes().events("call_summary")]
        return list(reversed(rows))[:limit]

    @r.get("/queue")
    def queue(at: str | None = None, limit: int = 100) -> dict:
        """Who to call next: the scheduler's ranked list (agent.scheduler), with do-not-call
        requests and promised callbacks from the outcome store applied."""
        out = outcomes()
        when = datetime.fromisoformat(at) if at else datetime.now()
        plans = Scheduler(store(), outcomes=out).plan(when, callbacks=out.pending_callbacks())
        rows = [{"rank": i + 1, **p.to_dict()} for i, p in enumerate(plans)]
        return {"at": when.isoformat(timespec="minutes"),
                "callable_now": sum(1 for p in plans if p.eligible_now and not p.skip_reason),
                "skipped": dict(Counter(p.skip_reason for p in plans if p.skip_reason)),
                "plans": rows[:limit]}

    @r.get("/kpis")
    def kpis() -> dict:
        out = outcomes()
        calls = out.events("call_summary")
        orders = out.orders()
        reached = [c for c in calls if c.get("identity_verified")]
        placed = [c for c in calls if c.get("outcome") == "order_placed"]
        value = sum(o["order_value_inr"] for o in orders)
        lines = [line for o in orders for line in o["lines"]]
        suggested = [line for line in lines if line.get("source") in SUGGESTED_SOURCES]
        skus_ordered = {(o["call_id"], line["sku_id"]) for o in orders for line in o["lines"]}
        offered = [c for c in calls if c.get("cross_sell_offered")]
        accepted = [c for c in offered if (c["call_id"], c["cross_sell_offered"]) in skus_ordered]
        durations = [d for c in calls if (d := _seconds(c.get("started_at"), c.get("ended_at"))) is not None]
        events = event_rows()
        acks = out.order_acks()
        return {
            "calls": len(calls),
            "reached_right_person": len(reached),
            "outcomes": dict(Counter(c.get("outcome") for c in calls)),
            "orders": len(orders),
            "order_value_inr": round(value, 2),
            "average_order_value_inr": round(value / len(orders), 2) if orders else 0,
            "conversion": round(len(placed) / len(reached), 3) if reached else None,
            "lines": len(lines),
            "suggested_lines": len(suggested),
            "suggested_value_inr": round(sum(line["line_value_inr"] for line in suggested), 2),
            "cross_sell": {"offered": len(offered), "accepted": len(accepted)},
            "average_call_s": round(sum(durations) / len(durations), 1) if durations else None,
            "open": dict(Counter(e["kind"] for e in events if e["status"] == "open")),
            "orders_awaiting_pickup": sum(1 for o in orders if o["order_id"] not in acks),
            "do_not_call_requests": sum(1 for e in events if e["kind"] == "do_not_call"),
            "language_corrections": sum(1 for e in events if e["kind"] == "language_update"),
        }

    @r.get("/live")
    def live_calls() -> list[dict]:
        """Calls in progress on this server (voice server only; empty otherwise)."""
        return list((live or {}).values())

    return r
