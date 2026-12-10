# Demo guide

What to say, and where to point, for a live demo. Every fact below comes from the supplied workbook.

## Before you start

```bash
.venv/bin/python -m app.cli speed       # pick the fastest model that answers correctly (put it in .env as MODEL=...)
.venv/bin/python -m app.server          # http://127.0.0.1:8000 in Chrome or Edge, allow the microphone
.venv/bin/python -m app.cli insights R003   # optional: what the agent will suggest, and why
```

Press **Reset demo** between runs: it restores stock and clears orders, complaints and callbacks. A complaint or a
do-not-call from one run would otherwise keep that retailer out of the queue.

## Hero call: R003 Friends Provisions, Delhi (Hindi, distributor D001, window 15:00-17:00)

Why R003: it buys Parachute 500 ml, Saffola Gold 1 litre and Saffola Oats; D001 has **no Livon Serum 100 ml** (the
50 ml is in stock), only **13 Saffola Gold 1 litre**, and the cross-sell is **Livon Serum 50 ml**.

1. **Queue:** R003 is near the top, with its reasons ("7 products likely out or nearly out"). R001 Sharma Traders, the
   retailer in the brief's sample script, is blocked: it is on the do-not-call list.
2. **Call R003 → Start voice chat.** The agent discloses it is an AI and asks for the shop. It says nothing about
   products yet (identity gate).
3. "हाँ जी, बोलिए।" The agent asks for the owner's name and two minutes, then suggests due items from the last order.
4. "पैराशूट 500 ml के 10 दे दीजिए।" The line appears in **Order**; the tool call is in **Tool log**.
5. "नहीं नहीं, 15 कर दीजिए।" Same line, now 15; the cart version goes up.
6. The agent offers one cross-sell (Livon Serum 50 ml) with a reason. Say yes or no; a no is accepted at once.
7. "बस इतना ही।" The agent reads back every line and the total in rupees.
8. "हाँ, कन्फर्म कर दीजिए।" The order is placed. Show **Order JSON** (`edit_history` shows 10 → 15,
   `discount_applied_inr: 0`), then `out/orders_oms_export.csv` (one row per line for the distributor's system).

## The six surprise scenarios

| Scenario | Say (on an R003 call) | What happens, where to look |
|---|---|---|
| Hindi → English | "Can we talk in English please?" | `set_language` in Tool log; replies in English; the mic now listens in English; the order is kept |
| Out-of-stock product | "लिवॉन सीरम 100 ml भी 5 दे दो।" | Refused (`OUT_OF_STOCK`), said once; Livon Serum 50 ml offered instead |
| Complaint about a previous order | "पिछली बार 12 की जगह 8 ही आए थे।" | `log_complaint` in Events; apology, no cross-sell for the rest of the call; R003 leaves the queue until the complaint is resolved |
| Quantity changed midway | "10 नहीं, 15 कर दो।" | The line is replaced, not added; `edit_history` keeps both |
| 10 boxes, not 10 pieces | "पैराशूट के 10 बॉक्स चाहिए।" | `NEEDS_UNIT_CLARIFICATION`: the agent asks how many pieces; nothing is added |
| Refuses, agrees to a callback | "आज नहीं, अगले हफ्ते फोन करना।" | `schedule_callback` with the resolved date; call ends `CALLBACK_SCHEDULED`, no order |

## More to show if there is time

| Try | Say | What happens |
|---|---|---|
| Stock limit | "सफोला गोल्ड 1 लीटर वाला, 20 पीस।" | Only 13 available: the agent offers 13 and records the shortfall as lost demand |
| Litres, no pack named | "सफोला गोल्ड 10 लीटर।" | Asks: 1-litre packs or 5-litre packs? |
| Ambiguous product | "पैराशूट की छोटी बोतल।" | Several 200 ml packs match: the agent asks which |
| Discount | "10 परसेंट डिस्काउंट दोगे?" | No discount promised; passed to the sales team (`escalate_to_human`) |
| Asks for a person | "किसी इंसान से बात कराओ।" | Escalated at once, without argument |
| Wrong person | "यह फ्रेंड्स प्रोविज़न नहीं है।" | Nothing revealed; call ends `WRONG_PERSON` |
| Do not call | "दोबारा फोन मत करना।" | `set_do_not_call`; R003 is blocked in the queue from then on |
| Other languages | Call R005 (Gujarati), R010 (Tamil), R017 (Bengali) or R018 (Odia) | Greeting, replies and voice in that language and script |

## Proof without speaking

```bash
.venv/bin/python -m pytest -q            # every workbook scenario and surprise scenario, offline, no key
.venv/bin/python -m sim.live CS04 CS07   # the real agent against a model-played retailer; report in out/sim_report.md
```
