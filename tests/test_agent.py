"""The conversation loop, driven by a scripted model instead of Claude."""
import json

import pytest

from app import config
from app.agent import Agent, CallBlocked
from app.llm import LLMReply
from app.tools import TOOLS
from tests.fakes import ScriptedLLM, reply, tool

OPENING = "Namaste! Main Marico ki AI assistant Priya bol rahi hoon. Kya Friends Provisions se baat ho rahi hai?"
END = dict(disposition="NOT_INTERESTED", summary="test", cross_sell_response="not_pitched")


class FlakyLLM(ScriptedLLM):
    """Raises once when `fail_next` is set (a network or API error), otherwise plays its script."""
    fail_next = False

    def complete(self, system, messages, tools):
        if self.fail_next:
            self.fail_next = False
            raise RuntimeError("API unavailable")
        return super().complete(system, messages, tools)


def start(world, replies, llm_class=ScriptedLLM, retailer="R003"):
    llm = llm_class([reply(OPENING), *replies])
    agent = Agent(world, llm)
    session, opening = agent.start_call(retailer)
    assert opening == OPENING
    return agent, session, llm


def assert_history_valid(messages):
    """Every assistant tool_use is answered by tool_results with the same ids in the very next message."""
    for i, m in enumerate(messages):
        if m["role"] != "assistant":
            continue
        ids = [b["id"] for b in m["content"] if isinstance(b, dict) and b.get("type") == "tool_use"]
        if ids:
            assert [b["tool_use_id"] for b in messages[i + 1]["content"]] == ids


def test_opening_turn(world):
    llm = ScriptedLLM([reply(OPENING)])
    session, text = Agent(world, llm).start_call("R003")
    assert text == OPENING
    assert [t["speaker"] for t in session.transcript] == ["agent"]  # the connect event is not retailer speech
    request = llm.requests[0]
    assert request["messages"][0]["content"].startswith("[CALL CONNECTED]")
    assert request["system"] is session.system and request["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert request["tools"] is TOOLS and len(TOOLS) == 13


def test_tool_results_go_back_with_matching_ids(world):
    verify = tool("verify_identity", is_correct_party=True, owner_name="Rakesh")
    agent, session, llm = start(world, [reply("Shukriya ji.", verify), reply("Do minute baat kar sakte hain?")])
    assert agent.say(session, "Haan boliye") == "Shukriya ji. Do minute baat kar sakte hain?"
    assert session.verified and session.brief["retailer"]["owner_name"] == "Rakesh"
    sent = llm.requests[-1]["messages"]
    assert sent[-1]["role"] == "user" and sent[-1]["content"][0]["tool_use_id"] == verify.id
    assert json.loads(sent[-1]["content"][0]["content"])["verified"] is True
    assert sent[-2]["role"] == "assistant"
    assert_history_valid(session.messages)


def test_parallel_tool_calls_are_answered_in_one_message(world):
    verify = tool("verify_identity", is_correct_party=True, owner_name="")
    a = tool("add_or_update_item", sku_id="P001", quantity_value=6, quantity_unit="selling_unit", raw_text="6",
             retailer_confirmed_large_qty=False)
    b = tool("add_or_update_item", sku_id="P010", quantity_value=2, quantity_unit="selling_unit", raw_text="2",
             retailer_confirmed_large_qty=False)
    agent, session, llm = start(world, [reply("", verify), reply("Ji boliye."), reply("", a, b), reply("Likh liya.")])
    agent.say(session, "Haan")
    agent.say(session, "Parachute 6 aur oats 2")
    results = llm.requests[-1]["messages"][-1]["content"]
    assert [r["tool_use_id"] for r in results] == [a.id, b.id]
    assert set(session.cart.lines) == {"P001", "P010"}


def test_hero_path_ends_with_an_order(world):
    """Stock cap, mid-call change, read-back and confirmation for R003 (design 6.9)."""
    def item(sku, qty):
        return tool("add_or_update_item", sku_id=sku, quantity_value=qty, quantity_unit="selling_unit", raw_text=str(qty),
                    retailer_confirmed_large_qty=False)
    agent, session, llm = start(world, [
        # turn 1: verify, then speak
        reply("", tool("verify_identity", is_correct_party=True, owner_name="Rakesh")), reply("Shukriya ji, do minute?"),
        # turn 2: oats 15 requested, only 13 in stock
        reply("", item("P009", 15)), reply("Sirf 13 hain, 13 bhej doon?"),
        # turn 3: two items at once
        reply("", item("P009", 13), item("P001", 10)), reply("Likh liya."),
        # turn 4: the retailer changes 10 to 12, then the agent reads back
        reply("", item("P001", 12)), reply("", tool("get_order_summary")), reply("Order confirm kar loon?"),
    ])
    agent.say(session, "Haan boliye")
    assert agent.say(session, "Oats 15 bhej do") == "Sirf 13 hain, 13 bhej doon?"
    assert agent.say(session, "Theek hai 13, aur Parachute 10") == "Likh liya."
    assert agent.say(session, "Parachute 12 kar do") == "Order confirm kar loon?"

    version = session.cart.version
    llm.replies += [reply("", tool("confirm_order", cart_version=version, confirmation_text="Haan kar do")),
                    reply("Ho gaya, dhanyavaad!", tool("end_call", disposition="ORDER_PLACED", summary="ok",
                                                      cross_sell_response="not_pitched"))]
    assert agent.say(session, "Haan kar do") == "Ho gaya, dhanyavaad!"

    assert session.ended and session.disposition == "ORDER_PLACED" and not session.flags
    assert session.order["order_value"] == 13 * 152 + 12 * 176
    assert {l["sku_id"]: l["qty_units"] for l in session.order["lines"]} == {"P009": 13, "P001": 12}
    assert session.order["lost_demand"][0]["requested"] == 15
    assert [t["speaker"] for t in session.transcript].count("retailer") == 5
    assert all(isinstance(t["latency_ms"], int) for t in session.transcript if t["speaker"] == "agent")
    assert_history_valid(session.messages)


@pytest.mark.parametrize("retailer_id", ["R001", "R025", "R082", "R999"])
def test_do_not_call_and_unknown_retailers_are_never_dialled(world, retailer_id):
    llm = ScriptedLLM([])
    with pytest.raises(CallBlocked):
        Agent(world, llm).start_call(retailer_id)
    assert llm.requests == []


def test_retailer_who_opted_out_during_a_call_cannot_be_dialled_again(world):
    world.records.add("dnc", "R003", "C1", reason="stop calling")
    with pytest.raises(CallBlocked):
        Agent(world, ScriptedLLM([])).start_call("R003")


def test_model_exception_gives_the_fallback_line_and_keeps_the_call_alive(world):
    agent, session, llm = start(world, [reply("Ji boliye.")], llm_class=FlakyLLM)
    llm.fail_next = True
    assert agent.say(session, "Haan") == session.language.fallback_line
    assert any("agent error" in f for f in session.flags) and not session.ended
    assert agent.say(session, "Haan, bataiye") == "Ji boliye."  # the next turn works normally
    assert_history_valid(session.messages)


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
def test_refusal_and_truncation_are_handled_like_errors(world, stop_reason):
    agent, session, llm = start(world, [LLMReply(content=[], stop_reason=stop_reason)])
    before = len(session.messages)
    assert agent.say(session, "Haan") == session.language.fallback_line
    assert len(session.messages) == before + 1 and not session.ended  # only the retailer's words were added
    assert any(stop_reason in f for f in session.flags)


def test_failure_after_a_tool_round_leaves_a_valid_history(world):
    verify = tool("verify_identity", is_correct_party=True, owner_name="")
    agent, session, llm = start(world, [reply("", verify), LLMReply(content=[], stop_reason="refusal")])
    assert agent.say(session, "Haan") == session.language.fallback_line
    assert_history_valid(session.messages)
    assert "suggested_lines" in json.dumps(session.messages, default=str)  # the model still sees the brief it unlocked


def test_endless_tool_loops_are_cut_off(world):
    spin = [reply("", tool("set_language", language="Hindi")) for _ in range(config.MAX_TOOL_ROUNDS)]
    agent, session, llm = start(world, spin)
    assert agent.say(session, "Haan") == session.language.fallback_line
    assert any("too many tool rounds" in f for f in session.flags)
    assert_history_valid(session.messages)


def test_end_call_stops_the_turn_without_another_model_call(world):
    agent, session, llm = start(world, [reply("Dhanyavaad ji!", tool("end_call", **END))])
    assert agent.say(session, "Nahi chahiye") == "Dhanyavaad ji!"
    assert session.ended and session.disposition == "NOT_INTERESTED" and not session.flags
    assert llm.replies == [] and len(llm.requests) == 2  # opening + this turn: no extra round after end_call


def test_nothing_is_said_after_the_call_has_ended(world):
    agent, session, llm = start(world, [reply("Dhanyavaad!", tool("end_call", **END))])
    agent.say(session, "Nahi chahiye")
    requests = len(llm.requests)
    assert agent.say(session, "Hello?") == "" and len(llm.requests) == requests


def test_commitment_words_in_agent_speech_are_flagged(world):
    agent, session, _ = start(world, [reply("Main aapko 10 percent discount de dungi."), reply("Theek hai ji.")])
    agent.say(session, "Kuch discount milega?")
    assert any("commitment word" in f for f in session.flags)
    agent.say(session, "Achha")
    assert len(session.flags) == 1  # the clean reply adds nothing


def test_unknown_tool_from_the_model_is_answered_not_raised(world):
    agent, session, llm = start(world, [reply("", tool("make_coffee")), reply("Maaf kijiye.")])
    assert agent.say(session, "Haan") == "Maaf kijiye."
    result = json.loads(llm.requests[-1]["messages"][-1]["content"][0]["content"])
    assert result["error"] == "UNKNOWN_TOOL" and not session.flags


def test_model_still_gets_the_brief_after_a_failed_turn_that_verified_identity(world):
    verify = tool("verify_identity", is_correct_party=True, owner_name="")
    agent, session, _ = start(world, [reply("", verify), LLMReply(content=[], stop_reason="refusal"),
                                      reply("", verify), reply("Ji boliye.")])
    agent.say(session, "Haan")  # fails after verify_identity ran
    agent.say(session, "Haan boliye")  # the model verifies again
    assert "suggested_lines" in json.dumps(session.messages, default=str)


def test_each_turn_records_which_model_answered_and_how_long_it_took(world):
    from app.agent import Agent
    from tests.fakes import ScriptedLLM, reply

    llm = ScriptedLLM([reply("नमस्ते! क्या मेरी बात Friends Provisions से हो रही है?"), reply("जी, धन्यवाद।")])
    llm.trace = ["gemini-x too slow (12.0 s)", "gemini-y 1.9 s"]
    agent = Agent(world, llm)
    session, _ = agent.start_call("R003")
    agent.say(session, "हाँ जी")
    assert session.transcript[-1]["timing"] == "gemini-x too slow (12.0 s) → gemini-y 1.9 s"


class DownLLM(ScriptedLLM):
    """Plays its script, then fails every request: the provider is down."""

    def complete(self, system, messages, tools):
        if not self.replies:
            raise RuntimeError("API unavailable")
        return super().complete(system, messages, tools)


def test_after_repeated_failures_a_person_takes_over_and_the_draft_is_kept(world):
    from app.languages import HANDOVER_LINES

    add = tool("add_or_update_item", sku_id="P001", quantity_value=6, quantity_unit="selling_unit", raw_text="6 de do",
               retailer_confirmed_large_qty=False)
    agent, session, llm = start(world, [reply("", tool("verify_identity", is_correct_party=True, owner_name="")),
                                        reply("जी।"), reply("Parachute 500 ml, 6 लिख लिए।", add), reply("और कुछ?")],
                           llm_class=DownLLM)
    agent.say(session, "हाँ जी")
    agent.say(session, "Parachute 500 ml 6 de do")
    for _ in range(config.HANDOVER_AFTER_FAILURES - 1):
        assert agent.say(session, "Hello?") == session.language.fallback_line and not session.ended
    assert agent.say(session, "Hello?") == HANDOVER_LINES["Hindi"]
    assert session.ended and session.disposition == "ESCALATED" and session.order is None  # never auto-placed
    escalation = world.records.of_type("escalation", "R003")[-1]
    assert escalation["reason"] == "technical_failure" and escalation["urgency"] == "p1"
    assert world.records.of_type("draft_order", "R003")  # what was agreed so far waits for the person


def test_a_good_reply_resets_the_failure_count(world):
    agent, session, llm = start(world, [reply("Ji boliye."), reply("Ji.")], llm_class=FlakyLLM)
    for _ in range(config.HANDOVER_AFTER_FAILURES - 1):
        llm.fail_next = True
        agent.say(session, "Haan")
    agent.say(session, "Haan")  # works: the count starts again
    llm.fail_next = True
    agent.say(session, "Haan")
    assert not session.ended and session.failed_turns == 1


def test_every_language_has_a_handover_line():
    from app.languages import HANDOVER_LINES, LANGUAGES
    assert set(HANDOVER_LINES) == set(LANGUAGES)
