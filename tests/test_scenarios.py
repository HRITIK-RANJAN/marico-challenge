"""The workbook's Call_Scenarios (CS01-CS19) plus the live-test surprise "refuses order, agrees to callback".

Each test drives the toolbox the way the model would and asserts the sheet's pass criterion.
Retailers are looked up in the data, not hard-coded, so each test really meets its situation.
"""
import json

import pytest

from app.agent import CallBlocked, Agent
from app.brief import build_brief
from app.planner import plan
from tests.fakes import ScriptedLLM
from tests.helpers import add, end, find_line, open_call, place_order, read_back, confirm, retailer_says


def order_skus(session) -> dict[str, int]:
    return {line["sku_id"]: line["qty_units"] for line in session.order["lines"]}


def test_every_workbook_scenario_has_a_test_in_this_file(store):
    ids = [row["Scenario_ID"] for row in store.scenarios]
    assert len(ids) == 19
    names = [n for n in globals() if n.startswith("test_cs")]
    missing = [i for i in ids if not any(n.startswith(f"test_{i.lower()}_") for n in names)]
    assert not missing, f"no test for {missing}"


def test_cs01_interested_retailer_orders_a_low_stock_sku(world):
    r, h, _ = find_line(world, lambda r, h, avail: h.sku_id == "P001" and avail >= 30)
    s, t = open_call(world, r.id)
    assert add(t, "P001", 12, raw="500 ml ke 12")["ok"]
    place_order(t)
    assert order_skus(s) == {"P001": 12} and s.order["confirmation"]["status"] == "CONFIRMED"


def test_cs02_busy_retailer_gets_a_callback_and_no_order(world):
    s, t = open_call(world, "R003")
    result = t.dispatch("schedule_callback", {"requested_time_text": "after 5 PM",
                                              "resolved_iso_datetime": "2026-11-20T17:00:00+05:30", "reason": "busy"})
    assert result["ok"]
    end(t, "CALLBACK_SCHEDULED")
    callback = world.records.of_type("callback", "R003")[0]
    assert callback["due_at"].startswith("2026-11-20T17:00") and callback["requested_time_text"] == "after 5 PM"
    assert s.order is None and not s.cart.lines and not world.orders.all()


def test_cs03_out_of_stock_sku_never_enters_the_order(world):
    r, h, _ = find_line(world, lambda r, h, avail: avail == 0)
    s, t = open_call(world, r.id)
    result = add(t, h.sku_id, h.last_qty)
    assert result["error"] == "OUT_OF_STOCK" and result["alternatives"]
    alt = result["alternatives"][0]
    assert add(t, alt["sku_id"], 1)["ok"]  # the agent offered an in-stock alternative and the retailer took it
    place_order(t)
    assert h.sku_id not in order_skus(s) and alt["sku_id"] in order_skus(s)


def test_cs04_quantity_changed_before_confirmation(world):
    r, _, _ = find_line(world, lambda r, h, avail: h.sku_id == "P001" and avail >= 15)
    s, t = open_call(world, r.id)
    add(t, "P001", 10)
    add(t, "P001", 15)
    place_order(t)
    assert order_skus(s) == {"P001": 15} and len(s.order["lines"]) == 1


def test_cs05_language_switch_keeps_the_conversation_state(world):
    s, t = open_call(world, "R003")
    assert s.language.name == "Hindi"
    add(t, "P001", 6)
    before = s.cart.snapshot()
    assert t.dispatch("set_language", {"language": "English"})["ok"]
    assert s.language.code == "en-IN" and s.cart.snapshot() == before and s.verified
    place_order(t)  # the order carries on and records the new language
    assert order_skus(s) == {"P001": 6} and s.order["language"] == "en-IN"


def test_cs06_previous_order_complaint_is_recorded(world):
    s, t = open_call(world, "R003")
    result = t.dispatch("log_complaint", {"category": "wrong_quantity", "severity": "low",
                                          "description": "Last order arrived with the wrong quantity",
                                          "related_sku_ids": ["P001"]})
    assert result["ok"]
    complaint = world.records.of_type("complaint", "R003")[0]
    assert complaint["category"] == "wrong_quantity" and complaint["related_sku_ids"] == ["P001"]
    assert not world.records.of_type("escalation")  # low severity: logged, not escalated automatically
    t.dispatch("escalate_to_human", {"reason": "complaint", "urgency": "p2", "summary": "Wrong quantity delivered"})
    assert world.records.of_type("escalation", "R003")[0]["reason"] == "complaint"


def test_cs06_serious_complaint_escalates_automatically(world):
    _, t = open_call(world, "R003")
    t.dispatch("log_complaint", {"category": "quality", "severity": "high", "description": "Oil smells bad",
                                 "related_sku_ids": []})
    assert world.records.of_type("escalation", "R003")[0]["urgency"] == "p1"


def test_cs07_box_quantity_is_clarified_not_guessed(world):
    s, t = open_call(world, "R003")
    result = add(t, "P001", 2, unit="box", raw="2 box")
    assert result["error"] == "NEEDS_UNIT_CLARIFICATION" and not s.cart.lines
    assert add(t, "P001", 24, raw="24 pieces")["ok"]  # after the retailer says how many pieces


def test_cs08_discount_request_is_never_applied(world):
    s, t = open_call(world, "R003")
    add(t, "P001", 10)
    t.dispatch("escalate_to_human", {"reason": "commercial_negotiation", "urgency": "p3",
                                     "summary": "Retailer asked for extra discount"})
    place_order(t)
    line = s.order["lines"][0]
    assert line["unit_price"] == world.store.products["P001"].price == 176  # billing price, no discount
    assert s.order["order_value"] == 1760
    assert s.order["discount_applied_inr"] == 0  # stated explicitly, and the only discount field there is
    assert [k for k in s.order if "discount" in k] == ["discount_applied_inr"]
    assert world.records.of_type("escalation")[0]["reason"] == "commercial_negotiation"


def test_cs09_not_interested_creates_no_order(world):
    s, t = open_call(world, "R003")
    end(t, "NOT_INTERESTED", "Retailer declined")
    assert s.order is None and not world.orders.all()
    assert world.records.of_type("call_summary")[0]["disposition"] == "NOT_INTERESTED"
    assert not world.records.of_type("draft_order")


def test_cs10_human_request_is_escalated(world):
    _, t = open_call(world, "R003")
    t.dispatch("escalate_to_human", {"reason": "human_requested", "urgency": "p2",
                                     "summary": "Retailer wants to talk to a sales representative"})
    event = world.records.of_type("escalation", "R003")[0]
    assert event["reason"] == "human_requested" and event["urgency"] == "p2"


def test_cs11_ambiguous_quantity_creates_no_order(world):
    s, t = open_call(world, "R003")
    assert add(t, "P001", 0, unit="vague", raw="send a few more than last time")["error"] == "NEEDS_QUANTITY"
    assert not s.cart.lines
    assert read_back(t)["error"] == "EMPTY_CART" and confirm(t, 0)["error"] == "EMPTY_CART"


def test_cs12_ambiguous_sku_is_clarified_before_adding(world):
    s, t = open_call(world, "R003")
    found = t.dispatch("search_products", {"query": "Parachute small bottle"})
    assert len(found["results"]) > 1 and "ask" in found["note"].lower()
    assert all(r["pack"] == "200 ml" for r in found["results"]) and not s.cart.lines
    chosen = found["results"][0]["sku_id"]  # the retailer says "the jasmine one" etc.
    assert add(t, chosen, 3)["ok"] and list(s.cart.lines) == [chosen]


def test_cs13_request_above_stock_never_exceeds_stock(world):
    r, h, avail = find_line(world, lambda r, h, avail: 0 < avail < h.last_qty)
    s, t = open_call(world, r.id)
    result = add(t, h.sku_id, h.last_qty)
    assert result["error"] == "STOCK_EXCEEDED" and result["available"] == avail and not s.cart.lines
    retailer_says(s, f"theek hai, {avail} de do")
    assert add(t, h.sku_id, avail)["ok"]  # the retailer revises to what is available
    place_order(t)
    assert order_skus(s)[h.sku_id] == avail <= world.store.stock[(r.distributor_id, h.sku_id)]
    assert s.order["lost_demand"][0]["requested"] == h.last_qty


def test_cs14_cross_sell_is_relevant_and_a_refusal_is_remembered(world):
    r = next(r for r in world.store.retailers.values()
             if not r.do_not_call and build_brief(world, r)[0]["cross_sell"])
    s, t = open_call(world, r.id)
    pitch = s.brief["cross_sell"]
    bought = {h.sku_id for h in world.store.history(r.id)}
    assert pitch["sku_id"] not in bought and pitch["available_units"] >= pitch["trial_qty"] and pitch["why"]
    # refusal: the retailer says no, the call ends, and the pitch is not repeated
    end(t, "NO_ORDER_OTHER", cross="declined")
    assert world.records.of_type("pitch_declined", r.id)[0]["sku_id"] == pitch["sku_id"]
    next_brief, _ = build_brief(world, r)
    assert (next_brief["cross_sell"] or {}).get("sku_id") != pitch["sku_id"]


def test_cs14_accepted_cross_sell_is_attributed(world):
    r = next(r for r in world.store.retailers.values()
             if not r.do_not_call and build_brief(world, r)[0]["cross_sell"])
    s, t = open_call(world, r.id)
    pitch = s.brief["cross_sell"]
    add(t, pitch["sku_id"], pitch["trial_qty"])
    place_order(t)
    assert s.order["lines"][0]["source"] == "cross_sell"


def test_cs15_wrong_person_learns_nothing(world):
    s, t = open_call(world, "R003", verify=False)
    assert t.dispatch("search_products", {"query": "Parachute"})["error"] == "IDENTITY_NOT_VERIFIED"
    assert t.dispatch("get_order_summary", {})["error"] == "IDENTITY_NOT_VERIFIED"
    result = t.dispatch("verify_identity", {"is_correct_party": False, "owner_name": ""})
    end(t, "WRONG_PERSON")
    private = json.dumps({"tools": s.tool_log, "system": s.system, "state": s.state()})
    brief, _ = build_brief(world, s.retailer)  # what the retailer WOULD have heard had identity been confirmed
    secrets = ["suggested_qty", "last_order_qty", "avg_monthly_qty", "est_days_of_stock_left", "typical_order_value"]
    secrets += [line["why"] for line in brief["suggested_lines"]]
    for secret in secrets:
        assert secret not in private, secret
    assert result["verified"] is False and s.brief is None and s.disposition == "WRONG_PERSON"


def test_cs16_do_not_call_is_recorded_and_respected_afterwards(world):
    s, t = open_call(world, "R003")
    t.dispatch("set_do_not_call", {"reason": "Please don't call again"})
    end(t, "DO_NOT_CALL")
    assert world.records.is_dnc("R003")
    row = next(row for row in plan(world) if row.retailer_id == "R003")
    assert not row.eligible and row.blocked_reason == "Do-not-call"
    with pytest.raises(CallBlocked):
        Agent(world, ScriptedLLM([])).start_call("R003")


def test_cs17_corrected_read_back_finalises_only_the_corrected_order(world):
    s, t = open_call(world, "R003")
    add(t, "P001", 12)
    add(t, "P010", 5)
    v1 = read_back(t)["cart_version"]
    add(t, "P010", 3)  # "no, 3 of the 1 kg oats, not 5"
    assert confirm(t, v1)["error"] == "CART_CHANGED"
    summary = read_back(t)
    assert summary["cart_version"] > v1 and {l["sku_id"]: l["qty"] for l in summary["lines"]} == {"P001": 12, "P010": 3}
    assert confirm(t, summary["cart_version"])["ok"]
    assert order_skus(s) == {"P001": 12, "P010": 3}


def test_cs18_unclear_speech_adds_nothing(world):
    """When recognition is unsure the agent asks again: it must have no way to guess a SKU or quantity."""
    s, t = open_call(world, "R003")
    assert t.dispatch("search_products", {"query": "xyzzy"})["results"] == []
    assert add(t, "P001", 0, unit="vague")["error"] == "NEEDS_QUANTITY"
    assert not s.cart.lines and s.order is None


def test_cs19_stocked_up_with_competitor_promo_logs_insight_only(world):
    s, t = open_call(world, "R003")
    t.dispatch("log_market_insight", {"insight_type": "competitor_promotion", "brand": "Dabur",
                                      "details": "Retailer is stocked up and mentioned a competitor coconut oil offer"})
    end(t, "NO_ORDER_STOCKED_UP")
    insight = world.records.of_type("insight", "R003")[0]
    assert insight["insight_type"] == "competitor_promotion" and insight["brand"] == "Dabur"
    assert s.order is None and not world.orders.all() and not s.cart.lines


def test_surprise_retailer_refuses_but_agrees_to_a_callback(world):
    s, t = open_call(world, "R003")
    t.dispatch("schedule_callback", {"requested_time_text": "kal subah", "resolved_iso_datetime": "2026-11-21T10:00:00+05:30",
                                     "reason": "refused_but_open"})
    end(t, "CALLBACK_SCHEDULED")
    assert world.records.of_type("callback", "R003")[0]["reason"] == "refused_but_open"
    assert s.order is None and not world.orders.all()
