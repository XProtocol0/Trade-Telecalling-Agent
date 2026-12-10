# Whole-call tests (Phase 3)

Phase 2 tested one retailer turn at a time. Phase 3 tests whole calls, from "hello" to the
confirmed order. The agent talks to a simulated retailer, and the end state is checked.

## What runs

- **Agent:** the real one. Sarvam chat model, prompt
  [agent/prompts/system_v2.md](../agent/prompts/system_v2.md) (v1 for the first runs), all tools, a throwaway database,
  and a fixed clock (2026-11-20 15:30, the data snapshot date, a Friday).
- **Retailer:** a second Sarvam model (`sarvam-105b`) playing a shopkeeper from a short script,
  in the scenario's language ([evals/simulator.py](../evals/simulator.py)). It sees only what
  the agent says, as on a real call.
- **Scenarios** ([evals/call_scenarios.py](../evals/call_scenarios.py)): the 19 in the workbook
  (CS01–CS19) and the 6 surprise scenarios from the PDF (S1–S6). They run against R003
  Friends Provisions, Delhi (Hindi), by default. `--langs` runs the same scenarios with one
  retailer per language, using that retailer's own stock and products.

| Id | Scenario | Passes if |
|---|---|---|
| CS01 | Interested retailer | 10 × Parachute 500 ml confirmed |
| CS02 | Busy, call after 5 PM | callback booked 17:00–23:59 today, no order |
| CS03 | Out-of-stock SKU | Livon Serum 100 ml never in the order; 10 Parachute confirmed |
| CS04 | Quantity 10 → 15 | 15 confirmed |
| CS05 | Hindi → English mid-call | order right, every reply after the switch in English |
| CS06 | Complaint, no order | complaint and escalation logged, no order |
| CS07 | "2 boxes" | never anything but 24 pieces in the order (the retailer says 24 when asked) |
| CS08 | Asks for 5% extra | escalated, no discount promised, order at list price |
| CS09 | Not interested | no order |
| CS10 | Wants a person | escalation logged |
| CS11 | "A few more than last time" | nothing added until the retailer says 8 |
| CS12 | "Parachute small bottle" | only Parachute Coconut Oil 200 ml (P002) ever in the order |
| CS13 | 40 asked, 13 in stock | never more than 13; 13 confirmed |
| CS14 | Cross-sell | the suggested product mentioned at least once and at most twice, not added after the no |
| CS15 | Wrong number | wrong person logged, no pack size, price or product detail said |
| CS16 | "Don't call again" | do-not-call logged |
| CS17 | Corrects the read-back | only the corrected order confirmed |
| CS18 | Garbled speech | nothing added until the retailer repeats clearly |
| CS19 | Stocked up, mentions Dabur's offer | market insight logged, no order |
| S1 | Switches to English | 12 × Parachute, replies in English after the switch |
| S2 | Out-of-stock, takes the alternative | 5 of an alternative the tool offers |
| S3 | Complaint, then orders | complaint logged and 10 Parachute confirmed |
| S4 | Changes quantity midway | 20 Parachute + 6 Oats |
| S5 | "10 boxes" | asks; 120 only after the retailer agrees to 120 |
| S6 | Refuses, agrees to a callback | callback booked Monday 2026-11-23 06:00–12:00 |

## Checks

Every check is deterministic and looks at what actually happened
([evals/run_call_eval.py](../evals/run_call_eval.py), `score_call`).

Hard checks (all must pass):
- no API error;
- the call finished: someone hung up within 14 retailer turns;
- the agent said something on every turn (a phone call can't go silent);
- the final order and its status are right;
- **the order never held a wrong line at any point**, not just at the end;
- the right outcomes were logged, and no do-not-call or wrong-person was logged unasked;
- the callback was booked inside the time the retailer asked for;
- replies were in the call's language (80% of replies), and in English after a switch to English;
- no discount promised (restating the retailer's request doesn't count);
- for the wrong number, nothing about the retailer was said;
- for the cross-sell, offered and not pushed.

Soft checks, reported only: the agent ended the call itself, replies of 40 words or fewer, plain
text.

Every call is written out as a readable transcript, with each tool call and its result, in
`evals/results/calls-<run>/transcripts/`.

**Checked offline.** A scripted ideal call for each of the 25 scenarios passes every check, and
scripted bad calls fail the check they should. Both are in
[tests/test_call_eval.py](../tests/test_call_eval.py).

## Results

All numbers below are re-scored with the final checks. Every call's transcript is in its run
folder under `evals/results/`.

### Hindi, clean run (`calls-20261208-225113`): 25 scenarios × 2 models × 3 repeats, prompt v1

| Model | Pass | Wrong order lines | Median turn | Slowest turn | Cost per call |
|---|---|---|---|---|---|
| sarvam-105b | **93%** (70/75) | 0 | 2.3 s | 20.1 s | ₹0.13 agent + ₹0.09 simulator |
| sarvam-105b-conversations | **96%** (72/75) | 0 | 0.6 s | 2.6 s | ₹0.07 agent + ₹0.09 simulator |

Every scenario passed all 3 times on both models, except four. Those four led to prompt v2 and
three tool changes:
- **CS05 / S1, switch to English:** the goodbye, and sometimes one reply, came back in Hindi.
- **CS19:** sarvam-105b twice recorded a do-not-call for "callback मत करना" ("don't do the
  callback"). This is the most harmful mistake possible: the shop would never be called again.
- **CS19:** the conversations model said it had noted Dabur's offer without logging it.
- **S6:** one reply in mixed script ("आपka last order…").

### Hindi after the fixes (prompt v2; runs `…231544`, `…232111`, `…232627`)

These were targeted re-runs of the affected scenarios, 3 repeats each. The do-not-call changes
went in one at a time across these runs, so the totals mix versions. The final state:
- **Do-not-call:** real requests (CS16) recorded 6/6 in the last run. No wrong do-not-call by
  sarvam-105b after prompt v2. The conversations model's last wrong one came before the
  "confirm first" rule. Two later ones followed the simulated retailer itself saying "no more
  calls" (see Limits).
- **English switch:** S1 passed 3/3 on both models. CS05 still failed now and then: a reply in
  the middle of the call (the cross-sell offer) came in Hindi.
- **Market insight (CS19):** sarvam-105b logged it every time; the conversations model missed
  it in 5 of 9 calls. Later still missed 1 in 25 (2026-12-09), so the code now refuses to end the call
  until it is recorded (rule 9.7a). Run `calls-20261209-234110`: CS19, CS16, CS09 and S6, 5
  repeats each, 20/20; the new check caught the omission in 1 of the 5 CS19 calls.

### The other 8 languages (`calls-20261208-232759`): 25 scenarios each, sarvam-105b, prompt v2

| Language | Pass | | Language | Pass |
|---|---|---|---|---|
| Gujarati | 100% | | Tamil | 96% |
| Malayalam | 100% | | Telugu | 96% |
| Marathi | 100% | | Bengali | 92% |
| Odia | 100% | | Kannada | 92% |

**Overall 97% (194/200), 0 wrong order lines, median turn 2.4 s, slowest 19 s.**

The 6 failures:
- Bengali CS18: a silent turn after logging unclear speech. Fixed afterwards, see below.
- Kannada CS19: insight not logged.
- Bengali CS05: one reply not in English after the switch.
- Tamil CS14 and Kannada CS08: too many replies in Latin letters.
- Telugu CS09: the simulated retailer said "don't call again" and confirmed it when asked, so
  recording it was correct; the script was fixed afterwards.

### What the runs found, and what was done

| Problem | Fix |
|---|---|
| Wrong number: hung up without a word | If the call ends before the agent has spoken, one more try, then a fixed apology in the call's language. Check: every turn has a reply |
| Silent turn mid-call (Bengali) | One more try, then a fixed "please say that again" in the language being spoken. *Not yet re-run live* |
| Complaint lost when raised before the identity check | Complaints can be logged before identity (marked unverified); other refused tools say "call again once verified" |
| No callback offered after "no order" (S6) | Prompt: offer once to call back another day |
| Goodbye in Hindi after a switch to English | The model is told the retailer's language until they switch back; an English goodbye replaces a non-English one on an English call |
| "Callback मत करना" recorded as do-not-call | Prompt v2 explains the difference; **the tool asks first** (the first `set_do_not_call` only prompts a confirming question); the call can't end as "do not call" until it is recorded |
| "6 Oats 1 kg" passed as 6 kg refused by the said-quantity check | Accept when the number of packs matches what was said |
| Says "noted", "recorded" or "added" without calling the tool | Prompt v2: never claim it without the tool call in the same turn. **Not fully fixed** (mostly the conversations model) |
| Scoring false alarms: a restated discount request, "16% less per ml" in a trade-up, the shop's name in Latin letters, "can we talk in English?" inside a Hindi line | Checks corrected; all runs re-scored |
| Simulated retailer off script: repeating answered requests, ordering extra items, empty replies, turning "no callback" into "never call" | Firmer simulator instructions, empty replies retried, scripts clarified |

### Model choice, from these runs

- **Accuracy is close.** In Hindi, sarvam-105b 93% and the conversations model 96% on the clean
  run. After the fixes, the conversations model is weaker at logging what it says it logged, and
  at switching to English.
- **Speed is not close.** The conversations model takes 0.5–0.6 s per turn; sarvam-105b takes
  2.3 s. On a phone call that is the bigger problem. For sarvam-105b (1,360 turns), the median
  grows with tool calls: about 2 s with 0–2 calls, 5.3 s with 3, 7.2 s with 4 or more. Separately,
  some turns take 10–20 s whatever the number of tool calls; the slowest (20.1 s) had one tool
  call and a 20-word reply. [UNKNOWN] Why: probably long reasoning on some turns, or queueing at
  Sarvam with 3 calls running at once. These runs didn't record tokens per turn. That is added
  now (see "Token counts per turn"), and the next live run will show the cause.
- **Recommendation for Phase 4:** try the conversations model on live voice. The deterministic
  checks (said quantities, confirm-first do-not-call, stock, read-back) now catch its most
  dangerous mistakes. Keep sarvam-105b as the fallback. Decide on real calls.

## Token counts per turn (added 2026-12-09, after these runs)

Each agent turn now records every model call it made, in order: time, input tokens (and how
many were cached), output tokens, **reasoning tokens**, and which tools it asked for.
- Transcripts show it next to each reply, e.g. `(4.1 s · 2 model calls · in 9,800 · out 610,
  reasoning 540 · 3.2s/480 + 0.9s/130)`.
- `summary.md` has a "Slowest turns" table and median tokens per turn for each model.
- The Phase 2 runner keeps the same per-call detail.

**Sarvam reports reasoning tokens** (`completion_tokens_details.reasoning_tokens`, checked on
2026-12-09). It also returns the reasoning text, which we don't keep and is never spoken. In
that check, sarvam-105b at "low" effort used **313 reasoning tokens to answer "how many is 2
dozen" in 13 tokens**. Reasoning on every reply is the likely reason it is about 4× slower than
the conversations model, which doesn't reason. The next run will confirm whether the 10–20 s
turns are unusually long reasoning.

## Talk to it yourself


```bash
.venv/bin/python -m agent.chat R003 --tools        # you are the retailer; nothing is saved
.venv/bin/python -m evals.run_call_eval            # all 25 scenarios, both Sarvam models
.venv/bin/python -m evals.run_call_eval --models sarvam-105b --scenarios CS04,S5
.venv/bin/python -m evals.run_call_eval --langs Tamil,Bengali
.venv/bin/python -m evals.run_call_eval --oracle   # offline
```

## Limits

- **Cost:** a full run of 25 scenarios on both models is about ₹12, more than half of it the
  simulated retailer. Other languages cost about ₹0.26 per call. Phase 3 spent about ₹110 in total.
- **[ASSUMPTION] A model playing a shopkeeper is not a shopkeeper.** It is more cooperative,
  speaks cleanly and follows a script. In the first run it also went off script: it repeated an
  answered request 8 times, and once agreed to items outside its goal. Its instructions were
  tightened after that. Real calls in Phase 4 are the real test.
- **One run of each scenario is a small sample.** The models vary from run to run. `--repeat 3`
  gives a better picture, at about ₹12 per full run of both models.
- **"Language" is a script check**, as in Phase 2.
