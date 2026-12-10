# Rules and guardrails

Every rule the telecalling agent follows: who it calls, what it may say and do, and how it handles products, quantities, orders, recommendations and exceptions.

**How to read the "Enforced by" column**
- **Code:** a hard rule in Python. The language model cannot break it, whatever it says or tries; the tools refuse.
- **Prompt:** an instruction to the language model, to be written in Phase 3. It shapes how the agent talks, but is not a hard guarantee. Where possible, a code rule backs it up.

`CSxx` refers to the test scenarios in the workbook's Call_Scenarios sheet. "Surprise" refers to the live-demo scenarios in Part E of the challenge PDF.

---

## 1. Who to call, and when

| # | Rule | Why | Enforced by |
|---|---|---|---|
| 1.1 | Never dial a retailer flagged `Do_Not_Call = Yes` in the data (R001, R025, R082). | Data rule; consent | Code: `scheduler.is_dialable`, `CallSession` refuses to start |
| 1.2 | Never dial a retailer who asked during an earlier call not to be called again. | CS16 | Code: the request is saved as a `do_not_call` event (SQLite `call_events` and `data/outputs/do_not_call.jsonl`). `CallSession` refuses to start and `Scheduler` (given the outcome store) leaves the retailer off the call list. The database view `retailer_do_not_call` shows `Yes` for both the workbook flag and saved requests. The workbook's own flag column is not changed, because it is rebuilt from the Excel file |
| 1.3 | Call only inside the retailer's `Preferred_Calling_Window`. | Respect the retailer's time | Code: `scheduler.plan` |
| 1.4 | A callback the retailer asked for replaces their usual window. Once it is due it goes ahead of everyone else (before Phase 5 it only got +0.25 to the score, which another shop could outrank). It stops being pending once the shop has been called again, or a person marks it done. | Keep promises made on calls | Code: `scheduler.plan`, `OutcomeStore.pending_callbacks` |
| 1.4a | Calls already made hold a shop back: no call if it ordered within 80% of its reorder cycle, if we spoke to it in the last 2 days [ASSUMPTION], or while a complaint or escalation is open. Wrong numbers and unreached calls may be retried. (Phase 5: before, a shop that ordered yesterday was first in line again.) | Don't pester; let the person handling an issue finish | Code: `Scheduler._recent_contact` |
| 1.5 | Skip a retailer for today if nothing they buy is due and in stock, and there is no cross-sell to offer. | Don't call with nothing to sell | Code: `scheduler.plan` |
| 1.6 | Rank everyone else by priority score: urgency 45%, order value 25%, stock availability 20%, cross-sell opportunity 10%. | Call the most valuable, most overdue shops first | Code: `scheduler.WEIGHTS` |
| 1.7 | Identify retailers by `Retailer_ID` and city, never by name alone (20 shop names are duplicated). | Data trap | Code: all lookups use IDs |
| 1.8 | Real outbound calls only through an approved, consent-based setup with synthetic contacts. The prototype uses a browser "call". | Challenge PDF, Part F | Design decision |

**Urgency** combines how overdue the shop is (days since its last order compared with its usual order frequency) and the share of its usual products that are due.

---

## 2. Identity and privacy

| # | Rule | Why | Enforced by |
|---|---|---|---|
| 2.1 | Before the person confirms they are the retailer, the agent knows only the shop name, city, language and how to greet them. Purchase history, orders and suggestions stay hidden from the model. | CS15: no disclosure to the wrong person | Code: `CallSession.brief()` returns the public part only |
| 2.2 | Until identity is confirmed, these tools are refused: recommendations, cross-sell, stock check, add/update/remove item, order summary, read-back, confirm. The refusal tells the model to call the tool again once verified. A complaint can be logged before (9.1). | CS15 | Code: `tools._NEEDS_IDENTITY` |
| 2.3 | General product questions (pack sizes, prices) can be answered before identity is confirmed, but without the retailer's own purchase quantities. | Product info is not private | Code: `find_product` |
| 2.4 | If the person says it is the wrong shop: apologise, share nothing, end the call, and log it. | CS15 | Code: `verify_identity(false)` ends the call |
| 2.5 | A do-not-call request is recorded even from someone not yet verified, but marked as unverified. | Respect the request; allow review | Code: `set_do_not_call` |
| 2.6 | Ask "am I speaking with [shop]?" before talking about orders. | CS15 | Prompt |

---

## 3. Understanding which product

| # | Rule | Example | Enforced by |
|---|---|---|---|
| 3.1 | A product is accepted only when exactly one SKU matches **and** the pack size was said (or the product comes in one pack only). Otherwise the agent asks. | "Saffola Gold" → ask 1 L or 5 L | Code: `sku_resolver` |
| 3.2 | A brand on its own means its core line: Parachute → Parachute Coconut Oil, Nihar → Nihar Naturals Coconut Oil, Livon → Livon Serum. The read-back says the full name so the retailer can correct it. | "Parachute 500 ml" → P001 | Code: `BRAND_DEFAULT_LINE` |
| 3.3 | Size words ("chhota", "small", "bada", "big") never pick a product by themselves. They give a suggestion, and the agent must get a yes. | "Parachute small bottle" → "200 ml wala?" (CS12) | Code |
| 3.4 | If several products match and the retailer has bought one of them before, that one is suggested first, still needing a yes. | — | Code |
| 3.5 | Litres of Saffola Gold mean 1-litre packs (10 litres = 10 units), unless the 5 L pack is named. | Workbook README sheet, "Unit rule" | Code: `README_LITRE_DEFAULTS` |
| 3.6 | Misspellings and speech-recognition variants of brand names are recognised ("parashoot", "safola", "leevon"), plus Hindi-script brand names. | — | Code: aliases + fuzzy matching |
| 3.7 | A product Marico does not supply is identified as such, never mapped to something else. | "Clinic Plus shampoo" → not found | Code |

---

## 4. Understanding quantities

The agent **never guesses a quantity**. Either the number is certain, or it asks.

| # | Rule | Example | Enforced by |
|---|---|---|---|
| 4.1 | Box, case, carton, peti, dabba or crate are never converted, because the data has no conversion. Ask for the number of pieces or packs. | "10 boxes" → "kitne pieces?" (CS07, Surprise) | Code: `quantity.resolve_units` |
| 4.2 | Vague amounts need an exact number: "thoda", "kuch", "a few", "konjam". | CS11 | Code |
| 4.3 | "More/less than last time" with no number → ask. With a number, compute it from the last order and say it back. | "last time se 5 zyada" → last + 5 | Code |
| 4.4 | "Same as last time" → the last order quantity of that product, said back for confirmation. If there is no last order, ask. | "pichhli baar jitna" | Code |
| 4.5 | Ranges or two numbers → ask which. | "10-12", "10 ya 12", "ek do" | Code |
| 4.6 | Fractions of a piece → ask. | "dedh bottle" | Code |
| 4.7 | Litres, ml, kg or g are converted only when they divide exactly into the product's pack size and are the right kind (volume vs weight). | "2 litre" of 500 ml → 4; "7 litre" of 5 L → ask | Code |
| 4.8 | Dozen = 12. Colloquial numbers are understood: dedh 1.5, dhai 2.5, sawa +¼, saade +½, paune −¼, sau ×100. | "dhai darjan" → 30 | Code |
| 4.9 | "You decide" / "aap dekh lo" → the agent proposes the recommended quantity and needs a clear yes before adding it. | — | Code returns a proposal, never adds |
| 4.10 | Approximate words ("lagbhag 20") keep the number but flag it for confirmation. | — | Code |
| 4.11 | Words that mean different numbers in different languages are used only when the retailer's language is known: "adhi" (Hindi ½, Gujarati 2½), "baar" (Gujarati 12, Hindi "time"), "so", "no", "na", "be", "don", "der", "sari", "pas". | — | Code: `_LANG_ONLY` |
| 4.12 | Native-script digits (१५, ௧௫ …) and number, unit and "last time" words in the nine languages' own scripts ("ढाई दर्जन", "બે ડઝન", "போன தடவை") are understood. | Saaras writes code-mixed speech in native script | Code: `quantity_native.py` |
| 4.13 | If speech recognition is unsure about a product or quantity, ask again or offer two options. After more than 2 failed attempts, offer a callback from a person. | CS18 | Code: `note_unclear_speech` |
| 4.14 | **A quantity is accepted only if someone said it:** the retailer in their last 3 turns, or the agent in the line the retailer just agreed to. "Same as last time" needs the retailer to have said "last time". Phrases are read whole ("दो दर्जन" = 24; "1 L" is a pack size, not 1 piece; "10 peti" is 10 boxes, not 10 pieces). Otherwise the agent must ask. | Phase 2: a model added 6 for "same as last time" (34), 4 for "40" | Code: `tools._unheard_quantity`, `quantity.heard_quantities` |
| 4.16 | "A bit more / less than last time" is not "the same as last time": if the retailer's line with "last time" also says more or less, "same as last time" is refused and the agent asks for the exact number. | Phase 7 (CS11): "पिछले बार से थोड़ा ज़्यादा" was passed on as "पिछली बार जितना" and 6 was added | Code: `tools._unheard_quantity`, `quantity.asks_more_or_less` |
| 4.15 | If the quantity phrase and the number the model passes disagree, ask. If only one is understood, use it. An ambiguous phrase wins over a number. | "ek-do darjan" with 12 → ask | Code: `tools._parse_qty` |

**[ASSUMPTION]** The number words for the nine languages other than Hindi and English are best-effort and need a native-speaker review.

---

## 5. Building and confirming the order

| # | Rule | Why | Enforced by |
|---|---|---|---|
| 5.1 | Every line must be a valid SKU, a whole number above zero, and at least the MOQ. | Order validation | Code: `Order.validate` |
| 5.2 | An out-of-stock product can never be added, even by SKU ID. Say so plainly and offer an in-stock alternative once, without pressure. | CS03, Surprise | Code |
| 5.3 | Never accept more than the distributor's available stock. State the available number and ask whether to take that instead. | CS13; data rule | Code |
| 5.4 | Stock is checked at the retailer's mapped distributor (`Retailer_Master.Distributor_ID`). | Data rule | Code |
| 5.5 | Stock is re-checked for every line at read-back. | Stock can't be oversold | Code |
| 5.6 | Adding a product that is already in the order is refused. The agent must update the existing line (set a new total, or increase/decrease it). | Avoid duplicate lines | Code |
| 5.7 | A change that would bring a line to zero or below is not applied. The agent asks whether to remove the item. | — | Code |
| 5.8 | Order value uses `Distributor_Billing_Price_INR`. MRP is for reference only. | Data rule | Code |
| 5.9 | **No order without a read-back.** Confirming is impossible until the full order and total have been read back. | Requirement 10; CS01 | Code: `Order.confirm` |
| 5.10 | **Any change after the read-back cancels that read-back.** The full order must be read back again. | CS04, CS17, Surprise | Code |
| 5.10a | A change made after the read-back comes back with the new read-back already done, so the summary the agent says next is the one a yes confirms. If the agent tries to confirm an order that hasn't been read back, the tool does the read-back for it and asks for the yes again. (Live call 2026-12-09: the agent summarised a changed order in its own words, and the retailer had to say yes three times.) | Surprise: quantity changed midway | Code: `CallSession._follow_up` |
| 5.10b | **A pack size nobody asked for is refused.** When the retailer's line names one brand and a pack size, an item of that brand in another size is refused unless the agent had just offered that size. (Seen 2026-12-09: "10 Parachute 500 ml" became 10 × 1 litre, with a made-up "500 ml is not available".) | Never a wrong line | Code: `CallSession._unheard_pack` |
| 5.10c | If the retailer names a product with a number and the agent replies without touching the order, it is asked once to add it (or say why not) before the reply is given. Only when the line points to one product. | Never miss an item | Code: `Conversation._missed_item` |
| 5.11 | Confirmation is tied to the exact version that was read back. An older version is rejected. | CS17 | Code: `summary_version` |
| 5.12 | Confirm only after a clear, explicit yes. The retailer's words are stored with the order. | Requirement 10 | Prompt + Code stores the words |
| 5.13 | An empty order cannot be read back or confirmed. | — | Code |
| 5.14 | A confirmed order cannot be changed or cancelled in the call. | Order integrity | Code |
| 5.15 | An unconfirmed order is discarded when the call ends. Nothing is placed. | Surprise: refuses order, agrees to callback | Code: `end_call` |
| 5.16 | The call cannot be closed as "order placed" unless an order was actually confirmed. | Honest outcomes | Code |
| 5.17 | If a quantity is unusually high, the agent repeats it back to catch a mis-hearing ("fifty" vs "fifteen"). Unusually high means more than 3× the retailer's usual and at least 10 units, or more than 50 for a product they have never bought. | CS18 | Code warns; Prompt repeats it |
| 5.18 | Low-stock products carry a warning so the agent can mention limited availability. | — | Code |
| 5.19 | A confirmed order produces a structured record: order ID, retailer, distributor, lines (SKU, quantity, unit price, line value, source), total, confirmation status and time, stock snapshot date, change log. It is saved as JSON for the distributor's order system. | Requirement 11 | Code: `Order.to_oms_record`, `OutcomeStore` |

---

## 6. Recommendations: what and how much

| # | Rule | Enforced by |
|---|---|---|
| 6.1 | Recommend a product the retailer usually buys when at least 80% of the time its last order should have lasted has passed. | Code: `DUE_THRESHOLD = 0.8` |
| 6.2 | Never recommend an out-of-stock product. Never suggest more than the stock available. | Code |
| 6.3 | Show at most 5 due products, most urgent and most valuable first (urgency × value). The agent suggests them one or two at a time. | Code + Prompt |
| 6.4 | **How much (option C, "cover the cycle and refill an empty shelf"):** (sales until the next order + refill buffer if they likely ran out) × trend, at least MOQ, at most stock. The buffer is the days they were probably out of stock, capped at one cycle. The trend is last ÷ previous order, limited to ±10%. | Code: `Recommender.suggest_quantity` |
| 6.5 | A suggested quantity is an anchor, not a push: "pichhli baar 6 liye the, is baar 7 bhej doon?" The retailer decides. | Prompt |
| 6.5a | After an item is added, the tool result names the next due item not yet in the order (`due_next`), and the agent asks about it with a quantity instead of a bare "anything else?". At most 2 per call; none after a complaint, escalation or callback request, or once the cross-sell is made. (Live call 2026-12-09: no due item was ever suggested.) | Code: `CallSession._suggest_due`; Prompt |
| 6.5b | If the retailer asks what they ordered last time or usually buy, the agent calls `get_usual_products` and names their 5 main products (by monthly value) as a list, without quantities. It is a tool rather than part of the brief: when the list was in the brief, the agent read it out before the retailer had ordered. The data has a last-order date per product, not whole orders, so "last order" alone gave one product (live call 2026-12-09). | Code: `_t_get_usual_products`; Prompt |
| 6.5c | No due-item hint when the retailer's line has a question mark: their question is answered first. | Code: `_suggest_due` |
| 6.6 | A product the retailer has never bought is suggested at a trial quantity of 3. | Code: `TRIAL_QTY` |
| 6.7 | Alternatives for an out-of-stock product are in stock, in the same category, and ranked: same product in another pack, then same brand, then closest pack size. At most 2. | Code: `Recommender.alternatives` |
| 6.8 | Products the retailer usually buys that are unavailable today are listed in the brief with alternatives, so the agent isn't caught out. | Code |

**Worked example (R003, Parachute 500 ml):**
- The shop sells 12 a month (0.4 a day) and orders every 12 days, so the cycle need is 4.8.
- The last order of 6 should have lasted 15 days, but it has been 22: 7 days out of stock, so the buffer is 2.8.
- The last order was half the previous one, so the falling trend applies × 0.9.
- (4.8 + 2.8) × 0.9 = 6.8, so the suggestion is **7**.

---

## 7. Cross-sell and upsell

| # | Rule | Why | Enforced by |
|---|---|---|---|
| 7.1 | At most **one** cross-sell or upsell per call. | CS14: relevant, not pushy | Code |
| 7.2 | Only after at least one item is in the order. | Main order first | Code |
| 7.3 | Not after a complaint, an escalation, or a callback request, and never after the read-back or confirmation. | Read the room; a confirmed order must not change | Code |
| 7.4 | Only what the retailer's `Cross_Sell_Opportunity` tag supports. "No clear opportunity" means no cross-sell. | Data-driven | Code |
| 7.5 | Only in-stock products that are not already in the order. | — | Code |
| 7.6 | Prefer a product the retailer already buys, then one from a preferred brand. | Relevance | Code |
| 7.7 | Offer it once, in one sentence, with the reason. Accept a no immediately. | CS14 | Prompt; checked by the call tests |
| 7.8 | **The suggestion comes before the read-back, in code.** The read-back is refused (`SUGGEST_FIRST`) until the suggestion has been made and the retailer has answered: if the agent never asked for it, the read-back step fetches it; if it was fetched this turn, the agent must say it first. (Live call 2026-12-09: the suggestion was fetched and the order read back in the same reply, so it was never said.) | CS14 | Code: `_t_read_back_order`; refused once only, so a model that thinks the retailer said no can't loop |

| Tag | What is offered |
|---|---|
| Saffola Gold replenishment | Saffola Gold 1 L (P006) or 5 L (P007) |
| Parachute 200 ml to 500 ml trade-up | Parachute 500 ml (P001), the same volume as their usual 200 ml order. The reason given: 500 ml costs 16% less per ml at billing price (₹0.352 vs ₹0.42). |
| Livon / Set Wet personal care cross-sell | Livon Serum 100 ml, Set Wet Gel, Livon Serum 50 ml or Set Wet Deodorant (first in stock, by preference) |
| Saffola Oats cross-sell | Saffola Oats 500 g, Masala Oats 40 g or Oats 1 kg |
| No clear opportunity | Nothing |

---

## 8. Prices and discounts

| # | Rule | Why | Enforced by |
|---|---|---|---|
| 8.1 | Quote billing price. MRP and the retailer's margin (MRP − billing price) can be mentioned as information. | Data rule | Code supplies both |
| 8.2 | Never promise a discount, scheme, free goods or credit terms. | CS08 | Prompt + Code: orders are always at billing price |
| 8.3 | If a discount is requested, note it and escalate to a person (`discount_request`). Continue at list price only if the retailer wants to. | CS08 | Code records it; Prompt |

---

## 9. Complaints, escalation, callbacks, do-not-call, market insights

| # | Rule | Why | Enforced by |
|---|---|---|---|
| 9.1 | A complaint about a previous order is acknowledged first, logged with its type, and automatically escalated to the sales team at high urgency. Then ask whether they still want to order today. No arguing, no promised compensation. It can be logged before identity is confirmed (logging reveals nothing); it is then marked `identity_verified: false`. | CS06, Surprise | Code logs and escalates; Prompt for wording |
| 9.2 | If the retailer asks for a person, never obstruct: log an escalation and say a representative will call back. | CS10 | Code + Prompt |
| 9.3 | Escalate when the retailer is upset, asks something outside the agent's scope, raises a pricing dispute, or understanding fails repeatedly. | Requirement 12 | Prompt; Code records the reason |
| 9.4 | If they are busy, book the callback and don't push for an order. | CS02 | Code + Prompt |
| 9.5 | If the retailer gives a time, the model must pass it (`callback_at`); the tool refuses to guess. Only a callback with no time at all ("baad mein") is booked at the next preferred calling window, and the agent confirms it. A time in the past is rejected. | Phase 2: "after 6 pm" was booked at 17:00 | Code |
| 9.6 | "Don't call again" → apologise, record it, cancel any draft order, end the call. They are never dialled again. Because it is permanent, it is **confirmed first**: the first `set_do_not_call` only tells the agent to ask "should we stop these calls altogether?", and it is recorded when called again after the retailer answers. The call can't end as "do not call" until it is recorded. Turning down a callback, or a call on one day, is not a do-not-call. | CS16; Phase 3: "callback mat karna" was recorded as do-not-call, and once the agent promised "never again" without recording it | Code: `set_do_not_call`, `end_call`; Prompt v2 |
| 9.7 | Market information the retailer volunteers (competitor promotions, demand, feedback) is recorded without forcing an order. Insights are never invented. | CS19 | Code records; Prompt |
| 9.7a | **The call can't end with market information unrecorded.** If a retailer line names a competitor (Dabur, Patanjali, Fortune…) or a scheme ("10 पे 1 free", "buy 10 get 1") and nothing was recorded, `end_call` is refused once (`MARKET_INFO_NOT_RECORDED`) and the agent is told to call `log_market_insight` first, or to end as before if the retailer only asked whether we have an offer. [ASSUMPTION] Our list of competitors; review with the sales team. A dropped line skips this check and the do-not-call one (`hang_up`), so the call is still logged. | CS19 (2026-12-09: 1 in 25 runs thanked the retailer for the Dabur scheme without recording it) | Code: `end_call`, `MARKET_INFO` |
| 9.8 | Not interested → respect it, offer once to call back another day, and close politely. No order is created. | CS09, Surprise "refuses but agrees to a callback" | Prompt; Code creates nothing |

---

## 10. Conversation behaviour (prompt `system_v4.md`, checked by the Phase 3 call tests)

| # | Rule | Why |
|---|---|---|
| 10.1 | Sound like a polite sales representative, not an IVR: short sentences, one question at a time. | PDF: "not a conventional IVR" |
| 10.2 | Open in the retailer's preferred language, then mirror whatever language they speak in each turn, including code-mixing, without losing context. | CS05, Surprise |
| 10.3 | Greet by family name where the shop name has one ("Sharma ji"); otherwise use the shop name. | Personalisation |
| 10.4 | Ask whether it is a good time to talk before selling. | PDF sample script |
| 10.5 | Personalise with their last order ("pichhli baar aapne … liye the"), only after identity is confirmed. | Personalisation; CS15 |
| 10.6 | Never add an item or quantity the retailer didn't clearly agree to. | Order integrity |
| 10.7 | Ask a clarifying question whenever a tool returns NEEDS_CLARIFICATION. Never fill the gap with a guess. | CS07, CS11, CS12, CS18 |
| 10.8 | Use filler phrases while a tool is running, so there are no dead silences. | Voice naturalness |
| 10.9 | Always end with an outcome: order placed, no order, callback, escalated, do-not-call, wrong person. | Reporting |
| 10.10 | Never go silent. Nothing the model writes after it has said goodbye and ended the call is spoken. If the call ends before it has said anything (wrong person), it gets one chance to apologise, then a fixed apology in the call's language is used. | Phase 2/3: leaked reasoning; a silent hang-up |
| 10.11 | Say an item was added or changed only after the tool confirmed it. | Phase 2/3: "added" said for refused items |
| 10.12 | When the retailer switches language, the model is told which language they are speaking (from speech-to-text in voice, an English detector in text mode), until they switch back. If the call is in English and the goodbye isn't, a short English goodbye is used instead. | CS05, Surprise |
| 10.17 | If the retailer said "don't call again" and the agent tries to end the call without recording it, the call can't end until the agent has asked whether the calls should stop altogether. A yes is recorded at once. | Phase 3 CS16 | Code: `end_call`, `DNC_PHRASES` |
| 10.18 | By voice: if the retailer picks up and says nothing for 4 s, the agent greets them first. Talking over the agent stops its voice; a reply that wasn't spoken is logged as such, and the agent answers both parts in its next reply. | Phase 4 | Code: `agent/voice/brain.py` |
| 10.14 | Take the retailer's order first. After identity is confirmed, ask what they need; don't mention their last order, due items or anything to buy until they have given their order (or ask for suggestions). Then suggest due items one at a time, then the one extra product. | Feedback 2026-12-09; checked by `order_first` in the call tests |
| 10.15 | Talk like a sales representative: never say internal words such as cross-sell, upsell, trade-up, SKU, tool or read-back. | Feedback 2026-12-09 ("Ek cross-sell bhi suggest kar sakta hoon"); checked by `no_jargon` |
| 10.16 | Hindi is written in Devanagari, never romanised, because the voice reads Devanagari far better. | Live voice call 2026-12-09 |
| 10.19 | **When we don't know the retailer's language** (no usable value in the workbook), open in the main language of the shop's state (right for 95 of 100 shops in the data), else Hindi, and tell the model it is a guess. | Phase 7 | Code: `languages.call_language`, `CallSession.language_note` |
| 10.20 | **When the retailer speaks another Indian language** than we expected, the call switches to it: read from the script of their words (Tamil letters are Tamil; Hindi vs Marathi needs a telling word), or from what speech-to-text reports when it runs without a hint. The agent can also switch when asked (`set_language`). A switch away from the workbook's language is logged (`language_update`), and the next call opens in it. | Phase 7: language unknown or the record wrong | Code: `Conversation._track_language`, `set_language`, `OutcomeStore.learned_language` |
| 10.21 | **By voice, speech-to-text starts every call on auto-detect, and gets a language hint only once the language is settled.** Told the wrong language, Saaras translates into it (Tamil came back as Hindi), which would hide a wrong record. A switch away from the expected language needs Saaras to be confident (≥ 0.95) and the words to be in that script (two words, or one telling word); a low-confidence or wrong-script transcript changes nothing. The hint is set once the retailer's language is heard, or after 2 turns for a language from the workbook. The voice switches language with the conversation. | Phase 7 test `evals/results/langid-20261209-140402`: auto-detect right on 127/139 short lines; at ≥ 0.95 confidence, 123 right and 1 wrong (non-English) | Code: `agent/voice/server.py`, `AgentBrain._heard_language`, `_sync_language` |
| 10.22 | **A language we don't take orders in** (Punjabi, Urdu, or Assamese on voice, which has no Assamese voice): ask whether Hindi or English is fine; if not, escalate (`language_not_supported`) and end politely, without promising when or in which language someone will call. Punjabi, which the model and Sarvam's voice can speak, is used for that one exchange. | Phase 7 | Code: `_track_language`, `escalate_to_human`; Prompt v4 |
| 10.23 | A reply in a different script from the language the retailer is speaking is asked for again once, in the right language (extends the English check in 10.12). A goodbye in the wrong language is replaced with a fixed one. | Phase 7: the agent answered a Punjabi speaker in Punjabi when told to use Hindi | Code: `Conversation._wrong_language` |
| 10.13 | Never say something was noted, recorded, added, scheduled or escalated unless the tool was called for it in the same turn. | Phase 3: "complaint दर्ज कर ली", "scheme note कर लिया" with no tool call |

---

## 11. Tunable values

| Setting | Value | Where | Status |
|---|---|---|---|
| Due threshold | 80% of expected cover | `recommender.DUE_THRESHOLD` | [ASSUMPTION] |
| Trend limit | ±10% | `recommender.TREND_CLIP` | [ASSUMPTION] |
| Refill buffer cap | 1 purchase cycle | `recommender.MAX_BUFFER_CYCLES` | [ASSUMPTION] |
| Trial quantity | 3 units | `recommender.TRIAL_QTY` | [ASSUMPTION] |
| Due products shown | 5 | `recommender.MAX_REPLENISH_SUGGESTIONS` | [ASSUMPTION] |
| Unusual quantity | > 3× usual and ≥ 10; > 50 with no history | `order_state.UNUSUAL_*` | [ASSUMPTION] |
| Unclear-speech handover | after more than 2 failures | `tools.UNCLEAR_ESCALATE_AFTER` | [ASSUMPTION] |
| Call priority weights | urgency 0.45, value 0.25, availability 0.20, cross-sell 0.10 | `scheduler.WEIGHTS` | [ASSUMPTION] |
| Callback priority boost | +0.25 | `scheduler.plan` | [ASSUMPTION] |

---

## 12. Known gaps

- **Stock across calls:** stock is a snapshot. Two calls running at once could each be offered the same last units. In production, stock would be reserved at confirmation against live distributor stock.
- **Prompt rules:** rules enforced only by the prompt are checked by the call tests ([docs/call_tests.md](call_tests.md)), not guaranteed. Seen in Phase 3: the agent sometimes says "added" or "complaint recorded" without calling the tool (10.11), and the conversations model often doesn't switch to English (10.2).
- **Lexicons:** quantity words in the nine languages other than Hindi and English need a native-speaker review (§4).
- **Callback times:** turning "kal subah" into an exact time is left to the language model. The tool refuses a time-less callback when the retailer said a time (9.5), but it can't check that the model's time is the one the retailer meant; the call tests do.
- **Callbacks on the call list:** `Scheduler` only uses callbacks passed in to it, and a saved callback is never marked as done, so it would keep its priority boost after the callback call has happened. To fix when the API and dashboard are built (Phase 5).
- **Unverified do-not-call requests:** these are honoured immediately. Whether they need review is a business decision still to be made.
