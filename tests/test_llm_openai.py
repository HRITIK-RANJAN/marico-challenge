"""The OpenAI-compatible adapter: history translation, reply parsing and provider choice, all offline."""
import json
from types import SimpleNamespace as NS

import pytest

from app import config, llm
from app.llm import ModelTimeout, OpenAICompatLLM, _clean_schema, _to_openai_messages, describe_error
from app.tools import TOOLS


def fake_client(message, finish="stop", seen=None):
    def create(**request):
        if seen is not None:
            seen.append(request)
        return NS(choices=[NS(message=message, finish_reason=finish)])

    return NS(chat=NS(completions=NS(create=create)))


def make(client, provider="groq", fallbacks=()):
    adapter = OpenAICompatLLM.__new__(OpenAICompatLLM)
    adapter.provider, adapter.model, adapter.client = provider, "m", client
    adapter.models = ["m", *fallbacks]
    return adapter


class StatusError(Exception):
    def __init__(self, status_code):
        super().__init__(f"Error code: {status_code}")
        self.status_code = status_code


def test_overloaded_model_falls_back_to_the_next_one():
    tried = []

    def create(**request):
        tried.append(request["model"])
        if request["model"] == "m":
            raise StatusError(503)
        return NS(choices=[NS(message=NS(content="ok", tool_calls=None), finish_reason="stop")])

    adapter = make(NS(chat=NS(completions=NS(create=create))), fallbacks=("backup",))
    assert adapter.complete([], [], TOOLS).text == "ok" and tried == ["m", "backup"]


def test_errors_that_another_model_cannot_fix_are_raised_at_once():
    tried = []

    def create(**request):
        tried.append(request["model"])
        raise StatusError(401)

    with pytest.raises(StatusError):
        make(NS(chat=NS(completions=NS(create=create))), fallbacks=("backup",)).complete([], [], TOOLS)
    assert tried == ["m"]


class APITimeoutError(Exception):
    """Named like the SDK's timeout error."""


def test_a_slow_model_is_swapped_for_the_next_one():
    tried = []

    def create(**request):
        tried.append(request["model"])
        if request["model"] == "m":
            raise APITimeoutError("Request timed out.")
        return NS(choices=[NS(message=NS(content="ok", tool_calls=None), finish_reason="stop")])

    adapter = make(NS(chat=NS(completions=NS(create=create))), fallbacks=("backup",))
    assert adapter.complete([], [], TOOLS).text == "ok" and tried == ["m", "backup"]


def test_after_a_timeout_the_model_that_answered_leads_so_later_turns_dont_wait_again():
    tried = []

    def create(**request):
        tried.append(request["model"])
        if request["model"] == "m":
            raise APITimeoutError("Request timed out.")
        return NS(choices=[NS(message=NS(content="ok", tool_calls=None), finish_reason="stop")])

    adapter = make(NS(chat=NS(completions=NS(create=create))), fallbacks=("backup",))
    adapter.complete([], [], TOOLS)
    assert adapter.trace[0].startswith("m too slow") and adapter.trace[1].startswith("backup ")
    tried.clear()
    adapter.complete([], [], TOOLS)
    assert tried == ["backup"]  # straight to the model that answered: no second 12 s wait
    adapter._preferred = ("backup", 0.0)  # once the preference expires, the main model gets its chance again
    tried.clear()
    adapter.complete([], [], TOOLS)
    assert tried[0] == "m"


def test_after_two_slow_models_it_gives_up_instead_of_keeping_the_retailer_waiting():
    tried = []

    def create(**request):
        tried.append(request["model"])
        raise APITimeoutError("Request timed out.")

    adapter = make(NS(chat=NS(completions=NS(create=create))), fallbacks=("backup", "third"))
    with pytest.raises(ModelTimeout) as raised:
        adapter.complete([], [], TOOLS)
    assert tried == ["m", "backup"]  # no third wait, and no pause-and-retry
    assert describe_error(raised.value) == f"no answer within {config.LLM_TIMEOUT_S:g}s from m or backup (LLM_TIMEOUT_S)"


@pytest.mark.parametrize("code, words", [(429, "quota"), (503, "overloaded"), (401, "key"), (404, "MODEL")])
def test_errors_are_explained_in_plain_words(code, words):
    assert words in llm.describe_error(StatusError(code))


def test_history_is_translated_to_openai_format():
    history = [
        {"role": "user", "content": "Haan boliye"},
        {"role": "assistant", "content": [
            {"type": "text", "text": "Ji."},
            {"type": "tool_use", "id": "c1", "name": "verify_identity", "input": {"is_correct_party": True},
             "extra_content": {"google": {"thought_signature": "sig"}}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "c1", "content": '{"ok": true}'}]},
    ]
    out = _to_openai_messages([{"type": "text", "text": "Be Priya."}], history)
    assert out[0] == {"role": "system", "content": "Be Priya."}
    assert out[1] == {"role": "user", "content": "Haan boliye"}
    call = out[2]["tool_calls"][0]
    assert out[2]["content"] == "Ji." and call["id"] == "c1" and call["extra_content"]["google"]["thought_signature"] == "sig"
    assert json.loads(call["function"]["arguments"]) == {"is_correct_party": True}
    assert out[3] == {"role": "tool", "tool_call_id": "c1", "content": '{"ok": true}'}


def test_schema_cleaning_removes_unsupported_keywords():
    cleaned = _clean_schema({"type": "object", "additionalProperties": False, "strict": True,
                             "properties": {"a": {"type": "string", "additionalProperties": False}}})
    assert cleaned == {"type": "object", "properties": {"a": {"type": "string"}}}


def test_reply_with_tool_call_is_parsed_and_keeps_signature():
    tc = NS(id="", function=NS(name="end_call", arguments='{"disposition": "NOT_INTERESTED"}'),
            model_extra={"extra_content": {"google": {"thought_signature": "s"}}})
    seen = []
    adapter = make(fake_client(NS(content="Dhanyavaad", tool_calls=[tc]), finish="tool_calls", seen=seen))
    reply = adapter.complete([{"type": "text", "text": "sys"}], [{"role": "user", "content": "nahi"}], TOOLS)
    assert reply.text == "Dhanyavaad" and reply.stop_reason == "tool_use"
    assert reply.tool_calls[0].name == "end_call" and reply.tool_calls[0].input == {"disposition": "NOT_INTERESTED"}
    assert reply.tool_calls[0].id  # an id is made up when the provider sends none
    assert reply.content[1]["extra_content"] == {"google": {"thought_signature": "s"}}
    assert len(seen[0]["tools"]) == len(TOOLS) and "additionalProperties" not in json.dumps(seen[0]["tools"])


def test_plain_reply_and_length_stop():
    reply = make(fake_client(NS(content=" Namaste! ", tool_calls=None), finish="length")).complete([], [], TOOLS)
    assert reply.text == "Namaste!" and reply.stop_reason == "max_tokens" and not reply.tool_calls


def test_gemini_retries_without_reasoning_effort_if_rejected():
    attempts = []

    def create(**request):
        attempts.append("reasoning_effort" in request)
        if "reasoning_effort" in request:
            raise RuntimeError("unknown field reasoning_effort")
        return NS(choices=[NS(message=NS(content="ok", tool_calls=None), finish_reason="stop")])

    adapter = make(NS(chat=NS(completions=NS(create=create))), provider="gemini")
    assert adapter.complete([], [], TOOLS).text == "ok" and attempts == [True, False]


def test_default_llm_picks_provider_from_environment(monkeypatch):
    for var in ("LLM_PROVIDER", "GEMINI_API_KEY", "GOOGLE_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY", "LLM_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    adapter = llm.default_llm()
    assert isinstance(adapter, OpenAICompatLLM) and adapter.provider == "gemini" and "gemini" in adapter.model
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    monkeypatch.setenv("GROQ_API_KEY", "g")
    assert llm.default_llm().provider == "groq"


def test_missing_key_gives_clear_error(monkeypatch):
    for var in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "LLM_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        OpenAICompatLLM("gemini")
