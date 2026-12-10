import json

import pytest

from app.orders import build_order
from app.tools import BEFORE_VERIFICATION, TOOLS
from tests.helpers import add, confirm, end, open_call, place_order, read_back, retailer_says

R = "R003"  # Hindi mini-mart on distributor D001: P001 134 units, P009 13 (scarce), P012 0


# --- cart versioning ---------------------------------------------------------------------------------
def test_each_change_bumps_the_version_and_replaces_the_line(world):
    s, t = open_call(world, R)
    assert s.cart.version == 0
    assert add(t, "P001", 10)["cart_version"] == 1
    result = add(t, "P001", 15)  # the retailer changes 10 to 15: replace, not add
    assert result["cart_version"] == 2 and result["qty"] == 15
    assert [(l.sku_id, l.qty) for l in s.cart.lines.values()] == [("P001", 15)]
    assert s.cart.total() == 15 * 176
    assert t.dispatch("remove_item", {"sku_id": "P001"})["cart_version"] == 3
    assert not s.cart.lines


def test_remove_unknown_line_is_an_error(world):
    _, t = open_call(world, R)
    assert t.dispatch("remove_item", {"sku_id": "P001"})["error"] == "NOT_IN_CART"


def test_unknown_sku_and_unknown_tool(world):
    _, t = open_call(world, R)
    assert add(t, "P999", 1)["error"] == "UNKNOWN_SKU"
    assert t.dispatch("make_coffee", {})["error"] == "UNKNOWN_TOOL"


# --- stock ---------------------------------------------------------------------------------------------
def test_more_than_available_is_rejected_with_the_available_quantity(world):
    s, t = open_call(world, R)
    result = add(t, "P009", 15)
    assert result["error"] == "STOCK_EXCEEDED" and result["available"] == 13
    assert not s.cart.lines and s.cart.version == 0  # nothing changed
    assert add(t, "P009", 13)["error"] == "ASK_RETAILER_FIRST"  # the agent may not pick 13 for the retailer
    retailer_says(s, "ठीक है, 13 दे दो")
    assert add(t, "P009", 13)["ok"]


def test_out_of_stock_product_offers_in_stock_alternatives(world):
    s, t = open_call(world, R)
    result = add(t, "P012", 2)
    assert result["error"] == "OUT_OF_STOCK" and not s.cart.lines
    alts = result["alternatives"]
    assert alts and all(a["available_units"] > 0 and a["sku_id"] != "P012" for a in alts)
    assert alts[0]["sku_id"] == "P013"  # same product, other pack


def test_raising_a_line_above_stock_keeps_the_old_quantity(world):
    s, t = open_call(world, R)
    add(t, "P009", 10)
    assert add(t, "P009", 14)["error"] == "STOCK_EXCEEDED"
    assert s.cart.lines["P009"].qty == 10


def test_concurrent_calls_cannot_promise_the_same_units(world):
    a, ta = open_call(world, "R003")
    b, tb = open_call(world, "R004")  # same distributor D001
    assert add(ta, "P009", 10)["ok"]
    result = add(tb, "P009", 5)
    assert result["error"] == "STOCK_EXCEEDED" and result["available"] == 3
    end(ta)  # call A ends without an order: its hold is released
    retailer_says(b)
    assert add(tb, "P009", 5)["ok"]


# --- confirmation guard -------------------------------------------------------------------------------
def test_cannot_confirm_without_a_read_back(world):
    _, t = open_call(world, R)
    add(t, "P001", 6)
    assert confirm(t, 1)["error"] == "NOT_READ_BACK"


def test_cannot_confirm_an_empty_order(world):
    _, t = open_call(world, R)
    assert read_back(t)["error"] == "EMPTY_CART"
    assert confirm(t, 0)["error"] == "EMPTY_CART"


def test_change_after_read_back_must_be_read_back_again(world):
    s, t = open_call(world, R)
    add(t, "P001", 6)
    v1 = read_back(t)["cart_version"]
    add(t, "P001", 8)  # the retailer corrects the quantity after the read-back
    assert confirm(t, v1)["error"] == "CART_CHANGED"
    assert confirm(t, s.cart.version)["error"] == "CART_CHANGED"  # new version never read back
    v2 = read_back(t)["cart_version"]
    assert confirm(t, v2)["ok"]
    assert s.order["lines"][0]["qty_units"] == 8


def test_empty_confirmation_text_is_rejected(world):
    _, t = open_call(world, R)
    add(t, "P001", 6)
    v = read_back(t)["cart_version"]
    assert confirm(t, v, text="  ")["error"] == "NO_CONFIRMATION"


# --- the order record ---------------------------------------------------------------------------------
def test_order_record_totals_lost_demand_and_stock(world):
    s, t = open_call(world, R)
    add(t, "P009", 15)  # only 13 available: lost demand of 2
    retailer_says(s, "13 hi de do")
    add(t, "P009", 13)
    add(t, "P001", 12)
    result = place_order(t)
    order = s.order
    assert order["order_id"] == result["order_id"] and order["status"] == "SUBMITTED_TO_OMS"
    assert order["retailer_id"] == R and order["distributor_id"] == "D001"
    assert order["order_value"] == sum(l["qty_units"] * l["unit_price"] for l in order["lines"]) == 13 * 152 + 12 * 176
    assert order["confirmation"]["status"] == "CONFIRMED"
    assert order["confirmation"]["retailer_utterance"] == "Haan, confirm kar do"
    assert order["lost_demand"] == [{"sku_id": "P009", "requested": 15, "fulfilled": 13, "reason": "STOCK_CAP"}]
    assert world.inventory.on_hand("D001", "P009") == 0  # stock deducted
    assert world.inventory.on_hand("D001", "P001") == 134 - 12
    assert world.orders.all() == [order] and (world.out_dir / "orders" / f"{order['order_id']}.json").exists()


def test_order_record_has_its_edit_history_no_discount_and_a_csv_row_per_line(world):
    import csv
    s, t = open_call(world, R)
    add(t, "P001", 10, raw="500 ml ke 10")
    add(t, "P001", 15, raw="nahi, 15 kar do")
    add(t, "P006", 5)
    t.dispatch("remove_item", {"sku_id": "P006"})
    add(t, "P009", 4)
    place_order(t)
    order = s.order
    assert order["discount_applied_inr"] == 0
    assert [(e["action"], e["sku_id"], e["old_qty"], e["new_qty"]) for e in order["edit_history"]] == [
        ("add", "P001", None, 10), ("update", "P001", 10, 15), ("add", "P006", None, 5), ("remove", "P006", 5, 0),
        ("add", "P009", None, 4)]
    assert order["edit_history"][1]["retailer_said"] == "nahi, 15 kar do"
    rows = list(csv.DictReader((world.out_dir / "orders_oms_export.csv").open(encoding="utf-8")))
    assert [(r["sku_id"], r["qty_units"]) for r in rows] == [("P001", "15"), ("P009", "4")]
    assert {r["order_id"] for r in rows} == {order["order_id"]} and rows[0]["distributor_id"] == "D001"
    world.orders.clear()
    assert not (world.out_dir / "orders_oms_export.csv").exists()


def test_order_submit_is_idempotent_per_call_and_version(world):
    s, t = open_call(world, R)
    add(t, "P001", 6)
    place_order(t)
    again = world.orders.submit(build_order(s, "Haan"))
    assert again["order_id"] == s.order["order_id"] and len(world.orders.all()) == 1


def test_order_lines_carry_their_source(world):
    s, t = open_call(world, R)
    brief = s.brief
    suggested = brief["suggested_lines"][0]["sku_id"]
    pitch = brief["cross_sell"]["sku_id"]
    other = next(l["sku_id"] for l in brief["other_purchase_history"] if l["available_units"] > 0)
    for sku in (suggested, pitch, other):
        assert add(t, sku, 1)["ok"]
    place_order(t)
    sources = {l["sku_id"]: l["source"] for l in s.order["lines"]}
    assert sources == {suggested: "recommended", pitch: "cross_sell", other: "retailer_led"}


def test_unusually_large_basket_gets_a_warning(world):
    _, t = open_call(world, R)
    add(t, "P001", 80, large=True)
    add(t, "P010", 5)
    assert "warning" in read_back(t)


# --- identity gate ------------------------------------------------------------------------------------
def test_everything_except_the_whitelist_is_blocked_before_identity_is_verified(world):
    s, t = open_call(world, R, verify=False)
    blocked = [tool["name"] for tool in TOOLS if tool["name"] not in BEFORE_VERIFICATION]
    assert {"search_products", "add_or_update_item", "get_order_summary", "confirm_order", "log_complaint"} <= set(blocked)
    for name in blocked:
        result = t.dispatch(name, {})
        assert result["error"] == "IDENTITY_NOT_VERIFIED", name
        assert "brief" not in result
    assert s.brief is None and not s.verified


def test_wrong_party_gets_no_brief(world):
    s, t = open_call(world, R, verify=False)
    result = t.dispatch("verify_identity", {"is_correct_party": False, "owner_name": ""})
    assert result["verified"] is False and "brief" not in result
    assert s.brief is None and not s.verified
    assert world.records.of_type("wrong_party", R)
    text = json.dumps(result)
    assert "Parachute" not in text and "Saffola" not in text


def test_the_system_prompt_holds_no_retailer_history(world):
    s, _ = open_call(world, R, verify=False)
    text = " ".join(block["text"] for block in s.system)
    assert "Friends Provisions" in text  # the shop name is needed to ask "am I speaking with ...?"
    assert "suggested_qty" not in text and "last_order" not in text


def test_verify_twice_returns_the_brief_only_once_and_remembers_the_owner(world):
    s, t = open_call(world, R)
    result = t.dispatch("verify_identity", {"is_correct_party": True, "owner_name": "Rakesh"})
    assert "brief" not in result and result["owner_name_saved"] == "Rakesh"
    assert s.brief["retailer"]["owner_name"] == "Rakesh"
    assert world.records.memory(R)["owner_name"] == "Rakesh"


# --- quantity understanding through the tool ----------------------------------------------------------
def test_unusual_quantity_needs_a_second_confirmation(world):
    s, t = open_call(world, R)  # Parachute 500 ml: 12 a month, so more than 36 is unusual
    assert add(t, "P001", 50)["error"] == "IMPLAUSIBLE_QTY" and not s.cart.lines
    assert add(t, "P001", 50, large=True)["error"] == "ASK_RETAILER_FIRST"  # the model can't confirm for the retailer
    retailer_says(s, "haan, 50 hi chahiye")
    assert add(t, "P001", 50, large=True)["ok"]


def test_box_and_vague_quantities_are_not_added(world):
    s, t = open_call(world, R)
    assert add(t, "P001", 2, unit="box")["error"] == "NEEDS_UNIT_CLARIFICATION"
    assert add(t, "P001", 0, unit="vague")["error"] == "NEEDS_QUANTITY"
    assert not s.cart.lines


def test_litres_convert_to_packs_through_the_tool(world):
    s, t = open_call(world, R)
    assert add(t, "P006", 10, unit="litre")["qty"] == 10  # 1-litre packs: D001 has 13, so 10 fits
    assert add(t, "P007", 10, unit="litre")["qty"] == 2  # the same 10 litre is 2 packs of the 5-litre SKU
    assert add(t, "P007", 3, unit="litre")["error"] == "NEEDS_UNIT_CLARIFICATION"


def test_same_as_last_uses_the_purchase_history(world):
    s, t = open_call(world, R)
    result = add(t, "P001", 0, unit="same_as_last")
    assert result["qty"] == world.store.history_line(R, "P001").last_qty


# --- robustness ------------------------------------------------------------------------------------------
def test_bad_arguments_are_reported_not_raised(world):
    s, t = open_call(world, R)
    result = t.dispatch("add_or_update_item", {"sku_id": "P001"})  # required fields missing
    assert result["error"] == "BAD_ARGUMENTS"
    assert t.dispatch("get_order_summary", {"nonsense": 1})["error"] == "BAD_ARGUMENTS"
    assert not s.flags


def test_every_tool_call_is_logged(world):
    s, t = open_call(world, R)
    add(t, "P001", 6)
    assert [e["tool"] for e in s.tool_log] == ["verify_identity", "add_or_update_item"]


def test_ended_call_rejects_further_tools(world):
    s, t = open_call(world, R)
    assert end(t)["ended"] and s.ended
    assert read_back(t)["error"] == "CALL_ENDED"
    assert add(t, "P001", 1)["error"] == "CALL_ENDED"


def test_end_call_without_an_order_keeps_a_draft_and_frees_stock(world):
    s, t = open_call(world, R)
    add(t, "P009", 10)
    end(t, "NOT_INTERESTED")
    assert world.records.of_type("draft_order", R) and s.disposition == "NOT_INTERESTED" and s.order is None
    assert world.inventory.available("D001", "P009") == 13  # hold released, nothing deducted
    assert world.orders.all() == []


def test_disposition_is_forced_to_order_placed_when_an_order_exists(world):
    s, t = open_call(world, R)
    add(t, "P001", 6)
    place_order(t)
    end(t, "NOT_INTERESTED")
    assert s.disposition == "ORDER_PLACED"
    assert not world.records.of_type("draft_order")


def test_call_log_is_saved_when_the_call_ends(world):
    s, t = open_call(world, R)
    end(t)
    saved = json.loads((world.out_dir / "calls" / f"{s.call_id}.json").read_text())
    assert saved["call_id"] == s.call_id and saved["ended"]


def test_language_switch_and_callback_validation(world):
    s, t = open_call(world, R)
    assert t.dispatch("set_language", {"language": "English"})["code"] == "en-IN" and s.language.name == "English"
    assert t.dispatch("set_language", {"language": "Klingon"})["error"] == "UNSUPPORTED_LANGUAGE"
    assert t.dispatch("schedule_callback", {"requested_time_text": "later", "resolved_iso_datetime": "soon",
                                            "reason": "busy"})["error"] == "BAD_DATETIME"


def test_tool_schemas_are_strict_and_complete():
    for tool in TOOLS:
        schema = tool["input_schema"]
        assert tool["strict"] is True and schema["additionalProperties"] is False
        assert set(schema["required"]) == set(schema["properties"])
    assert len({t["name"] for t in TOOLS}) == len(TOOLS) == 13


@pytest.mark.parametrize("name, args", [
    ("log_complaint", {"category": "short_delivery", "description": "8 aaye, 12 the", "related_sku_ids": ["P001"],
                       "severity": "low"}),
    ("escalate_to_human", {"reason": "human_requested", "urgency": "p3", "summary": "wants a person"}),
    ("schedule_callback", {"requested_time_text": "kal shaam 5 baje", "resolved_iso_datetime": "2026-11-21T17:00:00+05:30",
                           "reason": "busy"}),
])
def test_no_cross_sell_after_a_complaint_escalation_or_callback(world, name, args):
    s, t = open_call(world, R)
    assert "Do not make the cross-sell suggestion" in t.dispatch(name, args)["instruction"]
