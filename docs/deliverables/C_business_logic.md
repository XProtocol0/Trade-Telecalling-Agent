# C. Business logic

*Deliverable C. How the agent decides when to call, what to recommend, how much, when to
cross-sell and when to escalate. All of it is ordinary, explainable code that runs on the
synthetic workbook, not something left to the AI model. The full rule list, with the code that
enforces each rule, is in [docs/rules_and_guardrails.md](../rules_and_guardrails.md). Numbers are
from running the logic on the data's snapshot date (20 Nov 2026). [ASSUMPTION] marks values we
chose and would tune on real results.*

## 1. When to call a retailer

**Never:**
- shops flagged do-not-call in the data (R001, the PDF's sample shop, plus R025 and R082);
- shops that asked on an earlier call not to be called again (saved and honoured from then on);
- outside the shop's preferred calling window.

**Who first:** everyone else is ranked by a priority score.

| Factor | Weight [ASSUMPTION] | What it measures |
|---|---|---|
| Urgency | 45% | How overdue the shop is (days since last order ÷ its usual order frequency) and how many of its usual products are due |
| Order value | 25% | Its typical order value |
| Stock availability | 20% | Whether what it needs is actually in stock at its distributor; no point calling to sell what can't be delivered |
| Cross-sell opportunity | 10% | Whether there is a relevant extra product to suggest |

- **Callbacks the retailer asked for** jump the queue (+0.25) and replace their usual window.
- **A shop is skipped for the day** if nothing it buys is due and in stock and there is nothing
  to suggest.

**On the snapshot day:** 97 of 100 shops get a call (the 3 skipped are do-not-call). By window:
39 in the evening (17:00–19:00), 28 at 12:00–14:00, 18 at 15:00–17:00 and 12 at 10:00–12:00.
The top of the list:

| Rank | Shop | Why |
|---|---|---|
| 1 | R027 Gupta Stores, Mumbai (Hindi) | Very overdue (urgency 0.72), 8 products due and in stock, a cross-sell available |
| 2 | R069 City Kirana Store, Nagpur (Marathi) | Overdue (0.65), all stock available |
| 3 | R091 Friends Traders, Coimbatore (Tamil) | Moderately overdue, full availability |

## 2. What to recommend

1. **What they usually buy and is now due.** A product is due when at least 80% of the time its
   last order should have lasted has passed [ASSUMPTION]. Out-of-stock products are never
   recommended. At most 5 are prepared, ranked by urgency × value. The agent offers them
   **only after the retailer has given their own order**, one or two at a time.
2. **If something they want is out of stock:** an in-stock alternative in the same category.
   Same product in another pack first, then the same brand, then the closest pack size; at most
   2, offered once (Livon Serum 100 ml out of stock at D001 → Livon Serum 50 ml).
3. **One extra product** (section 4).

The retailer always decides. The agent never adds anything the retailer didn't clearly agree to,
and the tools refuse any quantity no one said.

## 3. How much to recommend

**Rule: "cover the cycle and refill an empty shelf".**

> suggested quantity = (expected sales until the next order + a refill buffer if they probably
> ran out) × trend, at least the minimum order quantity, at most the distributor's stock

- **Sales until the next order:** average monthly quantity × the shop's purchase cycle.
- **Refill buffer:** the days the shop was probably out of stock (its last order should have
  run out before today), capped at one cycle [ASSUMPTION].
- **Trend:** last order ÷ previous order, limited to ±10% [ASSUMPTION], so one unusual order
  doesn't swing the suggestion.
- **Never bought before:** a trial quantity of 3 [ASSUMPTION].

**Worked example: R003 Friends Provisions, Parachute 500 ml.** The shop sells about 12 a month
and orders every 12 days, so it needs 4.8 per cycle. Its last order of 6 should have lasted 15
days, but 22 have passed, so it has been out of stock for about 7 days: a buffer of 2.8. Its last
order was half the one before, so the trend is −10%. (4.8 + 2.8) × 0.9 = 6.8, **suggest 7**. The
agent says it as an anchor, not a push: "पिछली बार 6 लिए थे, इस बार 7 भेज दूँ?"

**Check against the data:** across the 97 shops called, the median suggested basket is **₹6,112**,
against a median typical order value of **₹6,118**. The rule reproduces what shops normally
order without inflating it.

**When the due items are suggested:** after the retailer's own items, one at a time. Each time an
item is added, the system names the next due item not yet in the order, and the agent asks about
it with its quantity instead of a bare "anything else?". At most two per call, and none once the
retailer says that's all.

## 4. When to cross-sell

**Exactly one extra product per call, and only when:**
- the retailer has given their order (never before, never during a complaint);
- it fits the shop's `Cross_Sell_Opportunity` tag in the data;
- it is in stock and not already in the order;
- there has been no complaint, escalation or callback request in the call;
- the order hasn't been read back or confirmed yet.

| Tag in the data | What is offered |
|---|---|
| Saffola Gold replenishment | Saffola Gold 1 L or 5 L |
| Parachute 200 ml → 500 ml trade-up | Parachute 500 ml at the same volume; reason: 16% cheaper per ml at billing price |
| Livon / Set Wet personal care | Livon Serum or Set Wet, first in stock, preferring what the shop already buys |
| Saffola Oats | Oats 500 g, Masala Oats or Oats 1 kg |
| No clear opportunity | Nothing |

It is offered once, in one sentence with the reason, the way a sales representative would say it
("आप Set Wet Hair Gel भी रखते हैं, 6 भेज दूँ?"). The word "cross-sell" is never used. A no is
accepted immediately. The order cannot be read back until the suggestion has been made and
answered; this is checked in code, not left to the model. **On the snapshot day 71 of 97 shops had a suggestion, worth a median
₹608, about 11% of their typical order.**

## 5. When to escalate to a human

| Situation | What happens |
|---|---|
| Retailer asks for a person | Escalation logged, never obstructed; a representative calls back |
| Complaint about an earlier order (wrong quantity, damage, missing items) | Acknowledged first, logged with its type, escalated at high urgency; then asked whether they still want to order |
| Discount, scheme, credit or price negotiation | Nothing promised; escalated to the sales representative; the order can continue at list price |
| Speech not understood more than twice | Offer a callback from a person |
| Retailer upset, or a question outside the agent's scope | Escalated |
| A language we don't take orders in (Punjabi, Urdu; Assamese by voice) | Ask whether Hindi or English works; if not, escalate so a person calls back, with nothing promised about when or in which language |
| Wrong person on the line | Nothing disclosed; call ended and logged |
| "Don't call me again" | Confirmed with the retailer, then recorded permanently; never inferred from "not today" or "no callback" |

Every escalation is a record with a reason, details and urgency, ready for a sales team's queue.
