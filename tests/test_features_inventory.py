import pytest

from app.features import is_due, line_stats
from app.inventory import Inventory


def test_line_stats_on_a_known_row(store):
    """R003 / Parachute 500 ml: last order 6, 12 a month, ordered 22 days ago."""
    stats = line_stats(store.history_line("R003", "P001"))
    assert stats.daily_rate == pytest.approx(0.4)
    assert stats.cover_days == pytest.approx(15)
    assert stats.days_left == pytest.approx(-7)
    assert stats.est_on_hand == 0
    assert stats.urgent


def test_est_on_hand_is_never_negative_and_days_left_matches_cover(store):
    for r in store.retailers:
        for h in store.history(r):
            s = line_stats(h)
            assert s.est_on_hand >= 0
            assert s.days_left == pytest.approx(s.cover_days - h.days_since)


def test_is_due_uses_frequency_plus_lead_time(store):
    stats = line_stats(store.history_line("R003", "P001"))  # 7 days overdue
    assert is_due(stats, 12)
    fresh = line_stats(store.history_line("R003", "P004"))  # ordered 7 days ago, ~30 days left
    assert not is_due(fresh, 12)


@pytest.fixture
def inv(store):
    return Inventory(store)


def test_available_matches_snapshot_until_a_hold(inv):
    assert inv.available("D001", "P009") == 13
    assert inv.available("D001", "P012") == 0


def test_hold_only_reduces_what_other_calls_can_promise(inv):
    inv.hold("D001", "P009", "A", 10)
    assert inv.available("D001", "P009", "A") == 13  # call A may still change its own hold
    assert inv.available("D001", "P009", "B") == 3
    assert inv.available("D001", "P009") == 3


def test_hold_replaces_and_zero_clears(inv):
    inv.hold("D001", "P009", "A", 10)
    inv.hold("D001", "P009", "A", 4)
    assert inv.available("D001", "P009", "B") == 9
    inv.hold("D001", "P009", "A", 0)
    assert inv.available("D001", "P009", "B") == 13


def test_release_frees_all_holds_of_a_call(inv):
    inv.hold("D001", "P009", "A", 10)
    inv.hold("D001", "P001", "A", 20)
    inv.release("A")
    assert inv.available("D001", "P009", "B") == 13 and inv.available("D001", "P001", "B") == 134


def test_commit_deducts_stock_permanently(inv):
    inv.hold("D001", "P009", "A", 10)
    inv.commit("A")
    assert inv.on_hand("D001", "P009") == 3
    assert inv.available("D001", "P009", "B") == 3
    inv.release("A")  # nothing left to release
    assert inv.available("D001", "P009", "B") == 3


def test_two_calls_cannot_promise_the_same_units(inv):
    stock = inv.on_hand("D001", "P009")
    inv.hold("D001", "P009", "A", stock)
    assert inv.available("D001", "P009", "B") == 0


@pytest.mark.parametrize("dist, sku, expected", [
    ("D001", "P012", "Out of stock"),  # 0 units
    ("D003", "P007", "Low stock"),  # 15 units: the last "low" value
    ("D005", "P014", "Available"),  # 16 units: the first "available" value
    ("D001", "P001", "Available"),
])
def test_status_thresholds(inv, dist, sku, expected):
    assert inv.status(dist, sku) == expected


def test_status_follows_holds(inv):
    inv.hold("D001", "P009", "A", 13)
    assert inv.status("D001", "P009", "B") == "Out of stock"
    assert inv.status("D001", "P009", "A") == "Low stock"


def test_scarce_pair_gets_a_proportional_fair_share(inv):
    # D001 / Saffola Oats 500 g: 13 units for 32 units of monthly demand.
    assert inv.is_scarce("D001", "P009")
    assert inv.fair_share("D001", "P009", 16) == 6  # int(13 * 16 / 32)
    assert inv.fair_share("D001", "P009", 4) < inv.fair_share("D001", "P009", 16)


def test_plentiful_pair_has_no_cap(inv):
    assert not inv.is_scarce("D001", "P001")
    assert inv.fair_share("D001", "P001", 12) == 134


def test_fair_shares_never_exceed_stock_in_total(store, inv):
    """For a scarce pair the retailers' fair shares add up to no more than the stock."""
    for (dist, sku), stock in store.stock.items():
        if not inv.is_scarce(dist, sku):
            continue
        shares = [inv.fair_share(dist, sku, h.avg_monthly) for r in store.retailers.values()
                  if r.distributor_id == dist for h in store.history(r.id) if h.sku_id == sku]
        assert sum(shares) <= stock
