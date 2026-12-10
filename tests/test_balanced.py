"""Balanced mode: fewer model requests per call (scripted greeting, speaking alongside tools, model switching)."""
import json
import re
from types import SimpleNamespace as NS

import pytest

from app import config
from app.agent import Agent
from app.languages import LANGUAGES
from app.llm import OpenAICompatLLM
from app.tools import TOOLS
from tests.fakes import ScriptedLLM, reply, tool

ADD_P001 = dict(sku_id="P001", quantity_value=12, quantity_unit="selling_unit", raw_text="12",
                retailer_confirmed_large_qty=False)


@pytest.fixture
def balanced(monkeypatch):
    monkeypatch.setattr(config, "SCRIPTED_GREETING", True)
    monkeypatch.setattr(config, "SPEAK_WITH_TOOLS", True)


def verified_call(world, replies):
    llm = ScriptedLLM([reply("धन्यवाद जी, बताइए क्या चाहिए?", tool("verify_identity", is_correct_party=True, owner_name="")),
                       *replies])
    agent = Agent(world, llm)
    session, _ = agent.start_call("R003")
    agent.say(session, "हाँ बोलिए")
    return agent, session, llm


def test_greeting_is_scripted_in_the_retailers_script_with_no_model_request(world, balanced):
    llm = ScriptedLLM([])
    session, greeting = Agent(world, llm).start_call("R003")
    assert llm.requests == []
    assert "Friends Provisions" in greeting and "AI" in greeting and re.search(r"[ऀ-ॿ]", greeting)
    assert [m["role"] for m in session.messages] == ["user", "assistant"]  # the model sees what was already said


@pytest.mark.parametrize("language", list(LANGUAGES.values()), ids=lambda lang: lang.name)
def test_every_language_has_a_greeting_template(language):
    assert "{agent}" in language.greeting and "{shop}" in language.greeting
    assert language.greeting.format(agent="Priya", shop="Shop")


def test_hindi_lines_are_in_devanagari_so_the_hindi_voice_can_read_them():
    hindi = LANGUAGES["Hindi"]
    assert re.search(r"[ऀ-ॿ]", hindi.fallback_line) and not re.search(r"\bkijiye\b", hindi.fallback_line)


def test_a_successful_tool_with_a_spoken_reply_needs_no_second_request(world, balanced):
    agent, session, llm = verified_call(world, [reply("जी, Parachute 500 ml के 12 लिख लिए।", tool("add_or_update_item", **ADD_P001))])
    before = len(llm.requests)
    assert agent.say(session, "Parachute 500 ml 12 भेज दो") == "जी, Parachute 500 ml के 12 लिख लिए।"
    assert len(llm.requests) == before + 1 and session.cart.lines["P001"].qty == 12


@pytest.mark.parametrize("first, tool_call", [
    ("जी, 500 लिख लिए।", tool("add_or_update_item", **{**ADD_P001, "quantity_value": 500})),  # tool fails
    ("एक सेकंड", tool("add_or_update_item", **ADD_P001)),  # only a filler was said
    ("ठीक है, ऑर्डर पढ़ती हूँ।", tool("get_order_summary")),  # result must be read out
], ids=["tool-error", "filler", "read-out"])
def test_the_model_is_asked_again_when_it_must_react(world, balanced, first, tool_call):
    agent, session, llm = verified_call(world, [reply(first, tool_call), reply("जी, बताइए।")])
    if tool_call.name == "get_order_summary":
        session.cart.set_item(world.store.products["P001"], 2)
    agent.say(session, "हाँ")
    assert llm.replies == []  # the second reply was used: the model saw the tool result before the turn ended


def test_an_instruction_from_a_tool_gets_a_follow_up(world, balanced):
    callback = tool("schedule_callback", requested_time_text="5 बजे के बाद",
                    resolved_iso_datetime="2026-11-20T17:00:00+05:30", reason="busy")
    end = tool("end_call", disposition="CALLBACK_SCHEDULED", summary="callback", cross_sell_response="not_pitched")
    agent, session, llm = verified_call(world, [reply("ठीक है, पाँच बजे के बाद कॉल करूँगी।", callback),
                                                reply("धन्यवाद जी!", end)])
    agent.say(session, "अभी बिज़ी हूँ, 5 बजे के बाद करना")
    assert session.ended and session.disposition == "CALLBACK_SCHEDULED"


class Busy(Exception):
    status_code = 503


def test_gemini_switches_to_a_stable_flash_model_the_key_can_see(monkeypatch):
    monkeypatch.delenv("FALLBACK_MODELS", raising=False)
    tried = []

    def create(**request):
        tried.append(request["model"])
        if request["model"] == "main":
            raise Busy()
        return NS(choices=[NS(message=NS(content="ok", tool_calls=None), finish_reason="stop")])

    listed = [NS(id=f"models/{n}") for n in ("main", "gemini-x-flash-preview", "gemini-x-flash", "gemini-x-flash-tts")]
    adapter = OpenAICompatLLM.__new__(OpenAICompatLLM)
    adapter.provider, adapter.model, adapter.models = "gemini", "main", ["main"]
    adapter.client = NS(chat=NS(completions=NS(create=create)), models=NS(list=lambda: listed))
    assert adapter.complete([], [], TOOLS).text == "ok"
    assert tried == ["main", "gemini-x-flash"]  # stable before preview, never a speech-only model


def test_a_claim_whose_tool_failed_is_unsaid_so_the_retailer_hears_one_reply(world, balanced):
    agent, session, llm = verified_call(world, [
        reply("जी, Parachute 500 ml के 500 लिख लिए।", tool("add_or_update_item", **{**ADD_P001, "quantity_value": 500})),
        reply("माफ़ कीजिए, Parachute 500 ml के इतने पीस स्टॉक में नहीं हैं। कितने भेज दूँ?")])
    said = agent.say(session, "Parachute 500 ml 500 भेज दो")
    assert said == "माफ़ कीजिए, Parachute 500 ml के इतने पीस स्टॉक में नहीं हैं। कितने भेज दूँ?"  # not claim + correction
    assert "500 लिख लिए" not in json.dumps(session.messages, ensure_ascii=False)  # the model knows it was never said
    assert "P001" not in session.cart.lines
