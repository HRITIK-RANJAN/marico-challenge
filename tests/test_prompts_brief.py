import json

from app import prompts
from app.brief import build_brief
from app.languages import LANGUAGES, get_language


def test_catalogue_lists_every_sku_with_its_billing_price_and_mrp(store):
    lines = prompts.catalogue(store).splitlines()
    for p in store.products.values():
        line = next(l for l in lines if l.startswith(p.sku_id))
        assert f"Rs {p.price:g}" in line and f"MRP Rs {p.mrp:g}" in line and p.pack in line and p.unit in line


def test_static_prompt_block_is_identical_on_every_call_so_it_can_be_cached(store):
    blocks = [prompts.system_blocks(store, r, get_language(r.language), "15:30") for r in store.retailers.values()]
    assert len({b[0]["text"] for b in blocks}) == 1
    assert all(b[0]["cache_control"] == {"type": "ephemeral"} and "cache_control" not in b[1] for b in blocks)
    assert len({b[1]["text"] for b in blocks}) > 50  # the per-call header differs by shop


def test_prompt_carries_the_safety_rules(store):
    text = prompts.system_blocks(store, store.retailers["R003"], get_language("Hindi"), "15:30")[0]["text"]
    for phrase in ("AI assistant", "verify_identity", "Never invent or promise a discount", "read back EVERY line",
                   "at most ONE cross-sell", "not to call again"):
        assert phrase.lower() in text.lower(), phrase


def test_language_follows_the_retailers_latest_words_whatever_script_recognition_used():
    from app.prompts import RULES
    assert "latest message" in RULES and "not the letters" in RULES
    assert "कैन यू गिव मी ए लिस्ट" in RULES  # English heard by a Hindi recogniser, the case seen in a real test call


def test_unavailable_items_are_always_named():
    from app.prompts import RULES
    assert "name the exact item: brand, product and pack" in RULES
    assert "a serum is not a shampoo" in RULES  # no off-target "alternatives"
    assert "Serum 50 ml" not in RULES  # the old example that suggested a serum for a shampoo is gone


def test_every_retailer_language_is_supported_with_a_fallback_line(store):
    for r in store.retailers.values():
        assert r.language in LANGUAGES
    assert all(lang.fallback_line and lang.code for lang in LANGUAGES.values())
    assert len({lang.code for lang in LANGUAGES.values()}) == len(LANGUAGES)
    assert get_language("Klingon").name == "Hindi"  # unknown languages fall back to Hindi


def test_brief_is_compact_valid_and_deliverable_for_every_retailer(world):
    store = world.store
    for r in store.retailers.values():
        brief, attribution = build_brief(world, r)
        assert len(json.dumps(brief)) < 5000  # a small prompt keeps replies fast
        suggested = [l["sku_id"] for l in brief["suggested_lines"]]
        for line in brief["suggested_lines"]:
            assert 1 <= line["suggested_qty"] <= line["available_units"]
        pitch = brief["cross_sell"]
        if pitch:
            assert pitch["sku_id"] not in suggested and not store.history_line(r.id, pitch["sku_id"])
            assert 1 <= pitch["trial_qty"] <= pitch["available_units"]
        assert set(attribution) == set(suggested) | ({pitch["sku_id"]} if pitch else set())
        shown = suggested + [l["sku_id"] for l in brief["other_purchase_history"]]
        assert sorted(shown) == sorted(h.sku_id for h in store.history(r.id))  # every history line appears once


def test_brief_uses_remembered_owner_name_and_skips_declined_pitches(world):
    r = world.store.retailers["R003"]
    pitch = build_brief(world, r)[0]["cross_sell"]
    world.records.add("owner_name", "R003", "C1", name="Rakesh")
    world.records.add("pitch_declined", "R003", "C1", sku_id=pitch["sku_id"], date="2026-11-10")
    brief, _ = build_brief(world, r)
    assert brief["retailer"]["owner_name"] == "Rakesh"
    assert (brief["cross_sell"] or {}).get("sku_id") != pitch["sku_id"]


def test_every_language_has_a_short_filler_in_its_own_script():
    from app.languages import FILLERS
    assert set(FILLERS) == set(LANGUAGES)
    assert "रुकिएगा, देख के बताती हूँ।" in FILLERS["Hindi"] and len(FILLERS["Hindi"]) == 7
    for fillers in FILLERS.values():
        assert len(fillers) >= 3 and len(set(fillers)) == len(fillers) and all(0 < len(f) < 40 for f in fillers)
        assert not any(f.rstrip().endswith("?") for f in fillers)  # never a question: the real reply follows
