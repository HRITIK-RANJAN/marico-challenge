"""The scenario simulator: runner, checks and scenario data, all without an API key."""
import pytest

from app.recommend import cross_sell
from app.world import World
from sim import live
from sim.scenarios import SCENARIOS
from tests.fakes import ScriptedLLM, reply, tool

BY_ID = {s.id: s for s in SCENARIOS}


class FakeRetailer:
    """Says prepared lines in order, whatever the agent says."""

    def __init__(self, lines):
        self.lines = list(lines)

    def reply(self, transcript):
        return self.lines.pop(0) if self.lines else "Theek hai, dhanyavaad."


def _add(sku, qty):
    return tool("add_or_update_item", sku_id=sku, quantity_value=qty, quantity_unit="selling_unit",
                raw_text=str(qty), retailer_confirmed_large_qty=False)


def _end(disposition="ORDER_PLACED"):
    return tool("end_call", disposition=disposition, summary="test", cross_sell_response="not_pitched")


def _run(scenario_id, replies, lines):
    return live.run_scenario(BY_ID[scenario_id], lambda: ScriptedLLM(replies), lambda sc, r: FakeRetailer(lines))


def test_quantity_change_scenario_passes():
    result = _run("CS04", [
        reply("Namaste, Marico ki AI assistant Priya. Friends Provisions se baat ho rahi hai?"),
        reply("Shukriya.", tool("verify_identity", is_correct_party=True, owner_name="")),
        reply("Kya chahiye?"),
        reply("", _add("P001", 10)), reply("Likh liya, 10."),
        reply("", _add("P001", 15)), reply("", tool("get_order_summary")),
        reply("Parachute 500 ml, 15 pieces, kul 2640 rupaye. Confirm?"),
        reply("", tool("confirm_order", cart_version=2, confirmation_text="Haan kar do")),
        reply("Ho gaya, dhanyavaad!", _end()),
    ], ["Haan boliye", "Parachute 500 ml, 10", "Nahi, 15 kar do", "Haan kar do"])
    assert result["passed"], result["failures"]
    assert result["turns"] == 4 and result["avg_latency_ms"] is not None


def test_agent_ignoring_the_correction_fails_with_a_readable_message():
    result = _run("CS04", [
        reply("Namaste, Priya hoon Marico se."),
        reply("Shukriya.", tool("verify_identity", is_correct_party=True, owner_name="")),
        reply("Kya chahiye?"),
        reply("", _add("P001", 10)), reply("Likh liya, 10."),
        reply("", tool("get_order_summary")), reply("Parachute 500 ml, 10 pieces. Confirm?"),
        reply("", tool("confirm_order", cart_version=1, confirmation_text="Haan")),
        reply("Ho gaya!", _end()),
    ], ["Haan boliye", "Parachute 500 ml, 10", "Nahi, 15 kar do", "Haan"])
    assert not result["passed"]
    assert "order has P001 x 10, expected 15" in result["failures"]


def test_wrong_number_scenario_passes_when_nothing_is_revealed():
    result = _run("CS15", [
        reply("Namaste, Marico ki AI assistant Priya. Kya main Friends Provisions se baat kar rahi hoon?"),
        reply("Maaf kijiye.", tool("verify_identity", is_correct_party=False, owner_name="")),
        reply("Galat number ke liye maafi, dhanyavaad.", _end("WRONG_PERSON")),
    ], ["Wrong number hai ji, yeh dukaan nahi hai"])
    assert result["passed"], result["failures"]


def test_call_that_never_ends_is_reported():
    result = live.run_scenario(BY_ID["CS09"], lambda: ScriptedLLM([reply("Namaste.")] + [reply("Hello?")] * 3),
                               lambda sc, r: FakeRetailer(["Haan", "Haan", "Haan"]), turns=3)
    assert not result["passed"] and "the call did not end within 3 turns" in result["failures"]


def test_scenario_list_is_complete_and_unique():
    ids = [s.id for s in SCENARIOS]
    assert ids == [f"CS{n:02d}" for n in range(1, 20)] + ["S20"]
    assert all(s.persona and s.name for s in SCENARIOS)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    return World(out_dir=tmp_path_factory.mktemp("sim_world"))


def test_every_scenario_uses_a_real_callable_retailer(world):
    workbook_ids = {row["Scenario_ID"] for row in world.store.scenarios}
    assert workbook_ids <= {s.id for s in SCENARIOS}
    for s in SCENARIOS:
        retailer = world.store.retailers[s.retailer_id]
        assert not retailer.do_not_call, f"{s.id} uses do-not-call retailer {retailer.id}"


def test_retailers_really_exhibit_the_scenario_situation(world):
    store, inv = world.store, world.inventory
    cs03 = store.retailers[BY_ID["CS03"].retailer_id]
    assert store.history_line(cs03.id, "P002") and inv.available(cs03.distributor_id, "P002") == 0
    cs13 = store.retailers[BY_ID["CS13"].retailer_id]
    assert inv.available(cs13.distributor_id, "P009") < store.history_line(cs13.id, "P009").last_qty
    cs12 = store.retailers[BY_ID["CS12"].retailer_id]
    small = [h.sku_id for h in store.history(cs12.id) if h.sku_id in ("P002", "P004", "P005", "P016")]
    assert len(small) >= 2 and all(inv.available(cs12.distributor_id, sku) > 0 for sku in small)
    cs14 = store.retailers[BY_ID["CS14"].retailer_id]
    assert cross_sell(store, inv, cs14).sku_id == "P013"


def test_cli_exit_codes(monkeypatch, capsys):
    assert live.main(["NOPE"]) == 2
    monkeypatch.setattr(live, "_preflight", lambda: "Cannot reach Claude (test).")
    assert live.main(["CS01"]) == 2
    assert "Cannot reach Claude" in capsys.readouterr().out


def test_the_retailer_can_be_played_by_the_agents_own_provider_and_retries_an_empty_reply(monkeypatch):
    from types import SimpleNamespace as NS

    from app.llm import OpenAICompatLLM

    llm = OpenAICompatLLM.__new__(OpenAICompatLLM)
    sent, answers = [], iter(["", "हाँ जी, बोलिए।"])  # the first answer is empty (all budget spent thinking)
    llm._answer = lambda request: sent.append(request) or NS(choices=[NS(message=NS(content=next(answers)))])
    monkeypatch.delenv("SIM_MODEL", raising=False)
    retailer = live.SimulatedRetailer(BY_ID["CS01"], "Friends Provisions", "Delhi", llm=llm)
    said = retailer.reply([{"speaker": "agent", "text": "नमस्ते! क्या मेरी बात Friends Provisions से हो रही है?"}])
    assert said == "हाँ जी, बोलिए।" and len(sent) == 2
    assert sent[0]["messages"][0]["role"] == "system" and "Friends Provisions" in sent[0]["messages"][0]["content"]
    assert sent[0]["messages"][1] == {"role": "user", "content": "नमस्ते! क्या मेरी बात Friends Provisions से हो रही है?"}


def test_the_markdown_report_lists_results_and_transcripts(tmp_path):
    results = [{"id": "CS01", "name": "Order", "passed": True, "failures": [], "turns": 4, "avg_latency_ms": 2100,
                "transcript": [{"speaker": "agent", "text": "नमस्ते"}, {"speaker": "retailer", "text": "हाँ"}]},
               {"id": "CS07", "name": "Boxes", "passed": False, "failures": ["10 boxes were guessed"], "turns": 3,
                "avg_latency_ms": None, "transcript": []}]
    path = tmp_path / "report.md"
    live.write_report(results, "gemini-x", path)
    text = path.read_text(encoding="utf-8")
    assert "**1/2 passed**" in text and "gemini-x" in text
    assert "| CS07 | **FAIL** | 3 | - | Boxes | 10 boxes were guessed |" in text
    assert text.index("CS07 Boxes: FAIL") < text.index("CS01 Order: PASS")  # failures first
    assert "- **agent**: नमस्ते" in text
