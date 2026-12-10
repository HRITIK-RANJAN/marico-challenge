from datetime import datetime

import pytest

from app import config
from app.planner import in_window, plan
from app.recommend import cross_sell, declined_recently, replenishment, substitutes

NOW = datetime(2026, 11, 20, 15, 30)  # inside R003's 15:00-17:00 window


# --- replenishment ----------------------------------------------------------------------------
def test_replenishment_respects_stock_moq_and_basket_for_every_retailer(world):
    store, inv = world.store, world.inventory
    for r in store.retailers.values():
        picks = replenishment(store, inv, r)
        limit = config.MAX_PROACTIVE_LINES_HIGH if r.segment == "High" else config.MAX_PROACTIVE_LINES
        assert len(picks) <= limit
        assert len({s.sku_id for s in picks}) == len(picks)
        for s in picks:
            p = store.products[s.sku_id]
            avail = inv.available(r.distributor_id, s.sku_id)
            assert store.history_line(r.id, s.sku_id), "only products the retailer already buys"
            assert avail > 0, f"{r.id} {s.sku_id} is out of stock"
            assert p.moq <= s.qty <= avail
            assert s.value == s.qty * p.price
            if inv.is_scarce(r.distributor_id, s.sku_id):
                h = store.history_line(r.id, s.sku_id)
                assert s.qty <= inv.fair_share(r.distributor_id, s.sku_id, h.avg_monthly)
        if len(picks) > 1:
            assert sum(s.value for s in picks) <= config.BASKET_MAX_VS_TOV * r.typical_order_value


def test_replenishment_quantity_is_capped_by_recent_orders(world):
    store = world.store
    for r in store.retailers.values():
        for s in replenishment(store, world.inventory, r):
            h = store.history_line(r.id, s.sku_id)
            assert s.qty <= -(-config.QTY_CAP_FACTOR * max(h.last_qty, h.prev_qty) // 1)


def test_replenishment_worked_example_from_the_design(world):
    """R003 / Parachute 500 ml: 12 a month, orders every 12 days, shelf empty -> 7 (design 7.3)."""
    picks = {s.sku_id: s for s in replenishment(world.store, world.inventory, world.store.retailers["R003"])}
    assert picks["P001"].qty == 7
    assert picks["P009"].qty <= 6  # Saffola Oats 500 g is scarce at D001: capped by fair share, not by the 15 she used to take


def test_replenishment_skips_products_that_are_out_of_stock(world):
    r = world.store.retailers["R003"]
    world.inventory.hold("D001", "P001", "other-call", world.inventory.on_hand("D001", "P001"))
    assert "P001" not in {s.sku_id for s in replenishment(world.store, world.inventory, r)}


# --- cross-sell -----------------------------------------------------------------------------------
def test_cross_sell_is_always_new_in_stock_and_not_declined(world):
    store, inv = world.store, world.inventory
    found = 0
    for r in store.retailers.values():
        bought = {h.sku_id for h in store.history(r.id)}
        pitch = cross_sell(store, inv, r)
        if pitch is None:
            continue
        found += 1
        assert pitch.sku_id not in bought
        assert 1 <= pitch.qty <= inv.available(r.distributor_id, pitch.sku_id)
        assert pitch.value == pitch.qty * store.products[pitch.sku_id].price
        assert pitch.reason and pitch.reason_code.startswith("XSELL_")
        # a declined product is never offered again
        again = cross_sell(store, inv, r, declined={pitch.sku_id})
        assert again is None or again.sku_id != pitch.sku_id
    assert found > 40  # roughly half the retailers have a relevant, deliverable pitch


def test_cross_sell_skips_unavailable_products(world):
    r = world.store.retailers["R003"]
    pitch = cross_sell(world.store, world.inventory, r)
    assert pitch is not None
    world.inventory.hold(r.distributor_id, pitch.sku_id, "other-call", world.inventory.on_hand(r.distributor_id, pitch.sku_id))
    again = cross_sell(world.store, world.inventory, r)
    assert again is None or again.sku_id != pitch.sku_id


def test_cross_sell_falls_through_to_the_brands_other_pack_when_the_favourite_is_out(world):
    """Regression: R032 (D004) lists Livon but never bought it. The favourite, Livon 50 ml, has 0 units there; 100 ml has 45."""
    r = world.store.retailers["R032"]
    assert world.inventory.available("D004", "P013") == 0 and world.inventory.available("D004", "P012") > 0
    pitch = cross_sell(world.store, world.inventory, r)
    assert pitch is not None and pitch.sku_id == "P012"


def test_stated_preference_never_bought_is_pitched_first(world):
    """A retailer who lists a brand as preferred but never bought it gets that brand (design 7.2, priority 1)."""
    store = world.store
    for r in store.retailers.values():
        bought_brands = {store.products[h.sku_id].brand for h in store.history(r.id)}
        gap = [b for b in r.brands if b not in bought_brands]
        pitch = cross_sell(store, world.inventory, r)
        if gap and pitch and pitch.reason_code == "XSELL_PREFERRED_BRAND":
            assert store.products[pitch.sku_id].brand in gap


def test_declined_pitches_expire_after_the_cooldown(world):
    r = world.store.retailers["R003"]
    world.records.add("pitch_declined", "R003", "C1", sku_id="P013", date="2026-11-01")
    assert declined_recently(world.records, r) == {"P013"}
    world.records.add("pitch_declined", "R003", "C2", sku_id="P014", date="2026-09-01")
    assert declined_recently(world.records, r) == {"P013"}  # the September one is older than 30 days


# --- substitutes ----------------------------------------------------------------------------------
def test_substitutes_are_in_stock_and_closest_first(world):
    r = world.store.retailers["R003"]
    subs = substitutes(world.store, world.inventory, r, "P012")  # Livon Serum 100 ml: out of stock at D001
    assert 1 <= len(subs) <= 2
    assert subs[0].sku_id == "P013"  # same product, other pack
    assert all(world.inventory.available("D001", p.sku_id) > 0 and p.sku_id != "P012" for p in subs)


def test_substitutes_work_for_every_out_of_stock_pair(world):
    store, inv = world.store, world.inventory
    for (dist, sku), units in store.stock.items():
        if units:
            continue
        r = next(r for r in store.retailers.values() if r.distributor_id == dist)
        for p in substitutes(store, inv, r, sku, limit=3):
            assert inv.available(dist, p.sku_id) > 0 and p.sku_id != sku


# --- planner --------------------------------------------------------------------------------------
def test_in_window_boundaries():
    assert in_window("15:00-17:00", datetime(2026, 11, 20, 15, 0))
    assert in_window("15:00-17:00", datetime(2026, 11, 20, 16, 59))
    assert not in_window("15:00-17:00", datetime(2026, 11, 20, 17, 0))
    assert not in_window("15:00-17:00", datetime(2026, 11, 20, 9, 0))


def rows_by_id(world, now=NOW):
    return {row.retailer_id: row for row in plan(world, now)}


def test_do_not_call_retailers_are_blocked(world):
    rows = rows_by_id(world)
    for rid in ("R001", "R025", "R082"):
        assert not rows[rid].eligible and rows[rid].blocked_reason == "Do-not-call"


def test_dnc_recorded_during_a_call_blocks_the_retailer(world):
    world.records.add("dnc", "R003", "C1", reason="don't call again")
    assert rows_by_id(world)["R003"].blocked_reason == "Do-not-call"


def test_an_open_complaint_pauses_sales_calls_until_resolved(world):
    world.records.add("complaint", "R003", "C1", category="short_delivery", description="8 came instead of 12")
    assert rows_by_id(world)["R003"].blocked_reason == "Open complaint: the sales team follows up first"
    world.records.add("complaint_resolved", "R003", None, note="replacement sent")
    assert rows_by_id(world)["R003"].eligible


def test_window_gate(world):
    assert rows_by_id(world)["R003"].eligible
    late = rows_by_id(world, datetime(2026, 11, 20, 9, 0))["R003"]
    assert not late.eligible and "Outside calling window" in late.blocked_reason


def test_pending_callback_overrides_the_window_gate(world):
    morning = datetime(2026, 11, 20, 9, 0)
    world.records.add("callback", "R003", "C1", due_at="2026-11-20T09:00:00+05:30", reason="busy")
    row = rows_by_id(world, morning)["R003"]
    assert row.eligible and "callback promised" in row.reasons


def test_future_callback_does_not_override_the_window(world):
    world.records.add("callback", "R003", "C1", due_at="2026-11-25T09:00:00+05:30", reason="busy")
    assert not rows_by_id(world, datetime(2026, 11, 20, 9, 0))["R003"].eligible


def test_callback_stops_overriding_once_a_later_call_followed_up(world):
    world.records.add("callback", "R003", "C1", due_at="2026-11-20T09:00:00+05:30", reason="busy")
    world.records.add("call_summary", "R003", "C2", disposition="ORDER_PLACED", summary="x")
    assert not rows_by_id(world, datetime(2026, 11, 20, 9, 0))["R003"].eligible


def test_queue_is_sorted_eligible_first_by_score_and_scores_are_bounded(world):
    rows = plan(world, NOW)
    assert len(rows) == 100
    assert all(0 <= row.score <= 100 for row in rows)
    eligible = [row for row in rows if row.eligible]
    assert eligible and rows[: len(eligible)] == eligible  # blocked rows come last
    assert [r.score for r in eligible] == sorted((r.score for r in eligible), reverse=True)
    assert all(r.blocked_reason for r in rows if not r.eligible)


@pytest.mark.parametrize("rid", ["R003"])
def test_eligible_rows_have_something_to_offer(world, rid):
    row = rows_by_id(world)[rid]
    assert row.eligible and row.lines > 0 and row.value > 0


def test_recently_ordered_retailers_are_blocked_by_the_gap_rule(world):
    rows = [row for row in plan(world, NOW) if row.blocked_reason == "Ordered recently"]
    assert rows, "the data has retailers who ordered within half their usual cycle"
    for row in rows:
        r = world.store.retailers[row.retailer_id]
        assert min(h.days_since for h in world.store.history(r.id)) < config.MIN_GAP_AFTER_ORDER * r.frequency_days
