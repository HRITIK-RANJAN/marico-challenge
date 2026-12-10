"""The only module that talks to a language model. Everything else depends on the small `LLM` interface,
so tests can swap in a scripted model and run without an API key.

Two adapters: `ClaudeLLM` (Anthropic) and `OpenAICompatLLM` (Gemini, Groq, OpenRouter, Ollama or any server that speaks
the OpenAI chat format). The conversation history stays in one internal format (Claude-style content blocks); the
OpenAI adapter translates it on every request. `default_llm()` picks the adapter from environment variables."""
import itertools
import json
import os
import time
from dataclasses import dataclass, field
from typing import Protocol

from app import config


@dataclass
class ToolCall:
    id: str
    name: str
    input: dict


@dataclass
class LLMReply:
    content: list  # exactly what the model returned; appended to the history untouched
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    stop_reason: str = "end_turn"


class LLM(Protocol):
    def complete(self, system: list[dict], messages: list[dict], tools: list[dict]) -> LLMReply: ...


class ClaudeLLM:
    """Claude through the Messages API. Credentials come from the environment (ANTHROPIC_API_KEY or `ant auth login`)."""

    def __init__(self, model: str = config.MODEL):
        import anthropic  # imported here so tests and the data tools work without the SDK configured

        self.client = anthropic.Anthropic(max_retries=config.LLM_MAX_RETRIES, timeout=config.LLM_TIMEOUT_S)
        self.model = model

    def complete(self, system: list[dict], messages: list[dict], tools: list[dict]) -> LLMReply:
        request = dict(model=self.model, max_tokens=config.MAX_TOKENS, system=system, tools=tools, messages=messages,
                       output_config={"effort": config.EFFORT})
        if config.ENABLE_FALLBACKS:  # if a safety classifier declines, the API re-runs the turn on the fallback model
            response = self.client.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks=[{"model": config.FALLBACK_MODEL}], **request)
        else:
            response = self.client.messages.create(**request)
        blocks = response.content
        return LLMReply(
            content=blocks,
            text=" ".join(b.text.strip() for b in blocks if b.type == "text" and b.text.strip()),
            tool_calls=[ToolCall(b.id, b.name, dict(b.input)) for b in blocks if b.type == "tool_use"],
            stop_reason=response.stop_reason,
        )


# --- OpenAI-compatible providers (free tiers available) ------------------------------------------------------------

# name -> (base url, API-key environment variables, default model)
PROVIDERS = {
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai/", ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
               "gemini-3-flash-preview"),
    "groq": ("https://api.groq.com/openai/v1", ("GROQ_API_KEY",), "llama-3.3-70b-versatile"),
    "openrouter": ("https://openrouter.ai/api/v1", ("OPENROUTER_API_KEY",), "openai/gpt-oss-120b:free"),
    "ollama": ("http://localhost:11434/v1", (), "qwen3:8b"),
}
_STOP_REASONS = {"stop": "end_turn", "tool_calls": "tool_use", "length": "max_tokens", "content_filter": "refusal"}
_TRY_NEXT_MODEL = {429, 500, 502, 503, 504}  # rate-limited or overloaded: another model may still answer
_NOT_CHAT = ("image", "tts", "audio", "live", "embed", "vision", "guard")  # model names that can't hold a conversation
_call_ids = itertools.count(1)


def _first_env(names) -> str:
    return next((os.environ[n] for n in names if os.environ.get(n)), "")


def _clean_schema(schema):
    """Drop schema keywords that some providers reject (`strict`, `additionalProperties`)."""
    if isinstance(schema, dict):
        return {k: _clean_schema(v) for k, v in schema.items() if k not in ("additionalProperties", "strict")}
    if isinstance(schema, list):
        return [_clean_schema(v) for v in schema]
    return schema


def _to_openai_messages(system: list[dict], messages: list[dict]) -> list[dict]:
    """Translate Claude-style history (text / tool_use / tool_result blocks) into OpenAI chat messages."""
    out = [{"role": "system", "content": "\n\n".join(b["text"] for b in system if b.get("text"))}]
    for message in messages:
        content = message["content"]
        if isinstance(content, str):
            out.append({"role": message["role"], "content": content})
        elif message["role"] == "assistant":
            text = " ".join(b["text"] for b in content if b["type"] == "text")
            calls = []
            for b in content:
                if b["type"] != "tool_use":
                    continue
                call = {"id": b["id"], "type": "function",
                        "function": {"name": b["name"], "arguments": json.dumps(b["input"], ensure_ascii=False)}}
                if b.get("extra_content"):  # e.g. Gemini's thought signature; must be sent back unchanged
                    call["extra_content"] = b["extra_content"]
                calls.append(call)
            entry = {"role": "assistant", "content": text or None}
            if calls:
                entry["tool_calls"] = calls
            out.append(entry)
        else:  # a user turn made of tool results
            out += [{"role": "tool", "tool_call_id": b["tool_use_id"], "content": b["content"]} for b in content]
    return out


class ModelTimeout(Exception):
    """The model, and the one tried after it, both took longer than LLM_TIMEOUT_S."""


class OpenAICompatLLM:
    """Any provider that speaks the OpenAI chat-completions format, including tool calls."""

    def __init__(self, provider: str = "gemini", model: str | None = None):
        from openai import OpenAI  # imported here so tests and the data tools work without the SDK configured

        base_url, key_vars, default_model = PROVIDERS[provider]
        base_url = os.getenv("LLM_BASE_URL", base_url)
        api_key = _first_env(("LLM_API_KEY",) + key_vars) or ("ollama" if provider == "ollama" else "")
        if not api_key:
            raise RuntimeError(f"No API key for {provider}: set {' or '.join(key_vars) or 'LLM_API_KEY'}")
        self.provider, self.model = provider, model or os.getenv("MODEL") or default_model
        # Tried in order when a model is rate-limited or overloaded, e.g. FALLBACK_MODELS="model-a,model-b".
        self.models = [self.model] + [m.strip() for m in os.getenv("FALLBACK_MODELS", "").split(",") if m.strip()]
        self._discovered: list[str] | None = None  # other models the key can use, looked up only when needed
        # No SDK retries: they wait out rate limits for up to a minute. Switching model is faster (see _answer).
        self.client = OpenAI(base_url=base_url, api_key=api_key, max_retries=0, timeout=config.LLM_TIMEOUT_S)

    def _create(self, request: dict):
        if self.provider == "gemini":
            request["reasoning_effort"] = config.EFFORT  # keeps replies fast; thinking tokens are the main delay
        try:
            return self.client.chat.completions.create(**request)
        except Exception as exc:
            if "reasoning_effort" not in request or "reasoning" not in str(exc).lower():
                raise
            request.pop("reasoning_effort")  # this model does not accept the setting: retry without it
            return self.client.chat.completions.create(**request)

    def _answer(self, request: dict):
        """Main model first, then fallbacks; if all are busy, pause once and give the main model one more try.
        A model that is too slow gets one other model to try, no more: the retailer is waiting on the line.
        `self.trace` records each attempt and its time, so the console can show where a slow turn went."""
        self.trace = []
        busy, slow = None, []
        for model in self._candidates():
            started = time.perf_counter()
            try:
                response = self._create(dict(request, model=model))
            except Exception as exc:
                took = time.perf_counter() - started
                if "Timeout" in type(exc).__name__:
                    self.trace.append(f"{model} too slow ({took:.1f} s)")
                    slow.append(model)
                    if len(slow) == 2:
                        break
                elif getattr(exc, "status_code", None) not in _TRY_NEXT_MODEL:
                    raise
                else:
                    self.trace.append(f"{model} busy ({exc.status_code})")
                busy = exc
                continue
            self.trace.append(f"{model} {time.perf_counter() - started:.1f} s")
            if slow:  # the usual model was too slow: lead with the one that answered for a while, so later turns
                self._preferred = (model, time.time() + config.PREFER_FASTER_MODEL_S)  # don't each wait it out
            return response
        if slow:
            raise ModelTimeout(f"no answer within {config.LLM_TIMEOUT_S:g}s from {' or '.join(slow)} (LLM_TIMEOUT_S)")
        time.sleep(config.LLM_BUSY_PAUSE_S)
        try:
            return self._create(dict(request, model=self.models[0]))
        except Exception:
            raise busy from None

    def _candidates(self):
        """Models in the order to try them. A model that stood in for a too-slow one leads for a while."""
        order = list(self.models)
        preferred, until = getattr(self, "_preferred", None) or ("", 0.0)
        if preferred and time.time() < until:
            order = [preferred] + [m for m in order if m != preferred]
        yield from order
        if getattr(self, "_discovered", None) is None:  # looked up only when the configured models all fail
            self._discovered = self._discover_fallbacks()
        yield from (m for m in self._discovered if m not in order)

    def _discover_fallbacks(self, limit: int = 3) -> list[str]:
        """Gemini only, when FALLBACK_MODELS is not set: other Flash models this key can use, stable ones first."""
        if self.provider != "gemini" or os.getenv("FALLBACK_MODELS"):
            return []
        try:
            names = [m.id.removeprefix("models/") for m in self.client.models.list()]
        except Exception:
            return []
        flash = [n for n in names if "flash" in n and n not in self.models and not any(w in n for w in _NOT_CHAT)]
        return sorted(flash, key=lambda n: ("preview" in n or "exp" in n, n))[:limit]

    def complete(self, system: list[dict], messages: list[dict], tools: list[dict]) -> LLMReply:
        request = dict(
            max_tokens=config.MAX_TOKENS, messages=_to_openai_messages(system, messages),
            tools=[{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                      "parameters": _clean_schema(t["input_schema"])}} for t in tools])
        response = self._answer(request)
        choice = response.choices[0]
        text = (choice.message.content or "").strip()
        content, calls = ([{"type": "text", "text": text}] if text else []), []
        for tc in choice.message.tool_calls or []:
            call_id = tc.id or f"call_{next(_call_ids)}"
            args = json.loads(tc.function.arguments or "{}")
            block = {"type": "tool_use", "id": call_id, "name": tc.function.name, "input": args}
            if extra := (getattr(tc, "model_extra", None) or {}).get("extra_content"):
                block["extra_content"] = extra
            content.append(block)
            calls.append(ToolCall(call_id, tc.function.name, args))
        stop = "tool_use" if calls else _STOP_REASONS.get(choice.finish_reason, "end_turn")
        return LLMReply(content=content, text=text, tool_calls=calls, stop_reason=stop)


def describe_error(exc: Exception) -> str:
    """One plain-English line for the console, so a failed call says why."""
    if isinstance(exc, ModelTimeout):
        return str(exc)
    code = getattr(exc, "status_code", None)
    reasons = {401: "API key rejected: check the key", 403: "this API key may not use this model",
               404: "model not found: check MODEL", 429: "rate limit or free-tier quota reached: wait a minute, or set "
               "MODEL / FALLBACK_MODELS (run: python -m app.cli check)", 503: "the model is overloaded right now: retry, "
               "or set FALLBACK_MODELS (run: python -m app.cli check)"}
    if code in reasons:
        return f"{code} {reasons[code]}"
    if code and code >= 500:
        return f"{code} provider error: retry later"
    name = type(exc).__name__
    if "Timeout" in name:
        return f"no answer within {config.LLM_TIMEOUT_S:g}s (LLM_TIMEOUT_S)"
    if "Connection" in name:
        return "cannot reach the model provider: check the network"
    return f"{name}: {str(exc)[:200]}"


def default_llm() -> LLM:
    """Pick the model adapter. LLM_PROVIDER = claude | gemini | groq | openrouter | ollama; if unset, use whichever
    provider has an API key in the environment (Gemini first)."""
    provider = os.getenv("LLM_PROVIDER", "").lower()
    if not provider:
        provider = next((name for name, (_, keys, _) in PROVIDERS.items() if _first_env(keys)), "claude")
    return ClaudeLLM() if provider == "claude" else OpenAICompatLLM(provider)
