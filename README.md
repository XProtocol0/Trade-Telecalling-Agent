# Trade-Telecalling-Agent

Prototype of an AI telecalling agent for General Trade retailers, built for the Marico
candidate challenge. The full plan, decisions and open questions are in [PLAN.md](PLAN.md).
Every rule the agent follows is listed in [docs/rules_and_guardrails.md](docs/rules_and_guardrails.md).

**Status:** Phases 0–2 are done: setup, the data and deterministic core, and the check of
Sarvam, the chosen vendor ([docs/model_comparison.md](docs/model_comparison.md)). Phase 3, the
text-mode agent with whole-call tests, is done ([docs/call_tests.md](docs/call_tests.md)). Phase 4,
voice, is done ([docs/voice.md](docs/voice.md)). Phase 5, the order API and operations
dashboard, is done ([docs/order_api.md](docs/order_api.md)). The written deliverables B–E and the
demo script are in [docs/deliverables/](docs/deliverables/README.md).

## Quick start

You need Python 3.11 or newer, a Sarvam API key (https://dashboard.sarvam.ai), Chrome, and a
headset. Docker is not used. A voice call costs about ₹3 in Sarvam credit.

1. **Install** (from the repo root):
   ```bash
   python3 -m venv .venv
   .venv/bin/pip install -e '.[dev,llm,voice,api]'
   ```
2. **Add the data.** Put `Marico_Synthetic_Data.xlsx` in the repo root (it is git-ignored), or
   set `MARICO_WORKBOOK` to its path. The database `data/marico.db` is built from it on first use.
3. **Add your key.** `cp .env.example .env`, then set `SARVAM_API_KEY=` in `.env`. The other
   keys are optional.
4. **Check it works offline** (no key or credit needed):
   ```bash
   .venv/bin/python -m pytest -q                       # about 500 tests, ~10 s
   .venv/bin/python -m evals.run_call_eval --oracle     # the 25 call scenarios, scripted
   ```
5. **Start the voice agent:**
   ```bash
   .venv/bin/python -m agent.voice.server              # add --demo-data for a sample day on the dashboard
   ```
6. **Make a call.** Open http://localhost:7860 in Chrome and put the headset on. Pick a shop
   (R003 Friends Provisions, Hindi, is the demo shop), press Call, allow the microphone, and
   answer as the shopkeeper: "हाँ जी, हैलो?". The page shows the conversation, the order as it
   changes, the agent's actions (tool calls) and response times. Press Hang up to end.
7. **See the result.** Open http://localhost:7860/dashboard: the call, the order and any
   follow-ups. Calls are kept until the server stops; add `--save` in step 5 to keep them in
   `data/outputs/`.

No microphone, or want to see the logic step by step? Talk to the same agent in the terminal:
`.venv/bin/python -m agent.chat R003 --tools`. The live demo plan, with the six surprise
scenarios, is in [docs/deliverables/demo_script.md](docs/deliverables/demo_script.md).

## Commands

| Command | What it does |
|---|---|
| `.venv/bin/python -m agent.data_loader --report docs/data_quality_report.md` | Loads the workbook into `data/marico.db` and writes the data-quality report |
| `.venv/bin/python -m agent.context R003` | Prints the call brief the agent would use for a retailer (`--json` for everything) |
| `.venv/bin/python -m agent.voice.server` | Voice call in the browser at http://localhost:7860, operations dashboard at `/dashboard` (needs `pip install -e '.[voice]'`; `--save` keeps outcomes, `--demo-data` starts with a sample day) |
| `.venv/bin/python -m api.server --demo` | Order API and operations dashboard on their own at http://localhost:8000 (without `--demo`: the real outcome store) |
| `.venv/bin/python -m evals.voice_smoke --scenario CS04` | Automated voice call: the simulated retailer speaks real audio; scored like Phase 3 |
| `.venv/bin/python -m agent.chat R003` | Talk to the agent in the terminal: you play the retailer (`--tools` shows tool calls; nothing is saved unless `--save`; `--language unknown` calls as if we didn't know the shop's language) |
| `.venv/bin/python -m evals.run_call_eval` | Whole calls against a simulated retailer: CS01–CS19 and the 6 surprise scenarios (`--oracle` runs offline; `--langs` for other languages); `--scenarios L1,L2,L3,L4` for unknown or wrong languages) |
| `.venv/bin/python -m evals.run_llm_eval` | Checks the Sarvam chat models on 139 cases in 9 languages (needs `SARVAM_API_KEY`; `--oracle` runs offline) |
| `.venv/bin/python -m evals.run_stt_eval` | Compares speech-to-text on the same sentences (needs `SARVAM_API_KEY`) |
| `.venv/bin/python -m evals.run_language_id_eval --mismatch 2` | Can Saaras tell which language is spoken, with no hint or a wrong one? (about ₹4) |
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
| `conversation.py` | The tool loop between the language model and the tools, one call at a time |
| `chat.py` | Terminal chat with the agent |
| `quantity_native.py` | Quantity words in the nine languages' own scripts |
| `llm/` | Model adapters (Claude; Sarvam, Gemini and OpenAI) and the model registry with prices |
| `prompts/` | The agent's instructions |
| `outcomes.py` | Orders, callbacks, complaints, escalations, do-not-call requests and insights, saved to SQLite and `data/outputs/` |

Confirmed orders are written as JSON files to `data/outputs/orders/`. Other outcomes are
appended to `data/outputs/<kind>.jsonl`.

`api/` holds the order API and the data behind the operations dashboard (`routes.py`), the
stand-alone server (`server.py`) and the sample day of calls (`demo_data.py`). The pages are
`web/call.html` and `web/dashboard.html`.
