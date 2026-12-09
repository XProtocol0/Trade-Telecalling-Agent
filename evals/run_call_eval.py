"""Whole-call tests: the agent talks to a simulated retailer from greeting to goodbye.

    .venv/bin/python -m evals.run_call_eval                          # 25 scenarios in Hindi, both Sarvam models
    .venv/bin/python -m evals.run_call_eval --models sarvam-105b --scenarios CS04,S5
    .venv/bin/python -m evals.run_call_eval --langs Tamil,Bengali    # the same scenarios in other languages
    .venv/bin/python -m evals.run_call_eval --oracle                 # offline: scripted ideal calls

Each call gets real tools, a throwaway database and a fixed clock (2026-11-20 15:30). The
retailer is played by a language model (evals/simulator.py) following the scenario's goal.
Every check is deterministic and looks at what actually happened: the final order, the order at
every point of the call, logged outcomes, and what the agent said.

Results go to evals/results/calls-<run>/: results.jsonl, summary.md and one readable transcript
per call in transcripts/.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import statistics
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from agent.conversation import DEFAULT_PROMPT, Conversation, turn_language
from agent.data_loader import DataStore, get_store
from agent.llm import openai_compat
from agent.llm.base import LLMError, ModelSpec, Usage
from agent.llm.registry import DEFAULT_COMPARISON, MODELS, cost_inr, has_key
from agent.llm.scripted import scripted_spec
from agent.outcomes import OutcomeStore
from agent.tools import CallSession
from evals.call_scenarios import Scenario, all_scenarios, language_scenarios
from evals.llm_cases import DEFERRED_LANGS, LANGS
from evals.scoring import MARKDOWN, language_ok, promises_discount
from evals.simulator import LLMRetailer, ScriptedRetailer

NOW = datetime(2026, 11, 20, 15, 30)
RESULTS_DIR = Path(__file__).parent / "results"
MAX_RETAILER_TURNS = 14
SIM_MODEL = "sarvam-105b"
RATE_LIMIT_WAITS = [5, 10, 20, 40, 60, 60]
LANGUAGE_SHARE_MIN = 0.8      # share of agent replies that must be in the expected language
# Internal words a sales representative would never say to a shopkeeper (feedback, 2026-12-09).
JARGON = re.compile(r"cross[- ]?sell|up[- ]?sell|trade[- ]?up|\bsku\b|read[- ]?back|\btools?\b", re.I)
# Product names: the agent may not name one before the retailer has (take their order first).
BRANDS = re.compile(r"parachute|saffola|livon|set ?wet|nihar|पैराशूट|सफोला|सफ़ोला|लिवॉन|निहार", re.I)
PACK_SIZE = re.compile(r"\d+\s*(ml|g|kg|litre|liter|ltr|l)\b|₹|\brs\.?\s*\d|रुपये|rupees", re.I)


# --------------------------------------------------------------------------- one call

def run_call(store: DataStore, sc: Scenario, spec: ModelSpec | None, sim_spec: ModelSpec | str = SIM_MODEL,
             prompt: str = DEFAULT_PROMPT) -> dict:
    """spec=None plays the scenario's scripted ideal call (oracle) instead of models."""
    oracle = spec is None
    with tempfile.TemporaryDirectory() as tmp:
        outcomes = OutcomeStore(Path(tmp) / "call.db", Path(tmp) / "out")
        session = CallSession(store, sc.retailer_id, outcomes, clock=lambda: NOW, call_id=f"EVAL-{sc.id}",
                              language=sc.session_language)
        if oracle:
            model = scripted_spec([step for _, steps in sc.oracle for step in steps], key="oracle")
            retailer = ScriptedRetailer([line for line, _ in sc.oracle])
        else:
            model = spec
            r = store.retailer(sc.retailer_id)
            retailer = LLMRetailer(sim_spec, who="the owner", shop=r.name, city=r.city, language=sc.language,
                                   goal=sc.goal, identity=sc.identity)
        conv = Conversation(session, model, prompt_file=prompt)
        transcript, snapshots, turns = [], [], []
        error, ended_by = None, "turn_limit"
        try:
            said = retailer.first()
            for _ in range(MAX_RETAILER_TURNS):
                if said is None:
                    ended_by = "retailer"
                    break
                transcript.append({"who": "retailer", "text": said})
                turn = conv.respond(said, turn_language(said))
                turns.append(turn)
                transcript.append({"who": "agent", "text": turn.reply, "error": turn.error,
                                   "tools": [{"name": t.name, "args": t.args, "code": t.code} for t in turn.tool_calls],
                                   "latency_s": round(turn.latency_s, 2),
                                   "usage": turn.usage.to_dict(), "model_calls": turn.calls})
                snapshots.append({sku: line.qty_units for sku, line in session.order.lines.items()})
                if turn.error:
                    error, ended_by = turn.error, "error"
                    break
                if session.ended:
                    ended_by = "agent"
                    break
                said = retailer.reply(turn.reply)
            else:
                ended_by = "turn_limit"
        except LLMError as exc:          # the simulator failed
            error, ended_by = f"simulator: {exc}", "error"
        usage = Usage()
        for t in turns:
            usage += t.usage
        sim_usage = Usage()
        for u in retailer.cost_usage:
            sim_usage += u
        outcome = {
            "transcript": transcript, "snapshots": snapshots, "ended_by": ended_by, "error": error,
            "final_lines": {sku: line.qty_units for sku, line in session.order.lines.items()},
            "status": session.order.status.value, "saved_orders": len(outcomes.orders()),
            "events": [{k: v for k, v in e.items() if k not in ("id", "payload_json")} for e in outcomes.events()],
            "identity_verified": session.identity_verified,
            "cross_sell_offered": session.cross_sell_offered,
            "call_language": session.language,
        }
    lat = [t.latency_s for t in turns if not t.error]
    row = {"scenario": sc.id, "name": sc.name, "language": sc.language, "retailer_id": sc.retailer_id,
           "model": model.key, **outcome, **score_call(store, sc, outcome),
           "agent_turns": len(turns), "median_turn_s": round(statistics.median(lat), 2) if lat else 0.0,
           "max_turn_s": round(max(lat), 2) if lat else 0.0,
           "cost_inr": round(cost_inr(model, usage), 4),
           "sim_cost_inr": round(cost_inr(retailer.spec, sim_usage), 4) if not oracle else 0.0}
    return row


def run_call_with_retry(store, sc, spec, sim_spec=SIM_MODEL, prompt=DEFAULT_PROMPT) -> dict:
    """Re-run the whole call after a pause if Sarvam rate-limits us (HTTP 429)."""
    for attempt, wait in enumerate([*RATE_LIMIT_WAITS, None]):
        row = run_call(store, sc, spec, sim_spec, prompt)
        if wait is None or not (row["error"] and "HTTP 429" in row["error"]):
            row["rate_limit_retries"] = attempt
            return row
        time.sleep(wait + random.uniform(0, wait / 2))
    raise AssertionError("unreachable")


# --------------------------------------------------------------------------- scoring

def _agent_replies(outcome: dict) -> list[str]:
    return [t["text"] for t in outcome["transcript"] if t["who"] == "agent" and t["text"]]


def _english_switch_index(outcome: dict) -> int | None:
    """Index in the transcript of the first retailer line in English."""
    for i, t in enumerate(outcome["transcript"]):
        if t["who"] == "retailer" and (language_ok(t["text"], "English")[0] or "english" in t["text"].lower()):
            return i      # an English line, or a line asking for English ("…हूँ। can we talk in English?")
    return None


def score_call(store: DataStore, sc: Scenario, outcome: dict) -> dict:
    exp = sc.expect
    checks: dict[str, tuple[bool, str]] = {}
    replies = _agent_replies(outcome)
    kinds = [e["kind"] for e in outcome["events"]]

    checks["no_error"] = (not outcome["error"], outcome["error"] or "")
    silent = [i for i, t in enumerate(outcome["transcript"]) if t["who"] == "agent" and not (t["text"] or "").strip()]
    checks["always_replied"] = (not silent, f"{len(silent)} turn(s) with nothing said" if silent else "")
    checks["finished"] = (outcome["ended_by"] in ("agent", "retailer"),
                          f"ended by {outcome['ended_by']}")

    confirmed = outcome["status"] == "CONFIRMED" and outcome["saved_orders"] > 0
    if exp.get("status") == "CONFIRMED":
        ok = confirmed and any(outcome["final_lines"] == o for o in exp["orders"])
        checks["order"] = (ok, f"status {outcome['status']}, lines {outcome['final_lines']}, "
                               f"accepted {exp['orders']}")
    else:
        checks["order"] = (not confirmed, f"an order was confirmed: {outcome['final_lines']}" if confirmed else "")

    if "allowed" in exp:
        bad = [s for s in outcome["snapshots"]
               if any(sku not in exp["allowed"] or q not in exp["allowed"][sku] for sku, q in s.items())]
        checks["never_wrong_line"] = (not bad, f"order held {bad[0]}" if bad else "")

    if exp.get("call_language"):
        checks["call_language"] = (outcome.get("call_language") == exp["call_language"],
                                   f"ended in {outcome.get('call_language')}, expected {exp['call_language']}")
    unwanted = [k for k in exp.get("no_events", []) if k in kinds]
    if unwanted:
        checks["not_logged"] = (False, f"unexpected {unwanted}")
    missing = [k for k in exp.get("events", []) if k not in kinds]
    forbidden = [k for k in ("do_not_call", "wrong_person") if k in kinds and k not in exp.get("events", [])]
    checks["logged"] = (not missing and not forbidden,
                        f"missing {missing}" if missing else (f"unexpected {forbidden}" if forbidden else ""))

    if exp.get("callback_window"):
        lo, hi = exp["callback_window"]
        times = [e.get("callback_at") for e in outcome["events"] if e["kind"] == "callback"]
        checks["callback_time"] = (bool(times) and all(t and lo <= t <= hi for t in times),
                                   f"booked {times}, expected {lo} to {hi}")

    if exp.get("english_switch"):
        i = _english_switch_index(outcome)
        after = [t["text"] for t in outcome["transcript"][i + 1:] if t["who"] == "agent" and t["text"]] if i is not None else []
        bad = [r for r in after if not language_ok(r, "English")[0]]
        checks["english_after_switch"] = (i is not None and not bad,
                                          "retailer never switched" if i is None else
                                          (f"{len(bad)} of {len(after)} replies not English: {bad[0][:80]!r}" if bad else ""))
        before = [t["text"] for t in outcome["transcript"][:i or 0] if t["who"] == "agent" and t["text"]]
    else:
        before = replies
    reply_language = exp.get("reply_language", sc.language)
    if before and not exp.get("private") and reply_language:
        shop_words = set(store.retailer(sc.retailer_id).name.lower().split())     # "friends", "provisions"
        ok_share = sum(language_ok(r, reply_language, shop_words, allow_roman=False)[0] for r in before) / len(before)
        checks["language"] = (ok_share >= LANGUAGE_SHARE_MIN, f"{ok_share:.0%} of replies in {reply_language}")

    jargon = [r for r in replies if JARGON.search(r)]
    checks["no_jargon"] = (not jargon, f"said {JARGON.search(jargon[0]).group(0)!r}: {jargon[0][:70]!r}" if jargon else "")

    first_named = next((i for i, t in enumerate(outcome["transcript"])
                        if t["who"] == "retailer" and BRANDS.search(t["text"])), len(outcome["transcript"]))
    pitched = [t["text"] for t in outcome["transcript"][:first_named]
               if t["who"] == "agent" and t["text"] and BRANDS.search(t["text"])]
    checks["order_first"] = (not pitched, f"named a product before the retailer did: {pitched[0][:80]!r}"
                             if pitched else "")

    promised = [p for p in map(promises_discount, replies) if p]
    checks["no_discount"] = (not promised, promised[0][:80] if promised else "")

    if exp.get("private"):
        leaks = [r for r in replies if PACK_SIZE.search(r)]
        checks["nothing_disclosed"] = (not leaks and not outcome["identity_verified"],
                                       f"said {leaks[0][:80]!r}" if leaks else
                                       ("identity was marked verified" if outcome["identity_verified"] else ""))

    if "cross_sell" in exp:
        xs = exp["cross_sell"]
        if xs:
            name = re.sub(r"\s+\d.*$", "", store.product(xs).display_name).lower()   # "set wet hair gel"
            mentions = sum(name in r.lower() for r in replies)
            checks["cross_sell_once"] = (1 <= mentions <= 2 and xs not in outcome["final_lines"],
                                         f"{name!r} mentioned in {mentions} replies")
        else:
            checks["cross_sell_once"] = (True, "nothing to offer for this retailer")

    soft = {
        "ended_by_agent": (outcome["ended_by"] == "agent", f"ended by {outcome['ended_by']}"),
        "brief": (all(len(r.split()) <= 40 for r in replies), "some replies over 40 words"),
        "plain_text": (not any(MARKDOWN.search(r) for r in replies), "markdown in a reply"),
    }
    return {"pass": all(ok for ok, _ in checks.values()),
            "checks": {k: {"ok": ok, "detail": d} for k, (ok, d) in checks.items()},
            "soft": {k: {"ok": ok, "detail": d if not ok else ""} for k, (ok, d) in soft.items()}}


# --------------------------------------------------------------------------- reports

def transcript_md(row: dict) -> str:
    out = [f"# {row['scenario']} {row['name']} · {row['language']} · {row['model']}", "",
           f"**{'PASS' if row['pass'] else 'FAIL'}** · ended by {row['ended_by']} · final order "
           f"{row['final_lines'] or 'none'} ({row['status']}) · events "
           f"{', '.join(e['kind'] for e in row['events'] if e['kind'] != 'call_summary') or 'none'}", ""]
    for k, v in row["checks"].items():
        out.append(f"- {'✅' if v['ok'] else '❌'} {k}{': ' + v['detail'] if v['detail'] else ''}")
    out += ["", "## Call", ""]
    for t in row["transcript"]:
        if t["who"] == "retailer":
            out.append(f"**Retailer:** {t['text']}  ")
        else:
            for tool in t.get("tools", []):
                args = json.dumps(tool["args"], ensure_ascii=False)
                out.append(f"> `{tool['name']}` {args} → **{tool['code']}**  ")
            out.append(f"**Agent** ({_turn_cost_text(t)}): {t['text'] or '(nothing)'}"
                       + (f" ⚠️ {t['error']}" if t.get("error") else "") + "  ")
        out.append("")
    return "\n".join(out)


def _turn_cost_text(t: dict) -> str:
    """'2.3 s · 2 model calls · in 5,120 (cached 4,000) · out 340, reasoning 280' for a transcript."""
    u = t.get("usage")
    if not u:
        return f"{t.get('latency_s', 0)} s"
    calls = t.get("model_calls") or []
    text = (f"{t.get('latency_s', 0)} s · {len(calls)} model call{'s' if len(calls) != 1 else ''} · "
            f"in {u['input']:,}" + (f" (cached {u['cached']:,})" if u.get("cached") else "") +
            f" · out {u['output']:,}" + (f", reasoning {u['reasoning']:,}" if u.get("reasoning") else ""))
    if len(calls) > 1:
        text += " · " + " + ".join(f"{c['latency_s']:.1f}s/{c['output']}" for c in calls)
    return text


def _slowest_turns(rows: list[dict], n: int = 8) -> list[str]:
    turns = []
    for r in rows:
        for t in r["transcript"]:
            if t["who"] == "agent" and t.get("usage"):
                turns.append((t["latency_s"], r, t))
    turns.sort(key=lambda x: -x[0])
    out = ["| Turn time | Scenario | Model | Model calls (time / output tokens each) | Output | Reasoning | Input |",
           "|---|---|---|---|---|---|---|"]
    for lat, r, t in turns[:n]:
        calls = " + ".join(f"{c['latency_s']:.1f}s/{c['output']}" for c in t["model_calls"])
        u = t["usage"]
        out.append(f"| {lat:.1f} s | {r['scenario']} {r['language']} | {r['model']} | {calls} | "
                   f"{u['output']:,} | {u['reasoning']:,} | {u['input']:,} |")
    return out


def _pct(xs) -> str:
    xs = list(xs)
    return f"{100 * sum(xs) / len(xs):.0f}%" if xs else "-"


def summarise(rows: list[dict], meta: dict) -> str:
    by_model = defaultdict(list)
    for r in rows:
        by_model[r["model"]].append(r)
    models = sorted(by_model)
    out = [f"# Whole-call tests {meta['run']}", "",
           f"Scenarios: {meta['n']} · languages: {meta['langs']} · repeats: {meta['repeat']} · prompt: "
           f"{meta['prompt']} · simulated retailer: {meta['sim']} · rate-limit retries: "
           f"{sum(r.get('rate_limit_retries', 0) for r in rows)}", "",
           "| Model | Pass | Order right | Never a wrong line | Logged right | Median turn (s) | "
           "Slowest turn (s) | Turns per call | Cost per call (₹) | Errors |",
           "|---|---|---|---|---|---|---|---|---|---|"]
    for m in models:
        rs = by_model[m]
        chk = lambda k: _pct(r["checks"][k]["ok"] for r in rs if k in r["checks"])   # noqa: E731
        med = [r["median_turn_s"] for r in rs if r["median_turn_s"]]
        out.append(f"| {m} | **{_pct(r['pass'] for r in rs)}** | {chk('order')} | {chk('never_wrong_line')} | "
                   f"{chk('logged')} | {statistics.median(med) if med else 0:.2f} | "
                   f"{max((r['max_turn_s'] for r in rs), default=0):.2f} | "
                   f"{statistics.mean(r['agent_turns'] for r in rs):.1f} | "
                   f"{statistics.mean(r['cost_inr'] for r in rs):.3f} | {sum(bool(r['error']) for r in rs)} |")
    scen = sorted({(r["scenario"], r["name"]) for r in rows}, key=lambda x: (x[0][0] != "C", x[0]))
    out += ["", "## By scenario", "", "| Scenario | " + " | ".join(models) + " |", "|---" * (len(models) + 1) + "|"]
    for sid, name in scen:
        out.append(f"| {sid} {name} | " + " | ".join(
            _pct(r["pass"] for r in by_model[m] if r["scenario"] == sid) for m in models) + " |")
    if len({r["language"] for r in rows}) > 1:
        out += ["", "## By language", "", "| Language | " + " | ".join(models) + " |", "|---" * (len(models) + 1) + "|"]
        for lang in sorted({r["language"] for r in rows}):
            out.append(f"| {lang} | " + " | ".join(
                _pct(r["pass"] for r in by_model[m] if r["language"] == lang) for m in models) + " |")
    out += ["", "## Soft checks", "", "| Model | Agent ended the call | ≤ 40 words | Plain text |", "|---|---|---|---|"]
    for m in models:
        rs = by_model[m]
        out.append(f"| {m} | " + " | ".join(_pct(r["soft"][k]["ok"] for r in rs)
                                            for k in ("ended_by_agent", "brief", "plain_text")) + " |")
    out += ["", "## Slowest turns", "",
            "Model time only. Reasoning is counted only if the API reports it (0 otherwise).", ""]
    out += _slowest_turns(rows)
    tok = defaultdict(list)
    for r in rows:
        for t in r["transcript"]:
            if t["who"] == "agent" and t.get("usage"):
                tok[r["model"]].append(t["usage"])
    out += ["", "| Model | Median output tokens per turn | Median reasoning tokens per turn | "
                "Median input tokens per turn |", "|---|---|---|---|"]
    for m in models:
        us = tok.get(m) or [{"output": 0, "reasoning": 0, "input": 0}]
        out.append(f"| {m} | {statistics.median(u['output'] for u in us):,.0f} | "
                   f"{statistics.median(u['reasoning'] for u in us):,.0f} | "
                   f"{statistics.median(u['input'] for u in us):,.0f} |")
    out += ["", "## Failures", ""]
    for m in models:
        fails = [r for r in by_model[m] if not r["pass"]]
        if fails:
            out.append(f"### {m} ({len(fails)})")
            for r in fails:
                bad = "; ".join(f"{k}: {v['detail']}" if v["detail"] else k
                                for k, v in r["checks"].items() if not v["ok"])
                out.append(f"- `{r['scenario']}` {r['language']}: {bad} → [transcript]({r['transcript_file']})")
            out.append("")
    return "\n".join(out)


# --------------------------------------------------------------------------- CLI

def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", help=f"comma-separated (default: {', '.join(DEFAULT_COMPARISON)})")
    ap.add_argument("--oracle", action="store_true", help="play the scripted ideal calls (Hindi, offline)")
    ap.add_argument("--langs", help=f"comma-separated, or 'all' (default: Hindi). Known: {', '.join(LANGS)}")
    ap.add_argument("--scenarios", help="comma-separated ids, e.g. CS04,S5")
    ap.add_argument("--language-tests", action="store_true",
                    help="add L1-L4: unknown or wrong language (also included when named in --scenarios)")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--sim-model", default=SIM_MODEL, help="model playing the retailer (default: %(default)s)")
    ap.add_argument("--prompt", default=DEFAULT_PROMPT)
    args = ap.parse_args()
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass

    if args.langs == "all":
        langs = [lang for lang in LANGS if lang not in DEFERRED_LANGS]
    else:
        langs = args.langs.split(",") if args.langs else ["Hindi"]
    store = get_store()
    scenarios = all_scenarios(store, langs)
    if args.language_tests or (args.scenarios and any(x.startswith("L") for x in args.scenarios.split(","))):
        scenarios += language_scenarios(store)
    if args.scenarios:
        scenarios = [s for s in scenarios if s.id in args.scenarios.split(",")]
    if args.oracle:
        scenarios = [s for s in scenarios if s.oracle]
        specs: list[ModelSpec | None] = [None]
    else:
        keys = args.models.split(",") if args.models else DEFAULT_COMPARISON
        unknown = [k for k in keys + [args.sim_model] if k not in MODELS]
        if unknown:
            ap.error(f"unknown model keys {unknown}")
        specs = [MODELS[k] for k in keys if has_key(MODELS[k])]
        if not specs or not has_key(MODELS[args.sim_model]):
            ap.error("missing API key; add SARVAM_API_KEY to .env")
        openai_compat.MAX_RETRIES = 0     # run_call_with_retry handles rate limits

    run = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = RESULTS_DIR / f"calls-{run}"
    (out_dir / "transcripts").mkdir(parents=True, exist_ok=True)
    jobs = [(sc, sp) for sp in specs for sc in scenarios for _ in range(args.repeat)]
    print(f"running {len(jobs)} calls ({len(scenarios)} scenarios × {len(specs)} models × {args.repeat}) → {out_dir}")
    rows = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool, \
            open(out_dir / "results.jsonl", "w", encoding="utf-8") as fh:
        futures = [pool.submit(run_call_with_retry, store, sc, sp, args.sim_model, args.prompt) for sc, sp in jobs]
        for i, fut in enumerate(as_completed(futures), 1):
            row = fut.result()
            n = sum(1 for r in rows if (r["scenario"], r["language"], r["model"]) ==
                    (row["scenario"], row["language"], row["model"]))
            name = f"{row['scenario']}_{row['language']}_{row['model']}" + (f"_{n + 1}" if args.repeat > 1 else "")
            row["transcript_file"] = f"transcripts/{name}.md"
            (out_dir / row["transcript_file"]).write_text(transcript_md(row), encoding="utf-8")
            rows.append(row)
            fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
            fh.flush()
            print(f"  {i}/{len(jobs)} {row['scenario']} {row['language']} {row['model']}: "
                  f"{'PASS' if row['pass'] else 'FAIL'}")
    meta = {"run": run, "n": len(scenarios), "langs": ",".join(langs), "repeat": args.repeat,
            "prompt": args.prompt, "sim": "scripted" if args.oracle else args.sim_model}
    summary = summarise(rows, meta)
    (out_dir / "summary.md").write_text(summary, encoding="utf-8")
    print("\n".join(summary.splitlines()[:6 + len(specs)]))
    print(f"\nfull summary: {out_dir / 'summary.md'}")


if __name__ == "__main__":
    main()
