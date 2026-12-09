"""Talk to the agent in the terminal: you play the retailer.

    .venv/bin/python -m agent.chat R003                       # Friends Provisions, Delhi (Hindi)
    .venv/bin/python -m agent.chat R011 --model sarvam-105b-conv --tools
    .venv/bin/python -m agent.chat R003 --save                # keep the order and outcomes

Type what the retailer says, in any language or mix. The call starts when you say hello.
Commands: /order shows the current order, /quit hangs up.

By default nothing is kept: orders, callbacks, do-not-call requests and so on go to a throwaway
database, so trying "don't call me again" does not block the retailer. --save writes them to
the real outcome store (data/outcomes.db and data/outputs/).
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from agent.conversation import DEFAULT_PROMPT, Conversation, turn_language
from agent.data_loader import get_store
from agent.llm.base import LLMError
from agent.llm.registry import MODELS, has_key
from agent.outcomes import OutcomeStore
from agent.tools import CallNotAllowed, CallSession

DEFAULT_MODEL = "sarvam-105b"


def _print_end(session: CallSession, outcomes: OutcomeStore, saved: bool) -> None:
    print("\n── call ended " + "─" * 50)
    order = session.order
    if order.lines:
        print(f"Order ({order.status.value}):")
        for sku, line in order.lines.items():
            print(f"  {line.qty_units:>4} × {session.store.product(sku).display_name} ({sku})")
    else:
        print("No order.")
    events = [e for e in outcomes.events() if e["kind"] != "call_summary"]
    for e in events:
        detail = {k: v for k, v in e.items()
                  if k not in ("id", "kind", "call_id", "retailer_id", "at", "payload_json")}
        print(f"Logged {e['kind']}: {json.dumps(detail, ensure_ascii=False)}")
    for rec in outcomes.orders():
        print("Order record for the order system:")
        print(json.dumps(rec, ensure_ascii=False, indent=2, default=str))
    if not saved:
        print("(Not saved. Use --save to keep orders and outcomes.)")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("retailer_id")
    ap.add_argument("--model", default=DEFAULT_MODEL, help=f"one of: {', '.join(MODELS)}")
    ap.add_argument("--tools", action="store_true", help="show each tool call and its result")
    ap.add_argument("--save", action="store_true", help="write outcomes to the real outcome store")
    ap.add_argument("--language", help="override the retailer's preferred language, or \"unknown\" to call as if we had none")
    ap.add_argument("--prompt", default=DEFAULT_PROMPT)
    args = ap.parse_args()
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass
    if args.model not in MODELS:
        ap.error(f"unknown model {args.model}")
    if not has_key(MODELS[args.model]):
        ap.error("no API key for that model; add it to .env (see .env.example)")

    store = get_store()
    tmp = None if args.save else tempfile.TemporaryDirectory()
    outcomes = OutcomeStore() if args.save else OutcomeStore(Path(tmp.name) / "chat.db", Path(tmp.name) / "out")
    try:
        session = CallSession(store, args.retailer_id, outcomes, clock=datetime.now, language=args.language)
    except CallNotAllowed as exc:
        sys.exit(f"Not calling: {exc}")
    conv = Conversation(session, args.model, prompt_file=args.prompt)
    r = store.retailer(args.retailer_id)
    how = "" if session.language_source in ("record", "override") else f", {session.language_source.replace('_', ' ')}"
    print(f"Calling {r.name}, {r.city} ({session.language}{how}) with {args.model}. "
          "You are the retailer; say hello to start. /order, /quit\n")
    try:
        while not session.ended:
            try:
                said = input("Retailer> ").strip()
            except EOFError:
                break
            if not said:
                continue
            if said == "/quit":
                break
            if said == "/order":
                print(json.dumps(session.order.summary(), ensure_ascii=False, indent=2, default=str))
                continue
            try:
                turn = conv.respond(said, turn_language(said))
            except LLMError as exc:
                print(f"  [model error: {exc}]")
                continue
            if args.tools:
                for t in turn.tool_calls:
                    print(f"  · {t.name} {json.dumps(t.args, ensure_ascii=False)} → {t.code}")
            if turn.error:
                print(f"  [{turn.error}]")
            print(f"Agent ({turn.latency_s:.1f} s)> {turn.reply or '(nothing)'}\n")
    except KeyboardInterrupt:
        print()
    _print_end(session, outcomes, args.save)
    if tmp:
        tmp.cleanup()


if __name__ == "__main__":
    main()
