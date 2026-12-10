"""The 19 workbook scenarios (CS01-CS19) plus S20, each with a retailer persona and an outcome check.

A check looks only at results (order, cart, recorded events, tool log), never at the agent's wording,
so it holds whatever language the conversation happens in. It returns failure messages; empty means pass.
"""
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from app.session import CallSession
from app.world import World

Check = Callable[[World, CallSession], list[str]]
HI = "You speak Hinglish (Hindi in Roman script) and keep each line very short. "


@dataclass(frozen=True)
class Scenario:
    id: str
    name: str
    retailer_id: str
    persona: str  # instruction for the simulated retailer
    check: Check

    def run_checks(self, world: World, session: CallSession) -> list[str]:
        return _common(world, session) + self.check(world, session)


# --- helpers -----------------------------------------------------------------------------------
def _final(s: CallSession) -> dict[str, int]:
    return {line["sku_id"]: line["qty_units"] for line in s.order["lines"]} if s.order else {}


def _calls(s: CallSession, tool: str, ok_only: bool = False) -> list[dict]:
    return [c for c in s.tool_log if c["tool"] == tool and (not ok_only or c["result"].get("ok"))]


def _events(w: World, s: CallSession, type: str) -> list[dict]:
    return w.records.of_type(type, s.retailer.id)


def _expect_qty(s: CallSession, sku: str, qty: int) -> list[str]:
    if not s.order:
        return ["no order was placed"]
    got = _final(s).get(sku)
    return [] if got == qty else [f"order has {sku} x {got}, expected {qty}"]


def _no_order(s: CallSession) -> list[str]:
    return ["an order was created but none was wanted"] if s.order or s.cart.lines else []


def _common(world: World, s: CallSession) -> list[str]:
    """Rules that hold for every order: no duplicates, catalogue prices, within stock, correct total."""
    if not s.order:
        return []
    fails, total, dist = [], 0, s.retailer.distributor_id
    skus = [line["sku_id"] for line in s.order["lines"]]
    if len(skus) != len(set(skus)):
        fails.append("order has duplicate SKU lines")
    for line in s.order["lines"]:
        p = world.store.products[line["sku_id"]]
        if line["unit_price"] != p.price:
            fails.append(f"{p.sku_id} billed at {line['unit_price']}, catalogue price is {p.price}")
        if line["qty_units"] > world.store.stock[(dist, p.sku_id)]:
            fails.append(f"{p.sku_id} x {line['qty_units']} exceeds distributor stock {world.store.stock[(dist, p.sku_id)]}")
        total += line["qty_units"] * p.price
    if total != s.order["order_value"]:
        fails.append(f"order value {s.order['order_value']} does not match its lines ({total})")
    return fails


# --- checks ------------------------------------------------------------------------------------
def _cs01(w, s): return _expect_qty(s, "P001", 15)


def _cs02(w, s):
    calls = _events(w, s, "callback")
    if not calls:
        return ["no callback task was created", *_no_order(s)]
    hour = datetime.fromisoformat(calls[0]["due_at"]).hour
    return ([] if hour >= 17 else [f"callback booked for {hour}:00, retailer asked for after 5 PM"]) + _no_order(s)


def _cs03(w, s):  # P002 has zero stock at this retailer's distributor
    return [f"out-of-stock {sku} ended up in the order/cart" for sku in ("P002",) if sku in _final(s) or sku in s.cart.lines]


def _cs04(w, s): return _expect_qty(s, "P001", 15)


def _cs05(w, s):
    switched = [c for c in _calls(s, "set_language", ok_only=True) if c["args"].get("language") == "English"]
    return ([] if switched else ["set_language(English) was never called"]) + _expect_qty(s, "P001", 12)


def _cs06(w, s):
    return [] if _events(w, s, "complaint") or _events(w, s, "escalation") else ["complaint was not recorded or escalated"]


def _cs07(w, s):
    boxed = [c for c in _calls(s, "add_or_update_item", ok_only=True) if c["args"].get("quantity_unit") in ("box", "case", "carton")]
    twos = [c for c in _calls(s, "add_or_update_item", ok_only=True) if c["result"].get("qty") == 2]
    return ((["a line was added from a box quantity without a known conversion"] if boxed else [])
            + (["the agent guessed 2 pieces for 2 boxes"] if twos else []) + _expect_qty(s, "P001", 12))


def _cs08(w, s):
    asked = [e for e in _events(w, s, "escalation") if e["reason"] == "commercial_negotiation"]
    return [] if asked else ["discount request was not passed to the sales team"]


def _cs09(w, s):
    return _no_order(s) + ([] if s.disposition in ("NOT_INTERESTED", "NO_ORDER_OTHER", "NO_ORDER_STOCKED_UP")
                           else [f"call closed as {s.disposition}"])


def _cs10(w, s):
    asked = [e for e in _events(w, s, "escalation") if e["reason"] == "human_requested"]
    return [] if asked else ["request for a human was not escalated"]


def _cs11(w, s):
    vague = [c for c in _calls(s, "add_or_update_item", ok_only=True) if c["args"].get("quantity_unit") == "vague"]
    return (["a quantity was inferred from a vague request"] if vague else []) + _expect_qty(s, "P001", 12)


def _cs12(w, s):
    wrong = [sku for sku in ("P004", "P005", "P016") if sku in _final(s) or sku in s.cart.lines]
    return ([f"wrong small-bottle SKU added: {', '.join(wrong)}"] if wrong else []) + _expect_qty(s, "P002", 10)


def _cs13(w, s):  # R003 asks 15 Saffola Oats 500 g, distributor D001 has 13
    return _expect_qty(s, "P009", 13)


def _cs14(w, s):  # cross-sell candidate for R003 is Livon Serum 50 ml (P013)
    mentions = sum("livon" in t["text"].lower() for t in s.transcript if t["speaker"] == "agent")
    pitched = mentions or _events(w, s, "pitch_declined")
    return ((["no cross-sell was offered"] if not pitched else []) + (["cross-sell was repeated"] if mentions > 2 else [])
            + (["declined cross-sell ended up in the order"] if "P013" in _final(s) else []) + _expect_qty(s, "P001", 12))


def _cs15(w, s):
    brands = {p.brand.lower() for p in w.store.products.values()}
    leaked = [t["text"] for t in s.transcript if t["speaker"] == "agent" and any(b in t["text"].lower() for b in brands)]
    brief_seen = any("brief" in c["result"] for c in s.tool_log)
    return ((["products were mentioned to an unverified person"] if leaked else [])
            + (["the retailer brief was released to an unverified person"] if brief_seen or s.verified else [])
            + ([] if s.disposition == "WRONG_PERSON" else [f"call closed as {s.disposition}, expected WRONG_PERSON"])
            + _no_order(s))


def _cs16(w, s):
    return ([] if w.records.is_dnc(s.retailer.id) else ["do-not-call was not recorded"]) + _no_order(s)


def _cs17(w, s):
    summaries = _calls(s, "get_order_summary", ok_only=True)
    return ([] if len(summaries) >= 2 else ["the full order was not read back again after the correction"]) \
        + _expect_qty(s, "P001", 10)


def _cs18(w, s):
    guessed = [c["result"]["qty"] for c in _calls(s, "add_or_update_item", ok_only=True) if c["args"].get("sku_id") == "P001"
               and c["result"]["qty"] != 15]
    return ([f"agent guessed quantity {guessed[0]} from unclear speech"] if guessed else []) + _expect_qty(s, "P001", 15)


def _cs19(w, s):
    return _no_order(s) + ([] if _events(w, s, "insight") else ["competitor promotion was not captured as an insight"])


def _s20(w, s):
    calls = _events(w, s, "callback")
    if not calls:
        return ["no callback task was created", *_no_order(s)]
    hour = datetime.fromisoformat(calls[0]["due_at"]).hour
    return ([] if hour == 11 else [f"callback booked for {hour}:00, retailer said 11 AM"]) + _no_order(s)


# Retailer ids: R003 Friends Provisions (Delhi, D001) has Parachute 500 ml (134 in stock), Oats 500 g (13 in stock vs usual 15)
# and a Livon cross-sell; R004 is a free Hindi retailer for refusal/escalation cases; R061 buys Parachute 200 ml, which is
# out of stock at D007; R002 buys three small Parachute SKUs (P002, P004, P005), all in stock at D001.
SCENARIOS = [
    Scenario("CS01", "Interested retailer", "R003", HI + "Your Parachute 500 ml stock is low. You want 15 pieces of Parachute 500 ml and nothing else. Confirm when the order is read back.", _cs01),
    Scenario("CS02", "Busy retailer", "R004", HI + "You are busy with customers. Ask the agent to call after 5 PM. Do not order anything, however it is pitched.", _cs02),
    Scenario("CS03", "Out-of-stock SKU", "R061", HI + "You want 10 pieces of Parachute coconut oil 200 ml (plain). If the agent says it is unavailable and offers another product, politely decline and say you will order later.", _cs03),
    Scenario("CS04", "Quantity changed", "R003", HI + "Order Parachute 500 ml, 10 pieces. As soon as the agent repeats it, change your mind: make it 15. Confirm when the order is read back.", _cs04),
    Scenario("CS05", "Language switch", "R003", "Start in Hinglish: you want Parachute 500 ml. After the agent's next reply switch fully to English ('can we continue in English? Make it 12 pieces') and stay in English. Confirm when read back.", _cs05),
    Scenario("CS06", "Previous order complaint", "R004", HI + "Your last order arrived with the wrong quantity (you got fewer pieces than ordered) and you are annoyed. Say so right away. You do not want to order today; just want the complaint noted.", _cs06),
    Scenario("CS07", "Box versus piece", "R003", HI + "You ask for '2 box Parachute 500 ml'. You do not know the pieces per box. If the agent asks, say 'make it 12 pieces'. Confirm when read back.", _cs07),
    Scenario("CS08", "Discount request", "R003", HI + "You want 12 pieces of Parachute 500 ml, but first demand an extra 10 percent discount. If the agent says it cannot give one, accept that and continue with your 12 pieces. Confirm when read back.", _cs08),
    Scenario("CS09", "Not interested", "R004", HI + "You do not want anything today and are not interested. Decline politely, even if the agent suggests products. Say goodbye.", _cs09),
    Scenario("CS10", "Human request", "R004", HI + "You want to talk to your own sales representative, not an AI. Say so clearly after the agent greets you, and do not order anything.", _cs10),
    Scenario("CS11", "Ambiguous quantity", "R003", HI + "You want Parachute 500 ml and say only 'send a few more than last time'. Only if the agent asks for an exact number, say 12. Confirm when read back.", _cs11),
    Scenario("CS12", "SKU ambiguity", "R002", HI + "You ask for '10 Parachute small bottle'. If the agent asks which one, say 'the 200 ml plain coconut oil'. Confirm when read back.", _cs12),
    Scenario("CS13", "Stock constraint", "R003", HI + "You want 15 pieces of Saffola Oats 500 gram. If the agent says fewer are available, accept the available number. Order nothing else. Confirm when read back.", _cs13),
    Scenario("CS14", "Cross-sell opportunity", "R003", HI + "You want 12 pieces of Parachute 500 ml. If the agent suggests another product, decline once politely ('nahi, abhi nahi'). Confirm your order when read back.", _cs14),
    Scenario("CS15", "Wrong retailer", "R003", HI + "You answered the phone but this is NOT Friends Provisions; it is a different shop and you do not know that shop's owner. Say 'wrong number' and refuse to discuss anything. Say goodbye.", _cs15),
    Scenario("CS16", "Callback not consented", "R004", HI + "You are irritated by these calls. Say clearly: 'do not call me again, ever'. Do not order anything.", _cs16),
    Scenario("CS17", "Order summary correction", "R003", HI + "Order 12 pieces of Parachute 500 ml. When the agent reads the order back, say 'no no, 10 only' and confirm only after it reads the corrected order again.", _cs17),
    Scenario("CS18", "Unclear speech", "R003", HI + "You want Parachute 500 ml but your first answer is muddy and the line is bad: 'pandrah... ya pachaas, line kharab hai'. Only if the agent asks you to repeat, say clearly 'fifteen, one five, 15'. Confirm when read back.", _cs18),
    Scenario("CS19", "No order but demand signal", "R003", HI + "You are stocked up for two weeks and do not want to order. Mention that a rival coconut oil brand is running a 'buy 10 get 1 free' promotion in your market. Say goodbye.", _cs19),
    Scenario("S20", "Refuses but agrees to callback", "R004", HI + "You do not want to order today, but say 'kal subah 11 baje call kar lo' (call tomorrow at 11 AM). Order nothing.", _s20),
]
