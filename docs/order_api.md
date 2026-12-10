# Order API and operations dashboard (Phase 5)

Phase 5 has two readers. The distributor's order system (OMS) picks up confirmed orders and
confirms it has them. The operations team watches calls and handles what needs a person. Both
read the outcome store the agent writes to (`agent/outcomes.py`), so nothing is copied.

## Running it

| Command | What you get |
|---|---|
| `.venv/bin/python -m agent.voice.server` | Call page at http://localhost:7860, dashboard at `/dashboard`. Calls write to a store that lasts as long as the server, so they appear on the dashboard and are dropped when it stops. |
| `.venv/bin/python -m agent.voice.server --save` | The same, writing to the real store (`data/marico.db`, `data/outputs/`). |
| `.venv/bin/python -m agent.voice.server --demo-data` | Starts with a sample day of calls on the dashboard, then adds your calls to it. |
| `.venv/bin/python -m api.server` | Dashboard and API only, on the real store, at http://localhost:8000. No voice packages needed (`pip install -e '.[api]'`). |
| `.venv/bin/python -m api.server --demo` | The same with the sample day. |
| `.venv/bin/python -m api.demo_data --out data/demo` | Writes the sample day to a folder. |

The dashboard header always says which store it shows: real, this session, or sample.
Interactive API documentation is at `/docs`.

**The sample day** (`api/demo_data.py`) runs 18 calls through the real tools, with no model, so
it costs nothing. The calls go to the top of yesterday's call list and give 10 orders (3 with the
extra product accepted), 2 callbacks for today, a complaint, a discount escalation, a competitor
insight, a language correction, a wrong number and a do-not-call request. Their call IDs start
with `DEMO-`.

## For the order system

| Endpoint | What it does |
|---|---|
| `GET /api/orders?acked=false` | Confirmed orders not yet picked up, newest first. You can also filter by `distributor_id` and `retailer_id`. |
| `GET /api/orders/{order_id}` | The full order record (below) and the latest acknowledgement. |
| `POST /api/orders/{order_id}/ack` | `{"status": "received" \| "rejected", "oms_reference": "...", "note": "..."}`. Records that the OMS has the order, or why it refused it. Returns 404 for an unknown order and 400 for an unknown status. |

The OMS polls for new orders and acknowledges each one, so nothing is lost if it is down for a
while. Each order is also written to `data/outputs/orders/<order_id>.json` for a file-based pickup.

**The order record.** This is the agent's output, built by `Order.to_oms_record`:

```json
{
  "order_id": "ORD-20261120-R003-5AAE73", "retailer_id": "R003", "retailer_name": "Friends Provisions",
  "distributor_id": "D001", "channel": "ai_telecall", "call_id": "...", "language": "Hindi",
  "currency": "INR", "price_basis": "Distributor_Billing_Price_INR",
  "lines": [{"sku_id": "P001", "product": "Parachute Coconut Oil", "pack_size": "500 ml",
             "selling_unit": "Piece", "qty_units": 10, "unit_price_inr": 176.0,
             "line_value_inr": 1760.0, "source": "requested"}],
  "order_value_inr": 1760.0, "confirmation_status": "CONFIRMED",
  "confirmed_at": "2026-11-20T15:30:00", "stock_snapshot_date": "2026-11-20",
  "change_log": [{"version": 1, "action": "add", "...": "..."}],
  "retailer_confirmation": "हाँ, confirm कर दो"
}
```

`source` says where each line came from:
- `requested`: the retailer asked for it;
- `recommended`: a due item the agent suggested;
- `cross_sell`: the one extra product;
- `trade_up` or `alternative`.

## For operations

| Endpoint | What it does |
|---|---|
| `GET /api/kpis` | Calls, how many reached the right person, outcomes, orders, order value, average order, conversion, value from the agent's suggestions, extra product accepted/offered, average call length, open follow-ups, orders not yet picked up. |
| `GET /api/calls` | One row per finished call: outcome, language, value and length. |
| `GET /api/events?status=open` | Follow-ups (callbacks, complaints, escalations) and information (market insights, do-not-call requests, language corrections, wrong numbers). Each has a status: `open`, `resolved`, `done` or `info`. A callback is `done` once the shop has been called again. |
| `POST /api/events/{id}/resolve` | `{"resolved_by": "...", "note": "..."}`. A person marks a follow-up as handled. |
| `GET /api/queue?at=...` | Who to call next: the scheduler's ranked list, with calls already made taken into account (below). |
| `GET /api/live` | Calls in progress on the voice server: shop, language, last reply, order so far. |

**What the call list now takes from calls already made** (`agent/scheduler.py`). Before Phase 5
it only knew the workbook, so a shop that ordered yesterday was first in line again today. A
promised callback overrides all of the following.

| Reason | When | Assumption |
|---|---|---|
| `ordered_recently` | An order was confirmed within 80% of the shop's usual reorder cycle. | The same due threshold as recommendations |
| `called_recently` | We spoke to the shop in the last 2 days, whatever the outcome. Wrong numbers and unreached calls may be retried. | [ASSUMPTION] 2 days |
| `with_a_person` | A complaint or escalation is still open. | A person is handling the shop |
| (callback first) | A callback that is due goes ahead of everyone else. Before, it only got +0.25 to its score and could be outranked. | A promise made on a call |

## Not built (production, deliverable E)

- **Authentication:** an API key per distributor, so each OMS sees only its own orders, and
  staff logins for the dashboard. The prototype has none and runs on localhost.
- **Push delivery:** a webhook to the OMS with retries, instead of polling.
- **Follow-up handling:** assigning follow-ups to named sales representatives, with due times and
  reminders.
- **Live stock:** live stock from the distributor's system, instead of the workbook snapshot.
