# Trade-Telecalling-Agent

Prototype of an AI telecalling agent for General Trade retailers, built for the Marico
candidate challenge. The full plan, decisions and open questions are in [PLAN.md](PLAN.md).
Every rule the agent follows is listed in [docs/rules_and_guardrails.md](docs/rules_and_guardrails.md).

**Status:** Phase 0 (setup) and Phase 1 (data plus deterministic core) are done. The
language model and voice layers (Phases 2–5) are next.

## Setup

Requires Python 3.11 or newer. Docker is not used.

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
cp .env.example .env      # API keys are only needed from Phase 2 onwards
```

The synthetic workbook `Marico_Synthetic_Data.xlsx` must be in the repo root, or you can
point `MARICO_WORKBOOK` at it. It is git-ignored.

## Commands

| Command | What it does |
|---|---|
| `.venv/bin/python -m agent.data_loader --report docs/data_quality_report.md` | Loads the workbook into `data/marico.db` and writes the data-quality report |
| `.venv/bin/python -m agent.context R003` | Prints the call brief the agent would use for a retailer (`--json` for everything) |
| `.venv/bin/python -m pytest -q` | Runs the tests, including CS01–CS19 and the PDF's surprise scenarios at tool level |

## What is in `agent/`

| Module | Role |
|---|---|
| `config.py` | Paths and environment overrides |
| `data_loader.py` | Excel → typed records → SQLite, plus the data-quality report |
| `quantity.py` | Colloquial and multilingual quantities ("dhai darjan", "10 boxes", "pichhli baar jitna") → selling units, or a clarifying question |
| `sku_resolver.py` | Spoken product names ("Parachute chhota", "safola gold") → SKU, or what to ask |
| `order_state.py` | Order state machine: stock limits, read-back, explicit confirmation, OMS record |
| `recommender.py` | What to recommend, how much, one cross-sell, in-stock alternatives |
| `scheduler.py` | Who to call and when: do-not-call filter, calling windows, priority score |
| `context.py` | The call brief, with purchase details hidden until identity is confirmed |
| `tools.py` | The tools the language model calls during a call, and the call session that enforces the rules |
| `outcomes.py` | Orders, callbacks, complaints, escalations, do-not-call requests and insights, saved to SQLite and `data/outputs/` |

Confirmed orders are written as JSON files to `data/outputs/orders/`. Other outcomes are
appended to `data/outputs/<kind>.jsonl`.
