"""Misheard speech and self-answered questions: the agent must check with the retailer, not decide for them."""
import json

import pytest
from fastapi.testclient import TestClient

from app.agent import Agent, speech_note
from app.server import create_app
from tests.fakes import ScriptedLLM, reply, tool


def add(sku_id, qty, large=False):
    return tool("add_or_update_item", sku_id=sku_id, quantity_value=qty, quantity_unit="selling_unit", raw_text=str(qty),
                retailer_confirmed_large_qty=large)


def verified(world, replies):
    """Agent on R003 (D001 has 43 Saffola Oats 1 kg, P010) with identity verified on the first turn."""
    llm = ScriptedLLM([reply(), reply("जी, बताइए।", tool("verify_identity", is_correct_party=True, owner_name="")),
                       reply("जी।"), *replies])
    agent = Agent(world, llm)
    session, _ = agent.start_call("R003")
    agent.say(session, "हाँ बोलिए")
    return agent, session, llm


@pytest.mark.parametrize("text, confidence, alternatives, worried", [
    ("220 पीस दे दो", 0.9, ["200 पीस दे दो"], True),  # another guess has a different number
    ("200 पीस दे दो", 0.4, [], True),  # the recogniser itself is unsure
    ("200 पीस दे दो", 0.9, ["200 पीस दे दो", "दो सौ पीस दे दो"], False),  # same number, or no digits to compare
    ("हाँ ठीक है", None, [], False),  # typed text: nothing to say
    ("220 200 पीस", 0.9, [], True),  # two numbers in a row: the recogniser corrected itself
    ("Parachute 12 500 ml वाला", 0.9, [], False),  # quantity then pack size is normal speech
])
def test_speech_note_only_when_recognition_may_be_wrong(text, confidence, alternatives, worried):
    note = speech_note(text, confidence, alternatives)
    assert bool(note) is worried
    if alternatives and worried:
        assert "200" in note


def test_the_note_reaches_the_model_but_not_the_transcript(world):
    agent, session, llm = verified(world, [reply("220 पीस? मैंने सही सुना?")])
    agent.say(session, "220 पीस दे दो", confidence=0.9, alternatives=["200 पीस दे दो"])
    sent = llm.requests[-1]["messages"][-1]["content"]
    assert "220" in sent and "200" in sent and "speech recognition unsure" in sent
    assert session.transcript[-2]["text"] == "220 पीस दे दो"  # what a human reads stays clean


def test_the_model_cannot_confirm_a_large_quantity_for_the_retailer(world):
    agent, session, _ = verified(world, [
        # turn: "200 पीस दे दो"  (R003 sells about 10 a month, so 200 is unusual)
        reply("", add("P010", 200)),  # IMPLAUSIBLE_QTY
        reply("", add("P010", 200, large=True)),  # tries to confirm it by itself: ASK_RETAILER_FIRST
        reply("200 पीस? क्या आपने सच में 200 कहा?"),
        # turn: "हाँ 200"
        reply("", add("P010", 200, large=True)),  # now allowed to try; stock says only 43: STOCK_EXCEEDED
        reply("", add("P010", 43, large=True)),  # picks 43 for the retailer in the same turn: ASK_RETAILER_FIRST
        reply("सिर्फ 43 हैं, क्या 43 लिख दूँ?"),
        # turn: "ठीक है 43 दे दो"
        reply("", add("P010", 43, large=True)),  # the retailer agreed: added
        reply("जी, 43 लिख दिए।"),
    ])
    errors = lambda: [x["result"].get("error") for x in session.tool_log if x["tool"] == "add_or_update_item"]
    agent.say(session, "200 पीस दे दो")
    assert errors() == ["IMPLAUSIBLE_QTY", "ASK_RETAILER_FIRST"] and not session.cart.lines
    agent.say(session, "हाँ 200")
    assert errors()[2:] == ["STOCK_EXCEEDED", "ASK_RETAILER_FIRST"] and not session.cart.lines
    agent.say(session, "ठीक है 43 दे दो")
    assert session.cart.lines["P010"].qty == 43


def test_each_turn_is_saved_so_a_stopped_server_loses_nothing(world):
    agent, session, _ = verified(world, [])
    saved = json.loads((world.out_dir / "calls" / f"{session.call_id}.json").read_text())
    assert [t["speaker"] for t in saved["transcript"]] == ["agent", "retailer", "agent"] and saved["verified"]


def test_server_passes_speech_hints_to_the_agent(world):
    llm = ScriptedLLM([reply("नमस्ते! क्या मेरी बात Friends Provisions से हो रही है?"), reply("जी?")])
    client = TestClient(create_app(world, llm))
    call_id = client.post("/api/calls", json={"retailer_id": "R003"}).json()["call_id"]
    response = client.post(f"/api/calls/{call_id}/say",
                           json={"text": "220 पीस", "confidence": 0.8, "alternatives": ["200 पीस"]})
    assert response.status_code == 200
    assert "speech recognition unsure" in llm.requests[-1]["messages"][-1]["content"]
