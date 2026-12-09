"""Automated voice calls: a "retailer" speaks real audio to the running voice server.

    .venv/bin/python -m agent.voice.server --port 7860 &          # start the server first
    .venv/bin/python -m evals.voice_smoke --scenario CS04         # a Phase 3 scenario, scored
    .venv/bin/python -m evals.voice_smoke --scenario S1,S5 --language Hindi
    .venv/bin/python -m evals.voice_smoke --lines "हाँ जी, हैलो?" "हाँ जी, बोलिए।" ...   # fixed lines

What it does, like a person on the browser page:
1. The retailer is the Phase 3 simulated shopkeeper (--scenario), or fixed lines (--lines).
   Each line is spoken by Bulbul (cached in evals/audio/tts/voice/), 16 kHz.
2. It joins the call over WebRTC and says the first line.
3. After each agent reply it waits for the reply to be spoken, then says the next line. The
   simulated retailer decides that line from the agent's reply text.
4. A scenario call is scored with the same checks as Phase 3, from what the agent heard (the
   speech-to-text), did and said.
5. Everything is saved to evals/results/voice-<run>/<scenario>/: agent.wav (the agent's voice),
   events.jsonl, transcript.md, and summary.md for the run.

Cost per call (Sarvam): the retailer lines' text-to-speech (cached after the first run), the
speech-to-text of the call, the agent's replies' text-to-speech, and the chat model.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import fractions
import hashlib
import json
import os
import time
import wave
from datetime import datetime
from pathlib import Path

import httpx
import numpy as np
from aiortc import RTCPeerConnection, RTCSessionDescription
from aiortc.contrib.media import MediaRecorder
from aiortc.mediastreams import AUDIO_PTIME, MediaStreamTrack
from av import AudioFrame

from agent.conversation import detect_english
from agent.data_loader import get_store
from evals.call_scenarios import all_scenarios, language_scenarios
from evals.run_call_eval import MAX_RETAILER_TURNS, SIM_MODEL, score_call
from evals.run_stt_eval import LANG_CODES, _post, error_rates
from evals.simulator import LLMRetailer, ScriptedRetailer

RATE = 16000
CACHE = Path(__file__).parent / "audio" / "tts" / "voice"
RESULTS = Path(__file__).parent / "results"
HINDI_ORDER_CALL = ["हाँ जी, हैलो?", "हाँ जी, Friends Provisions है, बोलिए।",
                    "Parachute 500 ml के 10 piece भेज दो।", "नहीं, बस इतना ही।", "हाँ, confirm कर दो।"]


def speak(text: str, language: str) -> np.ndarray:
    """The line as 16 kHz mono int16 samples, via Bulbul (cached)."""
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / f"{hashlib.sha1(f'{language}|{text}'.encode()).hexdigest()[:16]}.wav"
    if not path.exists():
        with httpx.Client(timeout=60) as client:
            r = _post(client, "https://api.sarvam.ai/text-to-speech",
                      headers={"api-subscription-key": os.environ["SARVAM_API_KEY"]},
                      json={"text": text, "language_code": LANG_CODES[language], "model": "bulbul:v3",
                            "speech_sample_rate": RATE})
        path.write_bytes(base64.b64decode(r.json()["audios"][0]))
    with wave.open(str(path)) as w:
        assert w.getframerate() == RATE and w.getnchannels() == 1, path
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)


class ScriptedMic(MediaStreamTrack):
    """A microphone that is silent until told to say something."""
    kind = "audio"

    def __init__(self):
        super().__init__()
        self.queue = np.zeros(0, dtype=np.int16)
        self.samples = int(AUDIO_PTIME * RATE)
        self.pts = 0
        self.start = None

    def say(self, samples: np.ndarray) -> float:
        self.queue = np.concatenate([self.queue, samples, np.zeros(int(0.3 * RATE), dtype=np.int16)])
        return len(samples) / RATE

    async def recv(self) -> AudioFrame:
        if self.start is None:
            self.start = time.time()
        wait = self.start + self.pts / RATE - time.time()     # keep real-time pace
        if wait > 0:
            await asyncio.sleep(wait)
        chunk, self.queue = self.queue[:self.samples], self.queue[self.samples:]
        if len(chunk) < self.samples:
            chunk = np.concatenate([chunk, np.zeros(self.samples - len(chunk), dtype=np.int16)])
        frame = AudioFrame.from_ndarray(chunk.reshape(1, -1), format="s16", layout="mono")
        frame.sample_rate, frame.pts, frame.time_base = RATE, self.pts, fractions.Fraction(1, RATE)
        self.pts += self.samples
        return frame


async def run(server: str, retailer_id: str, language: str, responder, out: Path,
              speak_rate_chars_s: float, timeout_s: float,
              language_mode: str | None = None) -> tuple[list[dict], str]:
    """Play one call. Returns (events, who ended it: agent | retailer | turn_limit | timeout)."""
    mic = ScriptedMic()
    pc = RTCPeerConnection()
    pc.addTrack(mic)
    recorder = MediaRecorder(str(out / "agent.wav"))
    events: list[dict] = []
    got: asyncio.Queue = asyncio.Queue()
    t0 = time.time()

    @pc.on("track")
    def on_track(track):
        if track.kind == "audio":
            recorder.addTrack(track)

    channel = pc.createDataChannel("events")

    @channel.on("message")
    def on_message(message):
        try:
            e = json.loads(message)
        except ValueError:
            return
        if e.get("type") in ("connected", "heard", "filler", "turn", "ended", "refused", "language"):
            e["_t"] = round(time.time() - t0, 2)
            events.append(e)
            got.put_nowait(e)

    await pc.setLocalDescription(await pc.createOffer())
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post(f"{server}/api/offer", json={
            "sdp": pc.localDescription.sdp, "type": pc.localDescription.type,
            "request_data": {"retailer_id": retailer_id, "language_mode": language_mode}})
    await pc.setRemoteDescription(RTCSessionDescription(**{k: r.json()[k] for k in ("sdp", "type")}))
    await recorder.start()
    t0 = time.time()
    await asyncio.sleep(1.5)                       # let the line settle
    ended_by = "turn_limit"
    try:
        said = await asyncio.to_thread(responder.first)
        for _ in range(MAX_RETAILER_TURNS):
            if said is None:
                ended_by = "retailer"
                break
            speech_lang = "English" if detect_english(said) else language
            samples = await asyncio.to_thread(speak, said, speech_lang)
            seconds = mic.say(samples)
            events.append({"type": "said", "text": said, "_t": round(time.time() - t0, 2), "seconds": round(seconds, 2)})
            while True:                            # the agent's reply to this line
                e = await asyncio.wait_for(got.get(), timeout=timeout_s)
                if e["type"] in ("turn", "ended", "refused"):
                    break
            if e["type"] in ("ended", "refused"):
                ended_by = "agent"
                break
            await asyncio.sleep(1.0 + len(e.get("reply") or "") / speak_rate_chars_s)   # let it be spoken
            if any(x["type"] == "ended" for x in events):
                ended_by = "agent"
                break
            said = await asyncio.to_thread(responder.reply, e.get("reply") or "")
        await asyncio.sleep(3)                     # let the goodbye play
    except asyncio.TimeoutError:
        ended_by = "timeout"
    finally:
        await recorder.stop()
        await pc.close()
    return events, ended_by


def voice_outcome(events: list[dict], ended_by: str) -> dict:
    """The Phase 3 outcome record, built from what the voice call reported."""
    transcript, snapshots, last = [], [], {}
    for e in events:
        if e["type"] == "heard":
            transcript.append({"who": "retailer", "text": e["text"]})
        elif e["type"] in ("turn",):
            transcript.append({"who": "agent", "text": e["reply"], "tools": e["tools"]})
            snapshots.append({l["sku"]: l["qty"] for l in e["order"]["lines"]})
            last = e
        elif e["type"] == "ended":
            last = {**last, **e}
    order = last.get("order") or {"lines": [], "status": "DRAFT"}
    return {"transcript": transcript, "snapshots": snapshots,
            "ended_by": "agent" if ended_by == "agent" else ended_by,
            "error": "no reply in time" if ended_by == "timeout" else None,
            "final_lines": {l["sku"]: l["qty"] for l in order["lines"]}, "status": order["status"],
            "saved_orders": last.get("saved_orders", 0), "events": last.get("events", []),
            "identity_verified": last.get("identity_verified", False), "cross_sell_offered": None,
            "call_language": last.get("call_language")}


def transcript(events: list[dict], title: str = "Voice call") -> str:
    out = [f"# {title}", ""]
    for e in events:
        t = f"`{e['_t']:>6.1f}s`"
        if e["type"] == "said":
            out.append(f"{t} **Retailer said** ({e['seconds']} s of audio): {e['text']}  ")
        elif e["type"] == "heard":
            out.append(f"{t} *speech-to-text heard:* {e['text']}  ")
        elif e["type"] == "filler":
            out.append(f"{t} *filler:* {e['text']}  ")
        elif e["type"] == "turn":
            for tool in e["tools"]:
                out.append(f"{t} > `{tool['name']}` {json.dumps(tool['args'], ensure_ascii=False)} → **{tool['code']}**  ")
            u = e.get("usage") or {}
            out.append(f"{t} **Agent** ({e['model_s']} s model, {e['wall_s']} s turn, out {u.get('output')} "
                       f"tokens, reasoning {u.get('reasoning')}): {e['reply']}  ")
        elif e["type"] == "language":
            out.append(f"{t} *language:* " + (f"voice → {e['voice']}" if e.get("voice") else f"speech-to-text → {e['stt']}") + "  ")
        elif e["type"] in ("connected", "ended", "refused", "timeout"):
            out.append(f"{t} *{e['type']}* {json.dumps({k: v for k, v in e.items() if k not in ('type', '_t')}, ensure_ascii=False)}  ")
        out.append("")
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--server", default="http://localhost:7860")
    ap.add_argument("--scenario", help="comma-separated Phase 3 scenario ids (e.g. CS04,S5)")
    ap.add_argument("--language", default="Hindi", help="scenario language (its retailer is used)")
    ap.add_argument("--retailer", default="R003", help="for --lines")
    ap.add_argument("--lines", nargs="+", default=HINDI_ORDER_CALL, help="fixed retailer lines, if no --scenario")
    ap.add_argument("--sim-model", default=SIM_MODEL)
    ap.add_argument("--timeout", type=float, default=45, help="seconds to wait for each reply")
    ap.add_argument("--speak-rate", type=float, default=14.0,
                    help="characters per second the agent's voice speaks, to wait for a reply to finish")
    args = ap.parse_args()
    from dotenv import load_dotenv
    load_dotenv()
    run_dir = RESULTS / f"voice-{datetime.now():%Y%m%d-%H%M%S}"
    store = get_store()
    if args.scenario:
        wanted = args.scenario.split(",")
        jobs = [s for s in all_scenarios(store, [args.language]) + language_scenarios(store) if s.id in wanted]
    else:
        jobs = [None]
    summary = [f"# Voice calls {run_dir.name}", "",
               "| Call | Pass | Failed checks | Retailer stops → agent's reply ready (median) | Speech-to-text character error |",
               "|---|---|---|---|---|"]
    for sc in jobs:
        out = run_dir / (f"{sc.id}_{sc.language}" if sc else "fixed-lines")
        out.mkdir(parents=True, exist_ok=True)
        if sc:
            r = store.retailer(sc.retailer_id)
            responder = LLMRetailer(args.sim_model, who="the owner", shop=r.name, city=r.city,
                                    language=sc.language, goal=sc.goal, identity=sc.identity)
            retailer_id, language = sc.retailer_id, sc.language
        else:
            responder, retailer_id, language = ScriptedRetailer(args.lines), args.retailer, args.language
        events, ended_by = asyncio.run(run(args.server, retailer_id, language, responder, out,
                                           args.speak_rate, args.timeout, sc.session_language if sc else None))
        with open(out / "events.jsonl", "w", encoding="utf-8") as fh:
            for e in events:
                fh.write(json.dumps(e, ensure_ascii=False, default=str) + "\n")
        title = f"{sc.id} {sc.name} · {sc.language} (voice)" if sc else "Voice call (fixed lines)"
        text = transcript(events, title)
        gaps = response_gaps(events)
        gap = f"{sorted(gaps)[len(gaps) // 2]:.1f} s" if gaps else "-"
        pairs = said_vs_heard(events)
        cer = f"{sum(c for *_, c in pairs) / len(pairs):.0%}" if pairs else "-"
        text_pairs = "\n".join(f"- said: {a}\n  heard: {b or '(nothing)'}  (error {c:.0%})" for a, b, c in pairs)
        if sc:
            score = score_call(store, sc, voice_outcome(events, ended_by))
            bad = "; ".join(f"{k}: {v['detail']}" if v["detail"] else k for k, v in score["checks"].items() if not v["ok"])
            text = (f"**{'PASS' if score['pass'] else 'FAIL'}** {bad}\n\n") + text
            summary.append(f"| {sc.id} {sc.name} ({sc.language}) | {'PASS' if score['pass'] else 'FAIL'} | {bad or '-'} | {gap} | {cer} |")
            print(f"{sc.id} {sc.language}: {'PASS' if score['pass'] else 'FAIL'} {bad}  (gap {gap}, STT error {cer})")
        else:
            summary.append(f"| fixed lines | - | - | {gap} | {cer} |")
        text += "\n\n## Said vs heard\n\n" + text_pairs
        (out / "transcript.md").write_text(text, encoding="utf-8")
    (run_dir / "summary.md").write_text("\n".join(summary), encoding="utf-8")
    print("\n".join(summary))
    print(f"\nrecordings and logs: {run_dir}")


def said_vs_heard(events: list[dict]) -> list[tuple[str, str, float]]:
    """Each retailer line next to what speech-to-text heard for it, with the character error rate."""
    pairs, current = [], None
    for e in events:
        if e["type"] == "said":
            if current:
                pairs.append(current)
            current = [e["text"], ""]
        elif e["type"] == "heard" and current is not None:
            current[1] = (current[1] + " " + e["text"]).strip()
    if current:
        pairs.append(current)
    return [(said, heard, error_rates(said, heard)[0]) for said, heard in pairs]


def response_gaps(events: list[dict]) -> list[float]:
    """Seconds from the end of each retailer line to the agent's reply text being ready. The voice
    starts about 0.3 s later (Bulbul's first audio), measured in the first test call."""
    gaps, pending = [], None
    for e in events:
        if e["type"] == "said":
            pending = e["_t"] + e["seconds"]
        elif e["type"] == "turn" and pending is not None:
            gaps.append(round(e["_t"] - pending, 2))
            pending = None
    return gaps


if __name__ == "__main__":
    main()
