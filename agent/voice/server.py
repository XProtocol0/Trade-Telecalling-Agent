"""Browser "call" with the voice agent.

    .venv/bin/python -m agent.voice.server              # then open http://localhost:7860
    .venv/bin/python -m agent.voice.server --model sarvam-105b --port 7860 --save

The page lets you pick a retailer and press Call; you are the retailer, speaking into the mic.
Audio path: browser mic -> WebRTC -> Silero voice detection -> Saaras v4 speech-to-text
(code-mix, told the retailer's language, product names as hints) -> our agent (the same
Conversation and tools as the text agent) -> Bulbul v3 text-to-speech -> WebRTC -> speaker.
The page shows the transcript, every tool call, the order and the timings live.

By default nothing is kept: calls write to a throwaway store that lasts as long as the server, so
they show on the dashboard (/dashboard) but trying "don't call me again" does not block the shop
for good. --save writes to the real outcome store. --demo-data starts with a sample day of calls.

[ASSUMPTION] Localhost only: no TURN server, no authentication. Real telephony (Exotel, Plivo)
would swap the transport, not the agent (Phase 6).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import tempfile
from datetime import datetime
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI
from fastapi.responses import FileResponse, JSONResponse
from loguru import logger
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.services.sarvam.stt import SarvamSTTService
from pipecat.services.sarvam.tts import SarvamTTSService
from pipecat.transports.base_transport import TransportParams
from pipecat.transports.smallwebrtc.request_handler import (
    SmallWebRTCPatchRequest,
    SmallWebRTCRequest,
    SmallWebRTCRequestHandler,
)
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport
from pipecat.turns.user_stop.speech_timeout_user_turn_stop_strategy import SpeechTimeoutUserTurnStopStrategy
from pipecat.turns.user_turn_strategies import UserTurnStrategies, default_user_turn_start_strategies

import json

from agent import config
from agent.conversation import Conversation
from agent.data_loader import get_store
from agent.llm.registry import MODELS
from agent.outcomes import OutcomeStore
from agent.scheduler import is_dialable
from agent.tools import CallNotAllowed, CallSession
from agent.languages import VOICE_SUPPORTED
from agent.voice.brain import LANGUAGE_CODES, AgentBrain, LanguageTap
from api.server import mount

WEB_DIR = Path(__file__).resolve().parents[2] / "web"
DEFAULT_MODEL = "sarvam-105b-conv"   # Phase 3: about 4x faster per turn; the tools catch its riskiest mistakes
TTS_MODEL = "bulbul:v3"              # covers all nine languages; v4-flash is faster but its voices differ
SPEAKER = "shubh"                    # [ASSUMPTION] a neutral male voice; change with --speaker
END_OF_TURN_SILENCE_S = 0.6          # [ASSUMPTION] 0.8 -> 0.6 on 2026-12-09: no cut-offs with Bulbul speech; real
                                     # shopkeepers pause longer mid-sentence, so watch for cut-offs on real calls



def keyterms(store) -> list[str]:
    """Recognition hints for Saaras v4 (at most 50, 64 characters each): our brands and products,
    so "Parachute 500 ml" is less likely to become "Parachute Iron 1000 ml" (seen in Phase 2)."""
    terms = ["Parachute", "Saffola", "Livon", "Set Wet", "Nihar", "Marico", "darjan", "peti"]
    terms += [p.display_name for p in store.products.values()]
    return list(dict.fromkeys(t[:64] for t in terms))[:50]


class Options:
    model = DEFAULT_MODEL
    speaker = SPEAKER
    save = False
    end_silence_s = END_OF_TURN_SILENCE_S
    # Where calls write their outcomes: the real store with --save, else one throwaway store for
    # as long as the server runs (so the dashboard shows this session's calls, and nothing is kept).
    outcomes: OutcomeStore | None = None
    source = "session"
    live: dict = {}            # calls in progress, for the dashboard (/api/live)


async def run_call(connection, retailer_id: str, opts: Options, language_mode: str | None = None) -> None:
    """language_mode: None to use what we know of the shop's language; "unknown" to call as if
    the workbook had none (agent.languages: guess from the state, speech-to-text auto-detects)."""
    store = get_store()
    outcomes = opts.outcomes
    try:
        session = CallSession(store, retailer_id, outcomes, clock=datetime.now,
                              language="unknown" if language_mode == "unknown" else None)
    except CallNotAllowed as exc:
        reason = str(exc)
        if opts.source != "real" and retailer_id in outcomes.dnc_retailers():
            reason += " (asked on a call in this session; restart the server to reset)"
        connection.send_app_message({"type": "refused", "reason": reason})
        return
    session.restrict_languages(VOICE_SUPPORTED)
    language = session.language
    # Speech-to-text starts on auto-detect, even when we trust the record: told the wrong language,
    # Saaras translates into it (Tamil "anuppunga" came back as Hindi "भेजो"), which would hide a
    # wrong record. Auto-detect was right 91% of the time on short lines, and its confident answers
    # almost always (evals/results/langid-20261209-140402). Once the retailer's language is
    # confirmed (or after 2 turns for a trusted record), the brain sets it as the hint.
    stt_language = None
    conv = Conversation(session, opts.model)
    key = os.environ["SARVAM_API_KEY"]

    transport = SmallWebRTCTransport(webrtc_connection=connection,
                                     params=TransportParams(audio_in_enabled=True, audio_out_enabled=True))
    stt = SarvamSTTService(api_key=key, mode="codemix", keyterms=keyterms(store),
                           settings=SarvamSTTService.Settings(
                               model="saaras:v4", language=LANGUAGE_CODES[stt_language] if stt_language else None))
    tts = SarvamTTSService(api_key=key, settings=SarvamTTSService.Settings(
        model=TTS_MODEL, voice=opts.speaker, language=LANGUAGE_CODES[language]))
    context = LLMContext()
    turns = LLMContextAggregatorPair(context, user_params=LLMUserAggregatorParams(
        vad_analyzer=SileroVADAnalyzer(),
        user_turn_strategies=UserTurnStrategies(
            start=default_user_turn_start_strategies(),
            stop=[SpeechTimeoutUserTurnStopStrategy(user_speech_timeout=opts.end_silence_s)])))
    # Every live call is logged for review (what was heard, tool calls, replies, timings).
    log_path = config.OUTPUT_DIR / "call_logs" / f"{datetime.now():%Y%m%d-%H%M%S}_{retailer_id}_{opts.model}.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)

    r = store.retailer(retailer_id)
    live = {"call_id": session.call_id, "retailer_id": retailer_id, "shop": r.name, "language": language,
            "started_at": datetime.now().isoformat(timespec="seconds"), "last_said": "", "order": []}

    def on_event(event: dict) -> None:
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), **event},
                                ensure_ascii=False, default=str) + "\n")
        connection.send_app_message(event)
        if event.get("type") == "turn":
            live["last_said"] = event.get("reply") or ""
            live["order"] = (event.get("order") or {}).get("lines", [])
            live["language"] = event.get("call_language") or live["language"]

    tap = LanguageTap()
    brain = AgentBrain(conv, on_event=on_event, tap=tap, stt_language=stt_language,
                       stt_settings=SarvamSTTService.Settings, tts_settings=SarvamTTSService.Settings)

    pipeline = Pipeline([transport.input(), stt, tap, turns.user(), brain, tts, transport.output(),
                         turns.assistant()])
    task = PipelineTask(pipeline, params=PipelineParams(enable_metrics=True))

    @transport.event_handler("on_client_connected")
    async def _connected(transport, client):
        opts.live[session.call_id] = live
        connection.send_app_message({"type": "connected", "retailer": retailer_id, "shop": r.name,
                                     "city": r.city, "language": language, "model": opts.model,
                                     "language_source": session.language_source,
                                     "stt": stt_language or "auto-detect"})

    @transport.event_handler("on_client_disconnected")
    async def _disconnected(transport, client):
        await task.cancel()

    try:
        await PipelineRunner(handle_sigint=False).run(task)
    finally:
        opts.live.pop(session.call_id, None)
        if not session.ended:
            # The retailer hung up (or the page closed) before the agent ended the call: still log
            # the call, so it shows on the dashboard. Any unconfirmed order is discarded.
            session.hang_up("not_reachable" if not session.identity_verified else "no_order",
                            "Call dropped before the agent ended it.")
        logger.info(f"call with {retailer_id} finished: outcome {session.outcome}, order "
                    f"{session.order.status.value} {dict((s, l.qty_units) for s, l in session.order.lines.items())}")


def create_app(opts: Options) -> FastAPI:
    app = FastAPI(title="Marico telecalling agent: voice demo")
    handler = SmallWebRTCRequestHandler()
    if opts.outcomes is None:
        opts.outcomes = OutcomeStore() if opts.save else _session_store()
        opts.source = "real" if opts.save else "session"
    mount(app, lambda: opts.outcomes, live=opts.live, source=opts.source, voice=True)

    @app.get("/")
    async def page():
        return FileResponse(WEB_DIR / "call.html")

    @app.get("/api/retailers")
    async def retailers():
        store = get_store()
        dnc = opts.outcomes.dnc_retailers()
        out = []
        for rid, r in store.retailers.items():
            ok, why = is_dialable(store, rid, dnc)
            out.append({"id": rid, "shop": r.name, "city": r.city, "language": r.preferred_language,
                        "dialable": ok, "why": why})
        return out

    @app.post("/api/offer")
    async def offer(request: dict, background: BackgroundTasks):
        data = request.get("request_data") or request.get("requestData") or {}
        retailer_id = data.get("retailer_id", "R003")
        language_mode = data.get("language_mode")

        async def start(connection):
            background.add_task(run_call, connection, retailer_id, opts, language_mode)

        fields = {k: request.get(k) for k in ("sdp", "type", "pc_id", "restart_pc")}
        answer = await handler.handle_web_request(SmallWebRTCRequest(**fields, request_data=data), start)
        return JSONResponse(answer)

    @app.patch("/api/offer")
    async def ice(request: dict):
        await handler.handle_patch_request(SmallWebRTCPatchRequest(**request))
        return {"ok": True}

    return app


def _session_store() -> OutcomeStore:
    tmp = Path(tempfile.mkdtemp(prefix="marico-session-"))
    return OutcomeStore(tmp / "session.db", tmp / "outputs")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default=DEFAULT_MODEL, help=f"one of: {', '.join(MODELS)}")
    ap.add_argument("--speaker", default=SPEAKER, help="Bulbul v3 voice (e.g. shubh, priya, aditya, kavya)")
    ap.add_argument("--end-silence", type=float, default=END_OF_TURN_SILENCE_S,
                    help="seconds of silence that end the retailer's turn (default: %(default)s)")
    ap.add_argument("--save", action="store_true", help="write outcomes to the real outcome store")
    ap.add_argument("--demo-data", action="store_true",
                    help="start the session with a sample day of calls on the dashboard (not with --save)")
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--port", type=int, default=7860)
    args = ap.parse_args()
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass
    if not os.environ.get("SARVAM_API_KEY"):
        raise SystemExit("SARVAM_API_KEY is not set; add it to .env")
    opts = Options()
    opts.model, opts.speaker, opts.save, opts.end_silence_s = args.model, args.speaker, args.save, args.end_silence
    if args.demo_data:
        if args.save:
            raise SystemExit("--demo-data writes sample calls; it cannot be used with --save")
        from api.demo_data import make_demo_day
        opts.outcomes, opts.source = _session_store(), "demo"
        make_demo_day(opts.outcomes)
    import uvicorn
    print(f"Open http://{args.host}:{args.port} and press Call (model {opts.model}, voice {opts.speaker}).")
    print(f"Dashboard: http://{args.host}:{args.port}/dashboard")
    uvicorn.run(create_app(opts), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
