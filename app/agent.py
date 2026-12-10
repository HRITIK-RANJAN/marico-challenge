"""The conversation loop: retailer says something, the model answers and calls tools until it has a spoken reply."""
import json
import re
import time

from app import config
from app.languages import HANDOVER_LINES
from app.llm import LLM, describe_error
from app.session import CallSession
from app.tools import TOOLS, Toolbox
from app.world import World

# Tools whose result the agent must read out (order summary, search results): always ask the model again after them.
_READ_OUT_TOOLS = {"get_order_summary", "search_products"}

# Words the agent must never say on its own; hits are flagged on the call for review (SOLUTION_DESIGN.md 9.1).
_COMMITMENT_WORDS = re.compile(r"\b(discount|scheme|free|cashback|% off|percent off|credit)\b", re.IGNORECASE)


_NUMBER_PAIR = re.compile(r"(?<![\d.])(\d+)\s+(\d+)(?![\d.])(?!\s*(?:ml|g|gm|gram|grams|kg|kilo|l|ltr|litre|liter|"
                          r"एमएल|मिली|ग्राम|किलो|लीटर)(?!\w))", re.IGNORECASE)


def speech_note(text: str, confidence: float | None, alternatives: list[str]) -> str:
    """A hint for the model when speech recognition may have misheard: low confidence, or other guesses with
    different numbers ("200" heard as "220"). Empty when there is nothing to worry about."""
    numbers = re.findall(r"\d+", text)
    doubts = []
    if confidence is not None and 0 < confidence < config.ASR_MIN_CONFIDENCE:
        doubts.append(f"low confidence ({confidence:.2f})")
    others = [a for a in alternatives if re.findall(r"\d+", a) and re.findall(r"\d+", a) != numbers]
    if others:
        doubts.append("it may also have been: " + " | ".join(others[:2]))
    # Two different numbers in a row, the second not a pack size ("220 200 पीस"): the recogniser corrected itself.
    pair = _NUMBER_PAIR.search(text)
    if pair and pair.group(1) != pair.group(2):
        doubts.append(f"two numbers in a row ('{pair.group(1)} {pair.group(2)}'): ask which one they meant")
    if not doubts:
        return ""
    return f"\n(speech recognition unsure: {'; '.join(doubts)}. Repeat any number or product back and get a yes first.)"


class CallBlocked(Exception):
    """The retailer must not be called (do-not-call) or does not exist."""


class Agent:
    def __init__(self, world: World, llm: LLM):
        self.world, self.llm = world, llm

    def start_call(self, retailer_id: str) -> tuple[CallSession, str]:
        """Dial a retailer. Returns the session and the agent's opening line."""
        retailer = self.world.store.retailers.get(retailer_id)
        if retailer is None:
            raise CallBlocked(f"Unknown retailer {retailer_id}")
        if retailer.do_not_call or self.world.records.is_dnc(retailer_id):
            raise CallBlocked(f"{retailer.name} ({retailer_id}) is on the do-not-call list")
        session = CallSession(self.world, retailer)
        connected = "[CALL CONNECTED] The retailer has picked up the phone."
        if config.SCRIPTED_GREETING:  # fixed opening (AI disclosure + identity question): instant, no model request
            greeting = session.language.greeting.format(agent=config.AGENT_NAME, shop=retailer.name)
            session.messages += [{"role": "user", "content": connected},
                                 {"role": "assistant", "content": [{"type": "text", "text": greeting}]}]
            session.log_turn("agent", greeting, latency_ms=0)
            return session, greeting
        return session, self._turn(session, connected, log_user=False)

    def say(self, session: CallSession, retailer_text: str, confidence: float | None = None,
            alternatives: list[str] = ()) -> str:
        """The retailer spoke. `confidence` and `alternatives` come from speech recognition, when used.
        Returns what the agent says back."""
        if session.ended:
            return ""
        return self._turn(session, retailer_text, note=speech_note(retailer_text, confidence, alternatives))

    def _turn(self, session: CallSession, user_text: str, log_user: bool = True, note: str = "") -> str:
        started = time.perf_counter()
        if log_user:
            session.log_turn("retailer", user_text)
        session.messages.append({"role": "user", "content": user_text + note})
        toolbox, spoken, timing = Toolbox(session), [], []
        try:
            for _ in range(config.MAX_TOOL_ROUNDS):
                try:
                    reply = self.llm.complete(session.system, session.messages, TOOLS)
                finally:
                    timing += getattr(self.llm, "trace", [])  # each model request and how long it took
                if reply.stop_reason in ("refusal", "max_tokens"):
                    raise RuntimeError(f"model stopped: {reply.stop_reason}")
                session.messages.append({"role": "assistant", "content": reply.content})
                if reply.text:
                    spoken.append(reply.text)
                if not reply.tool_calls:
                    break
                outcomes = [(call, toolbox.dispatch(call.name, call.input)) for call in reply.tool_calls]
                if reply.text and not session.ended and any(not result.get("ok", True) for _, result in outcomes):
                    # It spoke as if every tool would work ("12 पीस लिख लिया") and one did not. Unsay that, in the
                    # transcript and in the model's memory, so the retailer hears one reply (the next round's,
                    # which says what really happened) instead of a claim followed by its correction.
                    spoken.pop()
                    session.messages[-1]["content"] = [b for b in reply.content if b.get("type") != "text"]
                session.messages.append({"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": call.id, "content": json.dumps(result, ensure_ascii=False)}
                    for call, result in outcomes]})
                if session.ended:
                    break
                if config.SPEAK_WITH_TOOLS and self._already_answered(reply, outcomes):
                    break  # it already said the right thing and nothing went wrong: save a model request
            else:
                raise RuntimeError("too many tool rounds in one turn")
            session.failed_turns = 0
        except Exception as exc:  # model or network problem: apologise and keep the call alive. History stays as it is:
            # a failed request never adds a message, and finished tool rounds must stay so the model knows their effects.
            session.flags.append(f"agent error: {describe_error(exc)}")
            session.failed_turns += 1
            spoken = [session.language.fallback_line]
            if session.failed_turns >= config.HANDOVER_AFTER_FAILURES and not session.ended:
                spoken = [self._hand_over(session, toolbox, describe_error(exc))]

        text = " ".join(spoken).strip()
        if _COMMITMENT_WORDS.search(text):
            session.flags.append(f"agent mentioned a commitment word: {text[:80]}")
        session.log_turn("agent", text, latency_ms=round((time.perf_counter() - started) * 1000),
                         timing=" → ".join(timing))
        session.save()
        return text

    def _hand_over(self, session: CallSession, toolbox: Toolbox, error: str) -> str:
        """The model is down, not just slow: a person from the sales team calls back. Logged as an urgent escalation
        with what happened, and the call ends politely; an unconfirmed order is kept as a draft, never placed."""
        self.world.records.add("escalation", session.retailer.id, session.call_id, reason="technical_failure",
                               urgency="p1", summary=f"The AI could not reply {session.failed_turns} times in a row "
                                                     f"({error}). Please call the retailer back.")
        toolbox.end_call("ESCALATED", "Handed over to the sales team after repeated technical failures.")
        return HANDOVER_LINES.get(session.language.name, HANDOVER_LINES["English"])

    @staticmethod
    def _already_answered(reply, outcomes) -> bool:
        """True when the model spoke a real reply (not a filler) alongside tools that all succeeded, none of which
        returned something to read out or an instruction to act on. Then no follow-up request is needed."""
        return (len(reply.text.split()) >= 3
                and all(result.get("ok") and "instruction" not in result for _, result in outcomes)
                and not any(call.name in _READ_OUT_TOOLS for call, _ in outcomes))
