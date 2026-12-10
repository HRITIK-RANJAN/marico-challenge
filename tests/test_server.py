"""API tests for the console server, using a scripted model (no API key needed)."""
import pytest
from fastapi.testclient import TestClient

from app import server
from app.languages import get_language
from app.server import create_app
from app.world import World
from tests.fakes import ScriptedLLM, reply, tool


@pytest.fixture
def world(tmp_path):
    return World(out_dir=tmp_path)


def client_with(world, replies):
    return TestClient(create_app(world=world, llm=ScriptedLLM(replies)))


def test_index_and_static_files_are_served(world):
    client = client_with(world, [])
    assert "Marico AI Telecaller" in client.get("/").text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/style.css").status_code == 200


def test_plan_lists_do_not_call_retailer_as_blocked(world):
    data = client_with(world, []).get("/api/plan").json()
    r001 = next(r for r in data["rows"] if r["retailer_id"] == "R001")
    assert not r001["eligible"] and r001["blocked_reason"] == "Do-not-call"
    assert data["now"].startswith("2026-11-20")
    assert any(r["eligible"] for r in data["rows"])


def test_calling_a_do_not_call_retailer_returns_409(world):
    response = client_with(world, []).post("/api/calls", json={"retailer_id": "R001"})
    assert response.status_code == 409 and "do-not-call" in response.json()["detail"]


def test_unknown_call_returns_404(world):
    client = client_with(world, [])
    assert client.get("/api/calls/CALL-nope").status_code == 404
    assert client.post("/api/calls/CALL-nope/say", json={"text": "hi"}).status_code == 404
    assert client.post("/api/calls/CALL-nope/end").status_code == 404


def test_scripted_call_places_an_order(world):
    client = client_with(world, [
        reply("Namaste! Main Marico ki AI assistant Priya. Kya Friends Provisions se baat ho rahi hai?"),
        reply("Shukriya ji.", tool("verify_identity", is_correct_party=True, owner_name="Rakesh")),
        reply("Rakesh ji, kya chahiye?"),
        reply("", tool("add_or_update_item", sku_id="P001", quantity_value=12, quantity_unit="selling_unit",
                       raw_text="12 bhej do", retailer_confirmed_large_qty=False)),
        reply("Likh liya. Aur kuch?"),
        reply("", tool("get_order_summary")),
        reply("Order confirm kar loon? Kul 2112 rupaye."),
        reply("", tool("confirm_order", cart_version=1, confirmation_text="Haan kar do")),
        reply("Ho gaya, dhanyavaad!", tool("end_call", disposition="ORDER_PLACED", summary="Order taken",
                                           cross_sell_response="not_pitched")),
    ])
    started = client.post("/api/calls", json={"retailer_id": "R003"}).json()
    call_id = started["call_id"]
    assert "Priya" in started["agent_text"] and started["state"]["language"]["name"] == "Hindi"

    assert "kya chahiye" in client.post(f"/api/calls/{call_id}/say", json={"text": "Haan boliye"}).json()["agent_text"]
    client.post(f"/api/calls/{call_id}/say", json={"text": "Parachute 500 ml, 12"})
    client.post(f"/api/calls/{call_id}/say", json={"text": "Bas itna hi"})
    final = client.post(f"/api/calls/{call_id}/say", json={"text": "Haan kar do"}).json()

    state = final["state"]
    assert state["ended"] and state["stage"] == "ended" and state["order"]["order_value"] == 12 * 176
    assert [t["speaker"] for t in state["transcript"]][:2] == ["agent", "retailer"]
    assert client.get(f"/api/calls/{call_id}").json()["order"]["order_id"] == state["order"]["order_id"]
    assert len(client.get("/api/orders").json()) == 1
    assert client.get("/api/events").json()[0]["type"] == "call_summary"  # newest first


def test_ending_a_call_early_marks_it_dropped(world):
    client = client_with(world, [reply("Namaste!")])
    call_id = client.post("/api/calls", json={"retailer_id": "R003"}).json()["call_id"]
    state = client.post(f"/api/calls/{call_id}/end").json()["state"]
    assert state["ended"] and state["disposition"] == "DROPPED"


def test_model_failure_gives_fallback_line_and_flag(world):
    client = client_with(world, [])  # the scripted model runs out of replies, like a failed API call
    data = client.post("/api/calls", json={"retailer_id": "R003"}).json()
    assert data["agent_text"] == get_language("Hindi").fallback_line
    assert any("agent error" in flag for flag in data["state"]["flags"])


def test_missing_model_gives_503(world, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("no credentials")

    monkeypatch.setattr(server, "default_llm", broken)
    response = TestClient(create_app(world=world)).post("/api/calls", json={"retailer_id": "R003"})
    assert response.status_code == 503 and "no credentials" in response.json()["detail"]


def test_reset_clears_calls_orders_and_events(world):
    client = client_with(world, [reply("Namaste!")])
    call_id = client.post("/api/calls", json={"retailer_id": "R003"}).json()["call_id"]
    world.records.add("insight", "R003", call_id, details="x")
    assert client.post("/api/reset").json() == {"ok": True}
    assert client.get(f"/api/calls/{call_id}").status_code == 404
    assert client.get("/api/events").json() == [] and client.get("/api/orders").json() == []


def test_call_state_shows_the_retailers_previous_orders_newest_first(world):
    client = TestClient(create_app(world, ScriptedLLM([])))
    previous = client.post("/api/calls", json={"retailer_id": "R003"}).json()["state"]["previous_orders"]
    history = world.store.history("R003")
    assert len(previous) == len(history) and previous
    assert [line["date"] for line in previous] == sorted((line["date"] for line in previous), reverse=True)
    first = previous[0]
    assert {"date", "product", "pack", "qty", "value"} <= first.keys() and first["value"] > 0


def test_health_reports_setup_and_data_quality(world):
    client = TestClient(create_app(world, ScriptedLLM([])))
    health = client.get("/api/health").json()
    assert health["status"] == "ok" and health["data_as_of"] == "2026-11-20" and health["orders_placed"] == 0
    assert any("README says" in note for note in health["data_quality_notes"])  # the workbook's own count errors
