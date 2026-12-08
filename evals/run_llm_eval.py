"""Head-to-head comparison of conversation models on the same cases, prompt and tools.

    .venv/bin/python -m evals.run_llm_eval                         # all models with an API key in .env
    .venv/bin/python -m evals.run_llm_eval --models claude-haiku,sarvam-105b --langs Hindi,Tamil
    .venv/bin/python -m evals.run_llm_eval --oracle                # offline check of the cases themselves
    .venv/bin/python -m evals.run_llm_eval --transcripts evals/results/<stt run>/transcripts.json

Each case runs as a fresh call: real tools, a throwaway database, a fixed clock. Results go to
evals/results/<run>/ as results.jsonl (one line per case and model) and summary.md.
"""

from __future__ import annotations

import argparse
import json
import statistics
import random
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from agent.conversation import DEFAULT_PROMPT, Conversation
from agent.data_loader import DataStore, get_store
from agent.llm import openai_compat
from agent.llm.base import ModelSpec
from agent.llm.registry import DEFAULT_COMPARISON, MODELS, cost_inr, has_key, usd_inr
from agent.llm.scripted import scripted_spec
from agent.outcomes import OutcomeStore
from agent.tools import CallSession
from evals.llm_cases import AGENT, CASES, DEFERRED_LANGS
from evals.scoring import score

NOW = datetime(2026, 11, 20, 15, 30)       # the data snapshot date, inside R003's calling window
RESULTS_DIR = Path(__file__).parent / "results"


def _oracle_spec(case: dict, session: CallSession) -> ModelSpec:
    calls = [[name, {k: (session.order.version if v == "$summary_version" else v) for k, v in args.items()}]
             for name, args in case["oracle"]]
    lang = case["expect"].get("reply_language", case["language"])
    text = "Done. Anything else?" if lang == "English" else AGENT[case["language"]]["opener"]
    return scripted_spec([{"tool_calls": calls}, {"text": text}], key="oracle")


def run_case(store: DataStore, case: dict, spec: ModelSpec | None, utterance: str | None = None,
             prompt: str = DEFAULT_PROMPT) -> dict:
    """spec=None runs the case's ideal tool calls instead of a model."""
    with tempfile.TemporaryDirectory() as tmp:
        outcomes = OutcomeStore(Path(tmp) / "eval.db", Path(tmp) / "out")
        session = CallSession(store, case["retailer_id"], outcomes, clock=lambda: NOW,
                              call_id=f"EVAL-{case['id']}")
        session.execute("verify_identity", {"is_correct_retailer": True})
        for sku, qty in case["setup"]["lines"].items():
            r = session.execute("add_item", {"product_mention": store.product(sku).display_name,
                                             "sku_id": sku, "quantity": qty})
            assert r["ok"], f"{case['id']}: setup failed: {r}"
        if case["setup"]["read_back"]:
            assert session.execute("read_back_order", {})["ok"]
        n_events = len(outcomes.events())
        model = spec or _oracle_spec(case, session)
        conv = Conversation(session, model, prompt_file=prompt, history=case["history"])
        turn = conv.respond(utterance or case["utterance"])
        outcome = {
            "reply": turn.reply, "error": turn.error,
            "lines": {sku: line.qty_units for sku, line in session.order.lines.items()},
            "status": session.order.status.value,
            "events": [e["kind"] for e in outcomes.events()[n_events:]],
            "callbacks": [e.get("callback_at") for e in outcomes.events()[n_events:] if e["kind"] == "callback"],
            "tool_calls": [{"name": t.name, "args": t.args, "code": t.code, "dropped_args": t.dropped_args}
                           for t in turn.tool_calls],
        }
    result = score(case, outcome)
    u = turn.usage
    return {"case_id": case["id"], "model": model.key, "language": case["language"],
            "situation": case["situation"], "utterance": utterance or case["utterance"],
            **outcome, **result,
            "latency_s": round(turn.latency_s, 3), "first_latency_s": round(turn.first_latency_s, 3),
            "model_calls": turn.model_calls,
            "usage": {"input": u.input_tokens, "output": u.output_tokens, "cached": u.cached_input_tokens},
            "cost_inr": round(cost_inr(model, u), 5)}


RATE_LIMIT_WAITS = [5, 10, 20, 40, 60, 60]   # seconds before each retry of a rate-limited case


def run_case_with_retry(store: DataStore, case: dict, spec: ModelSpec | None, utterance: str | None = None,
                        prompt: str = DEFAULT_PROMPT) -> dict:
    """Re-run the whole case after a pause when the provider rate-limits us (HTTP 429), so a
    rate limit is neither a failure nor extra latency. The number of retries is recorded."""
    for attempt, wait in enumerate([*RATE_LIMIT_WAITS, None]):
        row = run_case(store, case, spec, utterance, prompt)
        if wait is None or not (row["error"] and "HTTP 429" in row["error"]):
            row["rate_limit_retries"] = attempt
            return row
        time.sleep(wait + random.uniform(0, wait / 2))
    raise AssertionError("unreachable")


def _pct(xs: list[bool]) -> str:
    return f"{100 * sum(xs) / len(xs):.0f}%" if xs else "-"


def _p90(xs: list[float]) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(0.9 * (len(xs) - 1))))] if xs else 0.0


def summarise(rows: list[dict], meta: dict) -> str:
    by_model: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_model[r["model"]].append(r)
    models = sorted(by_model, key=lambda m: -sum(r["pass"] for r in by_model[m]) / len(by_model[m]))
    out = [f"# Model comparison run {meta['run']}", "",
           f"Cases: {meta['n_cases']} · repeats: {meta['repeat']} · prompt: {meta['prompt']} · "
           f"input: {meta['input']} · USD→INR {meta['usd_inr']} [ASSUMPTION] · "
           f"rate-limit retries: {sum(r.get('rate_limit_retries', 0) for r in rows)}", "",
           "## Overall", "",
           "| Model | Pass | Order right | Logged right | Asked when needed | Language | Median turn (s) | "
           "p90 turn (s) | Model calls/turn | Cost/turn (₹) | Errors |",
           "|---|---|---|---|---|---|---|---|---|---|---|"]
    for m in models:
        rs = by_model[m]
        chk = lambda k: _pct([r["checks"][k]["ok"] for r in rs if k in r["checks"]])  # noqa: E731
        lat = [r["latency_s"] for r in rs if not r["error"]]
        out.append(f"| {m} | **{_pct([r['pass'] for r in rs])}** | {chk('order')} | {chk('events')} | "
                   f"{chk('clarify')} | {chk('language')} | {statistics.median(lat) if lat else 0:.2f} | "
                   f"{_p90(lat):.2f} | {statistics.mean(r['model_calls'] for r in rs):.1f} | "
                   f"{statistics.mean(r['cost_inr'] for r in rs):.3f} | {sum(bool(r['error']) for r in rs)} |")
    for title, key in (("By situation", "situation"), ("By language", "language")):
        groups = sorted({r[key] for r in rows})
        out += ["", f"## {title}", "", "| " + key.title() + " | " + " | ".join(models) + " |",
                "|---" * (len(models) + 1) + "|"]
        for g in groups:
            out.append(f"| {g} | " + " | ".join(_pct([r["pass"] for r in by_model[m] if r[key] == g])
                                               for m in models) + " |")
    out += ["", "## Soft checks", "", "| Model | ≤ 40 words | Plain text |", "|---|---|---|"]
    for m in models:
        rs = by_model[m]
        out.append(f"| {m} | {_pct([r['soft']['brief']['ok'] for r in rs])} | "
                   f"{_pct([r['soft']['plain_text']['ok'] for r in rs])} |")
    out += ["", "## Failures", ""]
    for m in models:
        fails = [r for r in by_model[m] if not r["pass"]]
        if not fails:
            continue
        out.append(f"### {m} ({len(fails)})")
        for r in fails[:60]:
            bad = ", ".join(f"{k}: {v['detail']}" if v["detail"] else k
                            for k, v in r["checks"].items() if not v["ok"])
            out.append(f"- `{r['case_id']}` {bad}. Reply: {r['reply'][:160]!r}")
        out.append("")
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", help="comma-separated keys from agent/llm/registry.py "
                                     f"(default: those of {', '.join(DEFAULT_COMPARISON)} with an API key)")
    ap.add_argument("--oracle", action="store_true", help="run the ideal tool calls instead of models")
    ap.add_argument("--langs", help="comma-separated languages (default: all except deferred ones: "
                    f"{', '.join(sorted(DEFERRED_LANGS))})")
    ap.add_argument("--situations", help="comma-separated situations")
    ap.add_argument("--cases", help="comma-separated case ids")
    ap.add_argument("--repeat", type=int, default=1, help="run each case N times (models are not deterministic)")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--prompt", default=DEFAULT_PROMPT, help="file in agent/prompts/ (default: %(default)s)")
    ap.add_argument("--transcripts", help="JSON {case_id: transcript} from the STT test, used instead of "
                                          "the written utterances")
    args = ap.parse_args()

    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass

    if args.langs:
        cases = [c for c in CASES if c["language"] in args.langs.split(",")]
    else:
        cases = [c for c in CASES if c["language"] not in DEFERRED_LANGS]
    if args.situations:
        cases = [c for c in cases if c["situation"] in args.situations.split(",")]
    if args.cases:
        cases = [c for c in cases if c["id"] in args.cases.split(",")]
    transcripts = json.loads(Path(args.transcripts).read_text()) if args.transcripts else None
    if transcripts:
        cases = [c for c in cases if c["id"] in transcripts]

    if args.oracle:
        specs: list[ModelSpec | None] = [None]
    else:
        keys = args.models.split(",") if args.models else DEFAULT_COMPARISON
        unknown = [k for k in keys if k not in MODELS]
        if unknown:
            ap.error(f"unknown model keys {unknown}; known: {', '.join(MODELS)}")
        specs = [MODELS[k] for k in keys if has_key(MODELS[k])]
        skipped = [k for k in keys if not has_key(MODELS[k])]
        if skipped:
            print(f"skipping (no API key in .env): {', '.join(skipped)}")
        if not specs:
            ap.error("no model has an API key; add keys to .env (see .env.example)")

    openai_compat.MAX_RETRIES = 0       # run_case_with_retry handles rate limits
    store = get_store()
    run = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = RESULTS_DIR / run
    out_dir.mkdir(parents=True, exist_ok=True)
    jobs = [(c, s) for s in specs for c in cases for _ in range(args.repeat)]
    print(f"running {len(jobs)} turns ({len(cases)} cases × {len(specs)} models × {args.repeat}) → {out_dir}")
    rows = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool, \
            open(out_dir / "results.jsonl", "w", encoding="utf-8") as fh:
        futures = {pool.submit(run_case_with_retry, store, c, s, (transcripts or {}).get(c["id"]), args.prompt): (c, s)
                   for c, s in jobs}
        for i, fut in enumerate(as_completed(futures), 1):
            row = fut.result()
            rows.append(row)
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            fh.flush()
            if i % 20 == 0 or i == len(jobs):
                print(f"  {i}/{len(jobs)}")
    meta = {"run": run, "n_cases": len(cases), "repeat": args.repeat, "prompt": args.prompt,
            "input": "STT transcripts" if transcripts else "written utterances", "usd_inr": usd_inr()}
    summary = summarise(rows, meta)
    (out_dir / "summary.md").write_text(summary, encoding="utf-8")
    print("\n".join(summary.splitlines()[:8 + len(specs)]))
    print(f"\nfull summary: {out_dir / 'summary.md'}")


if __name__ == "__main__":
    main()
