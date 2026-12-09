# Voice (Phase 4)

The agent now takes calls by voice in the browser. Speech goes in and speech comes out, and
**the agent in the middle is unchanged from Phase 3**: the same conversation loop, tools and
checks. Voice adds listening, speaking and timing around it.

## How a call flows

```
browser mic ──WebRTC──▶ Silero voice detection ──▶ Saaras v4 speech-to-text
                         (is the retailer talking?)   (code-mix mode, told the retailer's language,
                                                       our product names as hints)
        ◀──WebRTC── Bulbul v3 voice ◀── our agent (Conversation + tools, as in Phase 3)
                    (retailer's language)   + "ek second ji…" if it takes over 1.2 s
```

- **Plumbing:** [Pipecat](https://github.com/pipecat-ai/pipecat) 1.18, an open-source voice-agent
  framework. It handles the browser connection, voice detection, deciding when the retailer has
  finished, speech-to-text and text-to-speech streaming, and interruptions.
- **Our code:**
  - [agent/voice/brain.py](../agent/voice/brain.py) hands each finished retailer turn to our
    agent and sends the reply to the voice.
  - [agent/voice/server.py](../agent/voice/server.py) builds one pipeline per call.
  - [web/call.html](../web/call.html) is the call page.
- **End of the retailer's turn:** 0.6 s of silence (`--end-silence`), lowered from 0.8 s (see
  "Response time" below). [ASSUMPTION] Shopkeepers pause mid-sentence more than the synthetic
  voice does, so watch for cut-offs on real calls. Pipecat's default turn detector needs
  extra machine-learning packages and was trained mostly on English, so we don't use it yet.
- **Recognition hints:** Saaras v4 accepts up to 50 key terms. We pass our brand and product
  names, aimed at errors like "Parachute 500 ml" heard as "Iron 1000 ml" in Phase 2.
- **Chat model:** `sarvam-105b-conversations` by default. Phase 3 found it about 4× faster, and the
  tools now catch its riskiest mistakes. `--model sarvam-105b` switches.
- **Voice:** Bulbul v3, voice "shubh" (`--speaker`). [ASSUMPTION] Any of its voices would do;
  pick one with the business. Bulbul v4-flash is faster but uses a different set of voices; not
  tried yet.

## Try it

```bash
.venv/bin/pip install -e '.[dev,llm,voice]'
.venv/bin/python -m agent.voice.server          # open http://localhost:7860, pick a shop, press Call
```

You are the retailer: allow the microphone and say hello. The page shows what speech-to-text
heard, every tool call, the order as it builds, and the time each reply took. Nothing is saved
unless you start the server with `--save`.

## Automated voice tests

[evals/voice_smoke.py](../evals/voice_smoke.py) joins a call the way the browser does, but the
"retailer" is the Phase 3 simulated shopkeeper, and each of its lines is **spoken by Bulbul as
real audio**. The call is then scored with the same checks as Phase 3, using what the agent
actually heard through speech-to-text. The agent's voice is saved as `agent.wav` with the
transcript.

```bash
.venv/bin/python -m agent.voice.server --port 7860 &
.venv/bin/python -m evals.voice_smoke --scenario CS04,S1,S5
```

## First results (2026-12-09, Hindi, R003, conversations model)

| Call | Result | Retailer stops → agent's reply ready (median) |
|---|---|---|
| Fixed lines: hello → identity → 10 Parachute → that's all → confirm | ran end to end (see below) | 1.6–2.1 s until the voice starts |
| CS04 quantity 10 → 15 | **PASS** | 1.8 s |
| S1 switch to English | **PASS** | 1.7 s |
| S5 "10 boxes" | **PASS** | 1.7 s |

**Where the time goes** (fixed-lines call; from the retailer stopping to the agent's voice starting):

| Step | Time |
|---|---|
| Waiting for 0.8 s of silence to be sure the retailer has finished | 0.8 s |
| Saaras delivering the final text | about 0.2–0.5 s |
| The agent (conversations model + tools) | 0.4–0.8 s |
| Bulbul's first audio | about 0.26 s |
| **Total** | **1.6–2.1 s** (target about 1.5 s) |

With `sarvam-105b` the agent's step would be about 2.3 s instead of 0.6 s, so about 3.5 s in
total. The silence wait is the biggest single piece and the easiest to tune.

**What voice showed that text couldn't:**
- **Speech-to-text slips on mixed-language lines.** "मैं owner हूँ। can we talk in English? I need
  12 bottles…" was heard as "मैं उन्हें हूँ… Any 12 bottles…". "Friends Provisions" was heard
  once as "Friends Project". The agent still did the right thing both times, but these are the
  errors real calls will bring.
- **Single-language lines were transcribed accurately**, including quantities ("10 की जगह 15 कर
  दो", "120 pieces"). Speech-to-text answered about 0.3 s after audio arrived.
- **A fixed-line caller is a poor test.** In the first call, the scripted "हाँ, confirm कर दो"
  ("yes, confirm it") landed right after the agent offered Set Wet, so the agent rightly took it
  as a yes to the gel. Hence the simulated retailer, which answers what was actually asked.
- **The "10 boxes" logic works but is clumsy by voice.** The agent asked "10 boxes or 10
  pieces?" twice before working out 120. It also said "adding it now" before the retailer had
  agreed. The order was still right: 120 went in only after the retailer said "120 सही है".
- The filler never played: no turn of the conversations model took over 1.2 s.

## Other languages by voice (2026-12-09, conversations model)

The same automated voice test, with the simulated retailer speaking Tamil, Bengali or Marathi
through Bulbul, against that language's shop (R011 Coimbatore, R017 Kolkata, R009 Nagpur).

| Scenario | Tamil | Bengali | Marathi |
|---|---|---|---|
| CS04 quantity 10 → 15 | PASS | PASS | PASS |
| S5 "10 boxes" | PASS | PASS | PASS |
| S1 switch to English | PASS | PASS | FAIL, then PASS after the fix |
| Retailer stops → agent's reply ready (median) | 1.8–1.9 s | 1.6–1.8 s | 1.6–1.7 s |
| Speech-to-text character error (said vs heard) | 3–10% | 6–17% | 0–9% |

**Findings:**
- **Speech-to-text was accurate in all three.** Numbers and units were right every time ("10 নয়,
  15", "12 bottles", "10 box"). The worst line was Bengali "owner বলছি", heard once as
  "**Parachute** বলছি". That is probably our product-name hints pulling an unclear word
  towards a brand. It was harmless here, but a product nobody said can enter a transcript;
  the read-back is the safety net.
- **The conversations model didn't switch to English when the request came inside a Marathi
  sentence** ("मी … मालक बोलतोय. can we talk in English? I need 12 bottles…"), and kept answering
  in Marathi even after the retailer spoke only English. Two fixes:
  1. A line that names English and has English words in it now counts as a switch, in any
     script. "English नहीं आती" ("I don't know English") does not.
  2. If the call is in English and the agent's reply isn't, the agent is asked once to say it
     again in English (about 0.5 s extra, only on those turns).

  After the fixes, the English-switch scenarios passed 12/12 in text mode (Marathi, Tamil,
  Bengali × CS05 and S1 × 2), and S1 passed by voice in Marathi.
- Response time doesn't depend on the language.
- Recordings for a native speaker to listen to: `evals/results/voice-20261209-0908…`,
  `…-0912…`, `…-0917…` (`agent.wav` in each call's folder).

## Finishing Phase 4 (2026-12-09)

**Response time.** With the silence wait at 0.6 s instead of 0.8 s, the time from the retailer
stopping to the agent's reply being ready fell from 1.7–1.8 s to **1.2–1.4 s** (Hindi CS04 and
S5 by voice; both passed). That is under the ~1.5 s target. No retailer line was split in two
and no reply was cut off. The test voice is Bulbul's, though, and real shopkeepers pause more.
If they get cut off, raise it (`--end-silence 0.8`). A cut-off isn't harmful: the agent re-answers
once they finish, as in the second live call. Bulbul's first audio already arrives in about
0.26 s, so a faster voice model would gain little. Bulbul v4-flash, which uses a different set
of voices, was not tried.

**The agent speaks first if the retailer is silent.** If nobody has said anything 4 s after the
call connects, the agent greets them and asks whether it has the right shop. That nudge doesn't
count as something the retailer said. It fired in the latest voice tests (the simulated retailer
takes about 6 s to "pick up") and the calls carried on normally.

**Do-not-call safeguard in code.** If the retailer said something like "don't call again" (in
any of the nine languages or English) and the agent tries to end the call without recording a
do-not-call, the tool refuses once and makes the agent ask whether the calls should stop
altogether. A "yes" is then recorded straight away. "Callback मत करना" doesn't trigger it, and
"कल call मत करना" only gets the question. This closes the CS16 gap, where the agent said "you
won't get calls" and ended as "no order". [ASSUMPTION] The phrase list is ours; review it with
native speakers.

**Interruptions.** In the second live call the retailer added an item while the agent was still
answering. Pipecat stopped that reply and the agent answered both parts together; the item added
in the interrupted turn stayed in the order. Interrupted turns are now logged and shown as "not
spoken". Talking over the agent's voice mid-sentence is handled by Pipecat (it stops speaking)
but has not been tested deliberately.

## Not done in Phase 4 (left for later)

- **Voice in Gujarati, Telugu, Kannada, Malayalam and Odia.** Tested in text (Phase 3), not by
  voice.
- **A real phone line** (8 kHz audio, noise, a real network). That is Phase 6 future work; the same
  Pipecat runner supports Exotel and Plivo.
- **Native-speaker listening** to the recordings, and a native-speaker review of all non-Hindi
  wording.
- **Product-name hints can put a product nobody said into the transcript** (seen once in
  Bengali). The read-back is the safety net; watch on real calls.

**Cost:** a voice call costs about ₹2–3 [ASSUMPTION, from token and character counts at Sarvam's
listed prices]: speech-to-text for the call, Bulbul for the agent's replies and the simulated
retailer's lines, and the chat models.
