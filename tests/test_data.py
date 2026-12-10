from app import config


def test_row_counts(store):
    assert len(store.retailers) == 100
    assert len(store.products) == 20
    assert sum(len(store.history(r)) for r in store.retailers) == 1000
    assert len(store.stock) == 200
    assert len(store.scenarios) == 19


def test_every_retailer_has_ten_distinct_skus_and_full_stock_rows(store):
    for r in store.retailers.values():
        skus = [h.sku_id for h in store.history(r.id)]
        assert len(skus) == len(set(skus)) == 10
        assert all((r.distributor_id, sku) in store.stock for sku in store.products)


def test_history_is_a_snapshot_of_the_as_of_date(store):
    """Order_Date + Days_Since_Last_Order is the same day for every row, and it is AS_OF_DATE."""
    for r in store.retailers:
        for h in store.history(r):
            assert h.order_date.toordinal() + h.days_since == config.AS_OF_DATE.toordinal()


def test_validate_reports_known_problems(store):
    notes = " ".join(store.validate())
    assert "README says 100 inventory rows but the data has 200" in notes
    assert "README says 20 scenarios but the data has 19" in notes
    assert "3 retailers are marked do-not-call" in notes
    for rid in ("R001", "R025", "R082"):
        assert rid in notes


def test_do_not_call_flags(store):
    assert {r.id for r in store.retailers.values() if r.do_not_call} == {"R001", "R025", "R082"}


def test_retailer_by_contact_id(store):
    assert store.retailer_by_contact("TEST-0003").id == "R003"
    assert store.retailer_by_contact("TEST-9999") is None


def test_same_name_same_city_retailers_are_told_apart_by_contact_id(store):
    a, b = store.retailers["R053"], store.retailers["R073"]
    assert (a.name, a.city) == (b.name, b.city) == ("City Traders", "Hyderabad")
    assert a.distributor_id != b.distributor_id
    assert store.retailer_by_contact(a.contact_id) is a
    assert store.retailer_by_contact(b.contact_id) is b


def test_preferences_are_merged_into_the_retailer(store):
    r = store.retailers["R003"]
    assert (r.window, r.frequency_days, r.typical_order_value) == ("15:00-17:00", 12, 4813)
    assert r.brands == ("Parachute", "Nihar")
    assert r.language == "Hindi" and r.distributor_id == "D001"


def test_peer_monthly_and_history_lookup(store):
    h = store.history_line("R003", "P001")
    assert (h.last_qty, h.prev_qty, h.avg_monthly, h.days_since) == (6, 12, 12, 22)
    assert store.history_line("R003", "P012") is None
    assert store.peer_monthly("P001") >= 1


def test_env_file_sets_missing_settings_but_never_overrides_the_shell(tmp_path, monkeypatch):
    from app import config
    monkeypatch.setenv("MODEL", "from-shell")
    monkeypatch.delenv("FALLBACK_MODELS", raising=False)
    monkeypatch.delenv("SIM_MODEL", raising=False)
    env = tmp_path / ".env"
    env.write_text("# comment\nMODEL=from-file\nFALLBACK_MODELS='a,b'\nSIM_MODEL=\n\n")
    config.load_env_file(env)
    import os
    assert os.environ["MODEL"] == "from-shell" and os.environ["FALLBACK_MODELS"] == "a,b"
    assert "SIM_MODEL" not in os.environ  # an empty value is the same as not set
    monkeypatch.delenv("FALLBACK_MODELS")
