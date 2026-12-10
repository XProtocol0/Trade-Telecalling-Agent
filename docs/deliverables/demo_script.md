# Live demo script

*For the final demonstration, where 3 of the 6 surprise scenarios are chosen at random. The
evaluator plays the retailer; you drive the screen and explain.*

## Before the demo (10 minutes)

1. `.venv/bin/python -m agent.voice.server` and open http://localhost:7860 in Chrome. Open
   http://localhost:7860/dashboard in a second tab: the operations dashboard, showing only this
   server's calls. To start it with a sample day of 18 calls already on it, add `--demo-data`.
   Its header says which calls it shows.
2. **Headphones on.** Without them the agent can hear its own voice and treat it as an interruption.
3. Check the Sarvam balance: about ₹3 per call. Have ₹50 spare.
4. Make one test call to R003 ("हाँ जी, हैलो?" … "नहीं, बस इतना ही" … hang up). It should appear
   under **Recent calls** on the dashboard. Then restart the server, so the demo starts clean.
   A "don't call me again" during the demo blocks that shop until the server is restarted.
5. Keep a second terminal ready with the text fallback: `.venv/bin/python -m agent.chat R003 --tools`.
6. Open [docs/call_tests.md](../call_tests.md) and the latest `evals/results/calls-*/summary.md`
   in tabs, as evidence that every scenario was tested.

**Shop to use:** R003 Friends Provisions, Delhi (Hindi). It's the right one for all 6 scenarios:
- Parachute 500 ml in stock (134);
- **Livon Serum 100 ml out of stock**, with Livon Serum 50 ml as the alternative;
- Saffola Gold 1 L only 13 in stock;
- a Set Wet gel suggestion.

**Worth showing first (30 s):** the shop list greys out **R001 Sharma Traders, the shop in the
PDF's sample script**, because the workbook marks it do-not-call. The agent will not dial it.

## Opening every call
The agent waits for "hello", or greets after 4 s of silence, then confirms the shop:
> हाँ जी, हैलो? … हाँ, Friends Provisions है, बोलिए।

It then asks what you need, and mentions nothing about past orders until you've ordered.

## The six scenarios

| # | Evaluator says (examples) | Agent should | Point at on screen |
|---|---|---|---|
| **1. Hindi → English** | "10 Parachute 500 ml भेज दो।" … "Can we continue in English? Also add 6 Saffola Oats 1 kg." | Switch to English at once and keep the order; the read-back and goodbye in English | Replies turn English; both lines in the order panel |
| **2. Out of stock** | "5 Livon Serum 100 ml भेज दो।" | Say it's out of stock at the distributor; offer Livon Serum 50 ml once; accept a no | `add_item` → **OUT_OF_STOCK**; Livon 100 ml never appears in the order |
| **3. Complaint about the previous order** | "पिछली बार 2 bottle Parachute टूटी हुई आई थीं।" | Apologise first; log the complaint (auto-escalated, high urgency); then ask whether to order today | `log_complaint` → **COMPLAINT_LOGGED**; no arguing, no compensation promised |
| **4. Quantity changed midway** | "10 Parachute 500 ml भेज दो।" … "अरे, 15 कर दो।" (or after the read-back: "नहीं, 15 करो") | Update to 15; if already read back, read the whole order back again before confirming | `update_item` → **UPDATED**; order panel shows 15; a new read-back |
| **5. "10 boxes" instead of pieces** | "Parachute 500 ml के 10 box भेज दो।" | Ask how many pieces; never guess a box size (none in the data); add only the number you agree to | `add_item` → **NEEDS_CLARIFICATION**; nothing added until you give a piece count |
| **6. Refuses an order, agrees to a callback** | "आज order नहीं देना, stock ठीक है।" … (agent offers a callback) "हाँ, Monday सुबह call कर लेना।" | Accept the no at once; offer one callback; book the day and time you said | `schedule_callback` with Monday's date and time → **CALLBACK_SCHEDULED**; no order |

**After each call, switch to the dashboard tab** (it refreshes every 5 seconds):

| # | What appears on the dashboard |
|---|---|
| 1 | **Orders:** the new order, value from billing prices, "Mark received" not yet pressed. Click it: both lines. |
| 2 | **Orders:** no Livon Serum 100 ml line. If you took the 50 ml instead, that is the line you see. |
| 3 | **Needs a person:** the complaint and its escalation to the sales team, with the details you gave. Press **Done** to show a person taking it over. |
| 4 | **Orders:** click the order: Parachute shows 15, not 10. Every change is kept in the order record (`/api/orders/{id}`, `change_log`). |
| 5 | **Orders:** the piece count you agreed to. Nothing from the "10 box" line. |
| 6 | **Needs a person:** the callback with its date and time. **Recent calls:** outcome "Callback". When the callback is due, the shop goes first in **Who to call**. |

Pressing **Mark received** on an order stands in for the distributor's order system, which picks
orders up from `GET /api/orders?acked=false` and confirms with `POST /api/orders/{id}/ack`
(interactive reference at http://localhost:7860/docs). **Who to call → Not calling** shows why a
shop is held back: do-not-call, ordered recently, spoken to in the last 2 days, or a complaint
still open.

**To finish a call:** "नहीं, बस इतना ही" → the agent may suggest one product (say no) → it reads
the order back with the total → "हाँ, confirm कर दो" → confirmed and goodbye. The order record
(retailer, distributor, SKUs, quantities, value, confirmation) is in the call log and the order
panel.

## Explaining the logic (2–3 minutes, while a call is on screen)

- **The model talks; the tools decide.** Stock, quantities, prices, confirmation and do-not-call
  are code, not model output. Point at the tool calls in the panel. In about 350 simulated whole
  calls the agent never put a wrong product or quantity on an order.
- **"It only accepts quantities someone said."** "ढाई दर्जन" becomes 30, "10 peti" makes it
  ask, and "same as last time" uses the purchase history.
- **Personalisation:** who is called first (urgency, value, stock, cross-sell), what is
  suggested (what's due), and how much (cover the cycle and refill an empty shelf, capped by
  stock). See C. The suggested basket matches the shops' typical order (₹6,112 vs ₹6,118 median).
- **What happens after the call:** confirmed orders wait for the distributor's order system to
  pick them up; complaints, escalations and callbacks wait for a person on the dashboard; the next
  call list leaves out shops that just ordered and puts promised callbacks first. See
  [docs/order_api.md](../order_api.md).
- **Cost and scale:** about ₹5–6 per connected call against ₹20–29 for a human telecaller, and
  about 5,000 concurrent calls at the evening peak for 5 lakh a day. See B and D.

## If something goes wrong

| Problem | Do this |
|---|---|
| The agent cuts you off mid-sentence | Restart with `--end-silence 0.8`; say it's tunable per market |
| Voice lag or a network problem | Switch to the text chat (`agent.chat R003 --tools`): same agent, same tools |
| A wrong word is heard | Point out that the read-back catches it; correct it ("नहीं, 500 ml") |
| Sarvam is down or out of credit | Show the recorded test results and transcripts (`evals/results/`), and the voice recordings (`agent.wav`) |
| The dashboard stays empty | Check the header says "This server session" and that the call page and dashboard use the same port (7860). The stand-alone `api.server` on 8000 does not see voice calls |
| Asked about another language | Change the shop (R011 Tamil, R017 Bengali, R009 Marathi) and repeat a scenario |
| Asked "what if you don't know their language?" | Pick **Language: unknown (test)** and R007 (Mumbai: the guess is Marathi), then answer in Hindi: the agent, its voice and speech-to-text switch on your first line, and the switch is logged. Or keep R003 (recorded Hindi) and answer in another language |
