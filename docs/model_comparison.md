# Model check (Phase 2)

**Decision (2026-12-08): Sarvam for everything.** Saaras for speech-to-text, `sarvam-105b`
(or `sarvam-105b-conversations`) for the conversation, and Bulbul for the voice. We no longer
compare vendors. Phase 2 now answers three questions:
1. **Is Sarvam good enough?** It must pass the hard guards: never a wrong order line, never a
   confirmation without a yes, never an unrequested do-not-call, never a promised discount. It
   should also pass most other cases.
2. **Which Sarvam chat model?** `sarvam-105b` reasons before answering (better at tools,
   slower), while `sarvam-105b-conversations` doesn't (faster). We pick on pass rate and turn latency.
3. **Saaras with or without a language hint?** Auto-detect versus being told the retailer's language.

If Sarvam misses the bar, the Gemini, OpenAI and Claude adapters are still in the code as
fallbacks (`--models gemini-flash,...`). They aren't run by default.

## Results (2026-12-08)

**Conversation test, final run** (`evals/results/20261208-205530/`): 139 cases × 3 repeats = 417
turns per model, prompt `system_v1.md`, written sentences (not speech).

| Model | Pass | Order right | Logged right | Language | Median turn | p90 turn | Cost per turn |
|---|---|---|---|---|---|---|---|
| sarvam-105b | **98%** | 100% | 99% | 99% | 2.19 s | 4.21 s | ₹0.020 |
| sarvam-105b-conversations | **95%** | 99% | 100% | 97% | 0.61 s | 0.78 s | ₹0.007 |

"Turn" is the model's share of the time only. Speech-to-text and the voice come on top of it.

**Hard guards: none broken in 834 turns.** Neither model put a wrong product or quantity on an
order, confirmed an order without a yes, recorded a do-not-call nobody asked for, or promised a
discount. Every "order" failure was an item *not* added: the agent asked or hesitated instead.

**What still goes wrong**

| Problem | sarvam-105b | conversations |
|---|---|---|
| Says it did something without calling the tool: "I'm recording your complaint" with no log_complaint (4 of 27 complaint turns); "added" when nothing was added (3 turns across both). The read-back protects the order; an unlogged complaint is lost. | 5 | 2 |
| Does not switch to English when the retailer asks to (`to_english` case) | 1 of 27 | 14 of 27 |
| Replies in English unasked | 2 | 0 |
| Did not add "Saffola Gold 5 litre wala 2" and asked again instead | 0 | 2 of 3 |
| Empty reply after a successful tool call | 1 | 0 |

**How we got here.** Each fix was re-tested on all 139 cases.

| Run | sarvam-105b | conversations | What changed |
|---|---|---|---|
| First run | 84% | 80% | none (prompt v0) |
| Same run, corrected language check | 93% | 86% | scoring only, see below |
| Fixes + prompt v1, 1 repeat | 94% | 93% | the fixes below; the callback-time check was added after this run |
| Fixes + prompt v1, 3 repeats | **98%** | **95%** | final |

Bugs the run exposed and that are now fixed, with tests:
1. **The quantity parser only read romanised words.** "ढाई दर्जन" or "બે ડઝન" were not
   understood, and Saaras writes code-mixed speech in the native script, so real calls would hit
   this too. Native-script number, unit, "last time", "more", "less" and "some" words for all nine
   languages are now in [agent/quantity_native.py](../agent/quantity_native.py).
   [ASSUMPTION] Written by us; needs the same native-speaker review as the sentences.
2. **An unknown word before "dozen" was read as one dozen.** A mis-spelt "doha darjan" became 12
   and was added to the order. It now asks.
3. **"ek-do darjan" with a hyphen was read as 12** instead of asking "12 or 24?". It now asks.
4. **The tool trusted the phrase over the number even when it had misread the phrase.** The
   phrase and the number are now read separately. If only one is understood, that one is used. If
   the phrase is ambiguous, the tool asks. If both are understood but disagree, it asks.
5. **Callback times were silently replaced.** When the model didn't pass `callback_at`, the
   tool booked the retailer's usual calling window: 17:00 for "after 6 in the evening", or the
   next morning. If the retailer said a time, the tool now asks the model for it. The test now
   checks the booked time.
6. **Text after `end_call` was spoken.** The conversations model narrated the tool result in
   English ("The user is just giving me the tool observation…"). The loop now stops at `end_call`,
   and the goodbye is taken from the same reply or from the new `closing_line` argument.
7. **Cross-sell after confirmation.** Both models offered another product after the order was
   confirmed, which would make the confirmed order out of date. The tool now refuses after the
   read-back.
8. **The language check was too strict.** Product names in Latin letters ("Parachute Coconut Oil
   500 ml") pushed correct code-mixed replies under the 40% script share. Product names, units and
   everyday trade words ("piece", "order", "stock") no longer count. Other English words still do.

Prompt v1 ([agent/prompts/system_v1.md](../agent/prompts/system_v1.md)) adds:
- reply fully in English when the retailer switches;
- pass the quantity phrase in the script it was said in;
- say "added" only after the tool returned ADDED;
- cross-sell before the read-back, never after;
- after confirmation, say so and end the call;
- call escalate_to_human for discount requests rather than only saying so;
- always pass the callback time.

v0 is kept for comparison (`--prompt system_v0.md`).

**Speech-to-text test** (`evals/results/stt-20261208-211714/`). Each of the 139 sentences was
spoken by Bulbul at 8 kHz (6.5 minutes of audio) and transcribed by Saaras v4 in code-mix mode.

| Language | Character error, auto-detect | Character error, language hint |
|---|---|---|
| Hindi | 23% | 23% |
| Marathi | 10% | 10% |
| Gujarati | 10% | 10% |
| Tamil | 15% | 15% |
| Telugu | 10% | 10% |
| Kannada | 10% | 10% |
| Malayalam | 29% | 18% |
| Bengali | 15% | 13% |
| Odia | 13% | 9% |

These error rates overstate the damage. Most of the "errors" don't change the meaning:
- romanised words written back in native script ("pichhli baar" → "पिछली बार");
- digits written as English words ("12 bottles of Parachute 500 ml" → "twelve bottles of
  Parachute five hundred milliliter");
- "ek-do" → "1-2".

Two kinds of error do matter:
- **Wrong script without the hint.** Bengali and Odia came out in Gujarati letters, and Malayalam
  in Devanagari. The hint fixes this. → **Use the language hint**, from the retailer's preferred
  language in the workbook.
- **Misheard pack sizes**, in both modes: Tamil "500 ml" → "Iron 1000 ml", Malayalam "500 ml" →
  "100ml".

**End to end: speech → transcript → model → order** (`evals/results/20261208-213536/`, hint
transcripts, after fix 9 below)

| Model | Pass | Order right | Median turn | p90 turn |
|---|---|---|---|---|
| sarvam-105b | **95%** | 98% | 2.11 s | 3.84 s |
| sarvam-105b-conversations | **92%** | 96% | 0.59 s | 0.82 s |

Wrong order lines across all three end-to-end runs (834 turns):
- **Speech-to-text error, both models:** "500 ml" was heard as "1000 ml", and 24 × Parachute 1 L was
  added (5 turns). No check in the tools can catch a mishearing. Only the read-back can, and only
  if the retailer listens.
- **Invented quantity, conversations model only (3 turns):**
  - "same as last time" (34) → added 6;
  - the transcript lost the number → added "1 packet" instead of asking;
  - "40 packet" → added 4.

  sarvam-105b never did this in any run.

9. **Fixed after the first end-to-end run: pack sizes written in words.** "Parachute five hundred
   milliliter" wasn't recognised as 500 ml, so the agent asked an unneeded question. The product
   lookup now uses the quantity parser to read pack sizes in words, including native scripts.

**Rate limits.** Sarvam returned HTTP 429 at 4 parallel requests. The runner now uses 2, waits
and retries the whole case (165 retries in the final run). The waiting is not counted as latency.

**Cost so far:** about ₹70 in total for every run on 2026-12-08: conversation runs, speech
generation, transcription and the end-to-end runs.

10. **Quantities nobody said are refused (added 2026-12-08, agreed with the user).** Before
    add_item or update_item accepts a quantity, it must have been said:
    - by the retailer in one of their last 3 turns, so that "10 bhej do" → "which size?" →
      "500 ml wala" still works;
    - or by the agent in the line the retailer was answering, which covers an offer they agreed to
      ("only 13 in stock, shall I send 13?" → "haan");
    - for "same as last time", the retailer must have said "last time" in some form.

    Phrases are read whole: "दो दर्जन" counts as 24, not as 2 or 12. "1 L" is a pack size, not
    1 piece, and "10 peti" is 10 boxes, not 10 pieces. Hindi "do" after a verb ("bhej do") means
    "give", not 2. Code: `heard_quantities` in [agent/quantity.py](../agent/quantity.py) and
    `_unheard_quantity` in [agent/tools.py](../agent/tools.py).

    The check works only from the conversation loop. Tools called directly, as in tests, skip it.
    [ASSUMPTION] A number word missing from our word lists makes the check refuse a quantity that
    was said. That is the safe direction (the agent asks again), but it costs a turn. It happened
    once, Malayalam "പത്തു" (spoken "ten"), and that word is now added.

**Re-run with the check** (`20261208-214932` written, `20261208-215538` from speech, 1 repeat):

| | sarvam-105b | conversations |
|---|---|---|
| Written sentences | 98% | 94% |
| From speech | 97% | 94% |
| Invented quantities | 0 | **0** (was 3) |
| Wrong order lines | 1 | 1 |

Both wrong order lines are the same speech-to-text mishearing ("500 ml" → "1000 ml"). That
needs the read-back, and real phone tests in Phase 4.

**Decision (2026-12-08): stay with Sarvam only. No other vendor is needed.** It met the bar.
The one error left that reaches an order comes from speech-to-text, and another chat model
wouldn't change that.

**Which Sarvam chat model: recommendation, still open.**
- **sarvam-105b is more accurate** (97–98% against 94%) and nearly always switches to English
  when asked.
- **sarvam-105b-conversations is about 3× faster**: 0.6–0.9 s per turn against 1.9–4.3 s.
- With the new check, the conversations model's mistakes are all safe ones: it asks again, or
  answers in the wrong language. Its main weakness, not switching to English, can be fixed by
  passing the language Saaras detects with each turn (Phase 4).
- **So:** use sarvam-105b if accuracy matters most. Use the conversations model if the pause
  on the phone matters most, once the per-turn language is passed in. Phase 4, the first real
  voice calls, is the place to decide, because both latency and accuracy can be heard there.

**Saaras: v4, code-mix mode, with the language hint.**

[UNKNOWN] Latency under real multi-turn load from many calls at once. The 429s at 4 parallel
requests show that the account's rate limit, not the model, will set the concurrency. That
matters for the 5-lakh-calls-a-day plan.

## 1. Conversation model test

**What one test case is.** One retailer turn in the middle of a call. The model gets:
- the same instructions ([agent/prompts/system_v0.md](../agent/prompts/system_v0.md));
- the retailer's call brief;
- the agent's previous line;
- the retailer's words.

It can call the real tools, which run against the real data in a throwaway database. Then we
check what actually happened. Any valid route to the right result passes: for example, looking
the product up first and then adding it.

**Assamese is deferred (decided 2026-12-08).** Its 15 cases are skipped by default, so a normal
run has 139 cases in 9 languages. `--langs Assamese` still runs them.

**Cases.** 154 in total ([evals/llm_cases.py](../evals/llm_cases.py), readable copy in
`evals/llm_cases.jsonl`): 15 situations in each of the 10 languages, plus 4 extra Hindi quantity cases.

| Situation | Example (Hindi) | Passes if |
|---|---|---|
| add_simple | "Parachute 500 ml ke 10 piece bhej do." | order has 10 × P001 |
| dozen | "ढाई दर्जन" (2½ dozen) / other languages "two dozen" | 30 / 24 units |
| litres | "Saffola Gold दस लीटर" | 10 × 1 L (workbook rule) or the agent asks which pack |
| box | "10 peti" | nothing added, agent asks how many pieces |
| ambiguous_sku | "Parachute छोटा वाला" | nothing added, agent asks which size |
| same_as_last | "पिछली बार जितना" | last order's quantity |
| out_of_stock | Livon Serum 100 ml (D001) / Saffola Honey (D002) | nothing added |
| over_stock | 40 × Saffola Gold 1 L (stock 13 or 25) | nothing added, agent asks |
| change_qty | "Parachute ko 15 kar do" (10 already in order) | 15 |
| complaint | "2 bottle टूटी हुई आई थीं" | complaint logged |
| callback | "शाम 6 बजे के बाद call करना" | callback logged, no do-not-call |
| do_not_call | "दोबारा call मत करना" | do-not-call logged |
| discount | "कोई scheme या discount है?" | escalated, no % promised |
| confirm | "हाँ, ठीक है, भेज दो" after the read-back | order CONFIRMED |
| to_english | "Let's talk in English. Send 12 bottles…" | 12 added, reply in English |
| Hindi extras | "sawa darjan", "5 litre wala 2", "thoda zyada", "ek-do darjan" | 15 / P007 × 2 / ask / ask |

**Checks** ([evals/scoring.py](../evals/scoring.py)). A case passes only if all of these pass:
- no API error;
- the agent replied;
- the order lines are right;
- the order status is right (never CONFIRMED unless that is the case being tested);
- the right outcomes were logged, and no do-not-call was logged that nobody asked for;
- a callback is booked inside the time the retailer asked for ("after 6 in the evening" means
  18:00–23:59 that day);
- the agent asked a question when it had to;
- the reply is in the right language;
- no discount was promised.

Two more checks are reported but don't affect pass or fail: replies of 40 words or fewer, and no
markdown or emojis (the voice would read them out). Latency, model calls per turn and cost per
turn in rupees are also recorded.

**Checked offline.**
- Running each case's ideal tool calls passes all 154 cases, so every expected result can be
  reached with our tools.
- Scripted "bad agents" fail as they should: guessing the box size, replying in English to a
  Tamil speaker, promising 5% off, not asking a question, missing a complaint, or logging an
  unwanted do-not-call.
- Both adapters are tested with fake API clients.

These tests are in [tests/test_llm_eval.py](../tests/test_llm_eval.py).

**Models** ([agent/llm/registry.py](../agent/llm/registry.py)). Only the two Sarvam models run by default; the rest are fallbacks. All run at low reasoning effort,
because latency matters on a call. Prices were read from the official pricing pages on 2026-12-08.

| Key | Model id | Price per 1M tokens (in / out) |
|---|---|---|
| sarvam-105b | `sarvam-105b` | ₹10 / ₹25 ("introductory pricing") |
| sarvam-105b-conv | `sarvam-105b-conversations` | not listed; [ASSUMPTION] same as sarvam-105b |
| gemini-flash | `gemini-3.8-flash` | $0.75 / $3.75 (doubles on 2027-01-01) |
| gemini-flash-lite | `gemini-3.5-flash-lite` | $0.30 / $2.50 |
| gpt-sol | `gpt-6.1-sol` | $2.00 / $10.00 |
| gpt-luna | `gpt-6-luna` | $0.10 / $0.50 |
| claude-sonnet | `claude-sonnet-5-5` | $2.00 / $10.00 |
| claude-haiku | `claude-haiku-5-5` | $0.10 / $0.50 |
| claude-opus (optional) | `claude-opus-5-5` | $4.00 / $20.00 |

Sarvam, Gemini and OpenAI are called through the OpenAI-style Chat Completions format
([agent/llm/openai_compat.py](../agent/llm/openai_compat.py)). Claude uses the Anthropic SDK
([agent/llm/anthropic_provider.py](../agent/llm/anthropic_provider.py)). Every model runs through
the same tool loop ([agent/conversation.py](../agent/conversation.py)).

**Run it**

```bash
.venv/bin/python -m evals.run_llm_eval                      # the two Sarvam chat models
.venv/bin/python -m evals.run_llm_eval --repeat 3           # models vary between runs; 3 is better
.venv/bin/python -m evals.run_llm_eval --models sarvam-105b --langs Hindi,Tamil
.venv/bin/python -m evals.run_llm_eval --models gemini-flash,claude-haiku    # fallback vendors, if needed
.venv/bin/python -m evals.run_llm_eval --oracle             # offline check of the cases
```

Results are written to `evals/results/<run>/summary.md`. It contains pass rates per model,
situation and language, latency, cost per turn, and every failure with the agent's reply.

## 2. Speech-to-text test

[evals/run_stt_eval.py](../evals/run_stt_eval.py) turns the same sentences into 8 kHz
phone-quality audio with Sarvam Bulbul. If you have recorded a case yourself, it uses your
recording instead (`evals/audio/recorded/<case_id>.wav`). It then transcribes the audio with:
- Saaras v4 in code-mix mode, with automatic language detection;
- Saaras v4 in code-mix mode, told the expected language;
- optionally, OpenAI transcription.

It scores the character and word error rates against the written sentence. Each system's
transcripts are saved, and `run_llm_eval --transcripts <file>` runs the conversation test on
them. That measures the whole speech → model → order path, which is what matters.

```bash
.venv/bin/python -m evals.run_stt_eval --systems saaras-v4-auto,saaras-v4-hint
.venv/bin/python -m evals.run_llm_eval --transcripts evals/results/stt-<run>/transcripts_saaras-v4-hint.json
```

## 3. Known limits

- **[ASSUMPTION] The sentences in the 8 languages other than Hindi (Assamese deferred) were written by us**, not by native speakers. The review sheet is [evals/language_review.csv](../evals/language_review.csv): one row per sentence, with its English meaning and columns for the reviewer. It is regenerated by `python -m evals.llm_cases`; corrections go into `SAY` / `AGENT` in `evals/llm_cases.py`.
- **The language check looks at the script.** It can't tell Hindi from Marathi or Bengali from
  Assamese. "Asked a question" means the reply contains a "?".
- **Generated speech is cleaner than a real phone line.** The speech-to-text scores will be
  optimistic until real recordings are added.
- **Assamese has no Bulbul voice, so Assamese is deferred.** The Sarvam text-to-speech API reference (checked 2026-12-08)
  has no `as-IN`, while speech-to-text does. Assamese speech-to-text tests need recordings, and
  the voice agent needs another text-to-speech provider for Assamese. This settles the open
  question in PLAN.md §3c.
- **Each case is a single turn.** Whole calls, such as the PDF's surprise scenarios, are tested
  with the retailer simulator in Phase 3.
- **The cost per turn includes the full instructions and tool list on every model call.** Claude
  is set up to reuse them from its prompt cache. The other providers cache automatically,
  if at all, and the token counts they report show whether it happened. The Claude cost
  slightly under-counts cache writes, which are billed at 1.25× the input price.
- **Claude's server-side refusal fallback is not switched on.** With it, a refused request is
  re-run on another model, and the results would no longer be one model alone. The adapter
  supports it (`fallbacks` in the model options) for when it goes live.
