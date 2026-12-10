import pytest

from app import catalog, quantity


def norm(store, sku, value, unit, last=None):
    return quantity.normalise(store.products[sku], value, unit, last)


@pytest.mark.parametrize("value, unit, expected", [
    (15, "selling_unit", 15),
    (15.0, "selling_unit", 15),
    (2, "dozen", 24),
    (0.5, "dozen", 6),  # "aadha darjan"
    (1.5, "dozen", 18),  # "dedh darjan"
])
def test_plain_counts_and_dozens(store, value, unit, expected):
    assert norm(store, "P001", value, unit).units == expected


def test_fractional_piece_count_is_rejected(store):
    q = norm(store, "P001", 2.5, "selling_unit")
    assert q.units is None and q.error == "NEEDS_QUANTITY"


@pytest.mark.parametrize("sku, value, unit, expected", [
    ("P006", 10, "litre", 10),  # 10 litre of the 1-litre pack = 10 units (README unit rule)
    ("P007", 10, "litre", 2),  # 10 litre of the 5-litre pack = 2 packs
    ("P007", 5, "litre", 1),
    ("P001", 500, "ml", 1),
    ("P010", 3, "kg", 3),
    ("P009", 500, "gram", 1),
    ("P009", 1.5, "kg", 3),
])
def test_volume_and_weight_become_whole_packs(store, sku, value, unit, expected):
    assert norm(store, sku, value, unit).units == expected


@pytest.mark.parametrize("sku, value, unit", [
    ("P007", 3, "litre"),  # 3 litre is not a whole number of 5 litre packs
    ("P006", 0.5, "litre"),  # half a pack
    ("P009", 2, "litre"),  # litres do not fit a gram pack
    ("P001", 2, "kg"),  # kilos do not fit a millilitre pack
])
def test_non_integer_or_mismatched_volume_asks_a_question(store, sku, value, unit):
    q = norm(store, sku, value, unit)
    assert q.units is None and q.error == "NEEDS_UNIT_CLARIFICATION" and q.message


@pytest.mark.parametrize("unit", ["box", "case", "carton"])
def test_case_units_are_never_converted(store, unit):
    q = norm(store, "P001", 2, unit)
    assert q.units is None and q.error == "NEEDS_UNIT_CLARIFICATION"


def test_vague_or_missing_amounts_are_not_guessed(store):
    assert norm(store, "P001", 0, "vague").error == "NEEDS_QUANTITY"
    assert norm(store, "P001", 5, "vague").error == "NEEDS_QUANTITY"  # "a few more": even with a number attached
    assert norm(store, "P001", 0, "selling_unit").error == "NEEDS_QUANTITY"
    assert norm(store, "P001", -5, "selling_unit").error == "NEEDS_QUANTITY"


def test_same_as_last_uses_history_or_asks(store):
    assert norm(store, "P001", 0, "same_as_last", last=6).units == 6
    q = norm(store, "P001", 0, "same_as_last", last=None)
    assert q.units is None and q.error == "NEEDS_QUANTITY"


# --- catalogue search -----------------------------------------------------------------------------
def skus(store, query):
    return [p.sku_id for p in catalog.search(store, query)]


def test_small_parachute_bottle_is_ambiguous_between_200ml_packs(store):
    found = catalog.search(store, "Parachute small bottle")
    assert len(found) >= 2
    assert all(p.brand == "Parachute" and p.pack == "200 ml" for p in found)


def test_gold_5_litre_finds_the_5_litre_pack_first(store):
    assert skus(store, "saffola gold 5 litre")[0] == "P007"


def test_livon_serum_50_ml(store):
    assert skus(store, "livon serum 50 ml") == ["P013"]


def test_hindi_words_and_pack_size(store):
    found = catalog.search(store, "nariyal tel 500 ml")
    assert found and all(p.pack == "500 ml" and "Coconut" in p.name for p in found)


def test_big_bottle_prefers_larger_packs(store):
    found = catalog.search(store, "parachute badi bottle")
    assert found[0].sku_id in {"P001", "P003"}


def test_unknown_words_find_nothing(store):
    assert catalog.search(store, "xyzzy plugh") == []
    assert catalog.search(store, "") == []


def test_pack_amount_normalises_units(store):
    assert catalog.pack_amount(store.products["P003"]) == (1000, "ml")
    assert catalog.pack_amount(store.products["P010"]) == (1000, "g")
    assert catalog.pack_amount(store.products["P011"]) == (40, "g")


@pytest.mark.parametrize("query, first", [
    ("पैराशूट 500 ml", "P001"),  # Hindi script, as the browser's Hindi recogniser writes it
    ("सफोला गोल्ड 5 लीटर", "P007"),  # Hindi unit word too
    ("safola gold 1 litre", "P006"),  # common misspelling
    ("बिहार नारियल तेल 200 ml", "P017"),  # Nihar misheard as Bihar
    ("liven serum 50 ml", "P013"),
])
def test_hindi_script_misspellings_and_misheard_brands_are_found(store, query, first):
    assert catalog.search(store, query)[0].sku_id == first
