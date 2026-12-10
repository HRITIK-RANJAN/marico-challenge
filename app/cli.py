"""Command line tools:  python -m app.cli plan | insights R003 | data | check | speed | chat R003"""
import argparse
import json
import re
import tempfile
import time
from pathlib import Path

from app import config
from app.agent import Agent, CallBlocked
from app.llm import OpenAICompatLLM, default_llm, describe_error
from app.planner import demo_now, plan
from app.recommend import cross_sell, declined_recently, replenishment, substitutes
from app.tts import Speech
from app.world import World


def show_plan(world: World, limit: int) -> None:
    rows = plan(world)
    print(f"Call queue for {demo_now():%Y-%m-%d %H:%M} IST  ({sum(r.eligible for r in rows)} eligible of {len(rows)})\n")
    print(f"{'ID':5} {'Retailer':26} {'City':11} {'Lang':9} {'Window':12} {'Score':>5} {'Lines':>5} {'Value':>8}")
    for r in [r for r in rows if r.eligible][:limit]:
        print(f"{r.retailer_id:5} {r.name[:26]:26} {r.city:11} {r.language:9} {r.window:12} {r.score:5.1f} {r.lines:5} {r.value:8,.0f}")
    print("\nBlocked:")
    for r in [r for r in rows if not r.eligible][:limit]:
        print(f"{r.retailer_id:5} {r.name[:26]:26} {r.blocked_reason}")


def show_insights(world: World, retailer_id: str) -> None:
    """What the agent would bring up on a call to this retailer, and why: the business logic, without a model."""
    store, inv = world.store, world.inventory
    r = store.retailers.get(retailer_id)
    if r is None:
        print(f"Unknown retailer {retailer_id}")
        return
    row = next(row for row in plan(world) if row.retailer_id == retailer_id)
    print(f"{r.id} {r.name}, {r.city} · {r.language} · distributor {r.distributor_id} · window {r.window}")
    print(f"Call now: {'yes' if row.eligible else 'no, ' + row.blocked_reason} · priority {row.score:.1f}/100"
          f" ({'; '.join(row.reasons)})\n")
    print("Reorder suggestions (best first):")
    for s in replenishment(store, inv, r):
        p = store.products[s.sku_id]
        print(f"  {p.label:34} {s.qty:>4} × Rs {p.price:<6g} = Rs {s.value:>7,.0f}   {s.reason}")
    pitch = cross_sell(store, inv, r, declined_recently(world.records, r))
    if pitch:
        print(f"\nCross-sell (one per call): {store.products[pitch.sku_id].label} × {pitch.qty}: {pitch.reason}")
    out = [h.sku_id for h in store.history(r.id) if inv.available(r.distributor_id, h.sku_id) == 0]
    for sku in out:
        alts = ", ".join(p.label for p in substitutes(store, inv, r, sku)) or "none in stock"
        print(f"Out of stock at {r.distributor_id}: {store.products[sku].label} → offer {alts}")


def show_data_report(world: World) -> None:
    print("\n".join(f"- {note}" for note in world.store.validate()))


def _ping(llm, model: str) -> str:
    """Send one tiny request; return 'OK (1.2 s)' or why it failed."""
    started = time.perf_counter()
    try:
        if isinstance(llm, OpenAICompatLLM):
            llm.client.chat.completions.create(model=model, max_tokens=200,
                                               messages=[{"role": "user", "content": "Reply with the word OK."}])
        else:
            llm.client.messages.create(model=model, max_tokens=200,
                                       messages=[{"role": "user", "content": "Reply with the word OK."}])
    except Exception as exc:
        return f"FAILED: {describe_error(exc)}"
    return f"OK ({time.perf_counter() - started:.1f} s)"


def check_model() -> None:
    """Which models answer right now with the configured key? Uses one small request per model."""
    llm = default_llm()
    models = list(getattr(llm, "models", [llm.model]))
    if isinstance(llm, OpenAICompatLLM):
        print(f"Provider: {llm.provider}")
        try:
            listed = [m.id.removeprefix("models/") for m in llm.client.models.list()]
        except Exception as exc:
            listed = []
            print(f"Could not list models: {describe_error(exc)}")
        skip = ("image", "tts", "audio", "live", "embed", "vision", "guard")
        chat_models = [m for m in listed if not any(word in m for word in skip)]
        if chat_models:
            print(f"Chat models this key can see ({len(chat_models)}): {', '.join(chat_models[:25])}")
        if llm.provider == "gemini":  # also try a few Flash models: fast and on the free tier
            models += [m for m in chat_models if "flash" in m and m not in models][:4]
    print()
    working = []
    for model in models:
        result = _ping(llm, model)
        print(f"  {model:40} {result}")
        if result.startswith("OK"):
            working.append(model)
    if working and isinstance(llm, OpenAICompatLLM):
        print(f"\nTo use these:  export MODEL={working[0]}" +
              (f" FALLBACK_MODELS={','.join(working[1:])}" if len(working) > 1 else ""))
    elif not working:
        print("\nNo model answered. Free tiers have per-minute and per-day limits: wait and retry, or use another key.")
    speech = Speech()
    started = time.perf_counter()
    audio = speech.speak("नमस्ते! मैं Marico की सहायक प्रिया बोल रही हूँ।", "hi-IN")
    if audio:
        print(f"\nVoice: {speech.label}: OK ({time.perf_counter() - started:.1f} s, {len(audio) // 1024} KB of audio)")
    else:
        print(f"\nVoice: {speech.label}" + (f": {speech.last_error}" if speech.last_error else
                                            " (set SARVAM_API_KEY or GEMINI_API_KEY for a natural server voice)"))


# Three real turns of the R003 demo call, each with the outcome a good model must produce. The first makes the agent
# talk about herself, which shows whether the model keeps her (Priya's) feminine Hindi.
SPEED_TURNS = [("नमस्ते, आप कौन बोल रहे हैं?", "say she is Marico's AI assistant",
                lambda s: "Marico" in s.transcript[-1]["text"]),
               ("हाँ जी, Friends Provisions ही है, मैं सुप्रिया बोल रही हूँ।", "verify the shop",
                lambda s: s.verified),
               ("Parachute नारियल तेल 500 ml के 12 पीस दे दो।", "add Parachute 500 ml × 12",
                lambda s: any(l["sku_id"] == "P001" and l["qty"] == 12 for l in s.cart.snapshot()["lines"]))]
# The agent speaking of herself in the masculine ("बात कर रहा हूँ"): a weaker model's slip, heard by every retailer.
_MASCULINE_SELF = re.compile(r"(?<![\u0900-\u097F])(रहा|करता|सकता|देता|लेता|बताता|देखता|चाहता|बोलता|पाता)\s+हू[ँं]")


def hindi_quality(replies: list[str], world: World, shop: str) -> list[str]:
    """Problems in how the replies are written, beyond being correct: wrong gender for the agent, and everyday words
    in English letters (the Hindi voice then switches accent mid-sentence). Brand, product and pack names may stay
    in English letters."""
    allowed = {w.lower() for p in world.store.products.values() for w in re.findall(r"[A-Za-z]+", f"{p.name} {p.pack}")}
    allowed |= {w.lower() for w in re.findall(r"[A-Za-z]+", f"{shop} {config.AGENT_NAME}")}
    allowed |= {"marico", "ai", "ml", "kg", "g", "litre", "liter", "rs", "ji"}
    problems = []
    for text in replies:
        if slip := _MASCULINE_SELF.search(text):
            problems.append(f'masculine "{slip.group(0)}"')
        problems += [f'"{w}" in English letters' for w in re.findall(r"[A-Za-z]+", text) if w.lower() not in allowed]
    return list(dict.fromkeys(problems))  # each problem once


def speed_test() -> None:
    """Which model answers correctly, in good Hindi, fastest? Plays three real turns of a demo call on each model
    your key can use (same prompt, tools and thinking level as the live agent). A model is recommended only if its
    answers are right AND well written; among those, the fastest wins."""
    base = default_llm()
    models = list(getattr(base, "models", [base.model]))
    if isinstance(base, OpenAICompatLLM) and base.provider == "gemini":
        try:
            listed = [m.id.removeprefix("models/") for m in base.client.models.list()]
        except Exception as exc:
            print(f"Could not list models: {describe_error(exc)}")
            listed = []
        skip = ("image", "tts", "audio", "live", "embed", "vision", "guard")
        models += [m for m in listed if "flash" in m and m not in models and not any(w in m for w in skip)][:5]
    print(f"Testing {len(models)} model(s), {len(SPEED_TURNS)} turns each, thinking level '{config.EFFORT}'. "
          "About a minute.\n")
    results = []
    with tempfile.TemporaryDirectory() as tmp:  # a throwaway world: no stock held, no call logs written
        for model in models:
            llm = default_llm()
            llm.model = model
            if isinstance(llm, OpenAICompatLLM):
                llm.models, llm._discovered = [model], []  # this model only: no fallbacks during the test
            world = World(out_dir=Path(tmp) / model.replace("/", "_"))
            agent = Agent(world, llm)
            session, _ = agent.start_call("R003")
            seconds, correct, notes = [], True, []
            for text, goal, ok in SPEED_TURNS:
                started = time.perf_counter()
                agent.say(session, text)
                seconds.append(time.perf_counter() - started)
                error = next((f for f in session.flags if f.startswith("agent error")), "")
                if error or not ok(session):
                    correct = False
                    notes.append(error.removeprefix("agent error: ") or f"did not {goal}")
                    break
            replies = [t["text"] for t in session.transcript[1:] if t["speaker"] == "agent"]
            style = hindi_quality(replies, world, session.retailer.name) if correct else []
            results.append((model, correct, not style, seconds))
            verdict = "FAIL" if not correct else "OK  " if not style else "WEAK"
            turns = " + ".join(f"{t:.1f} s" for t in seconds)
            print(f"  {model:36} {verdict}  {turns}" + (f"   ({'; '.join(notes + style)})" if notes or style else ""))
    by_speed = lambda r: sum(r[3]) / len(r[3])
    good = sorted((r for r in results if r[1] and r[2]), key=by_speed)
    if not good:
        weak = sorted((r for r in results if r[1]), key=by_speed)
        if not weak:
            print("\nNo model passed; the reasons are above. A rate limit clears in about a minute: then retry.")
            return
        print("\nNo model wrote clean Hindi in this run (WEAK above); the fastest correct one is used meanwhile.")
        good = weak
    best = good[0]
    print(f"\nBest model: {best[0]} ({by_speed(best):.1f} s per turn on average): correct"
          + (" and well-written Hindi." if best[2] else "."))
    if isinstance(base, OpenAICompatLLM):
        backups = ",".join(r[0] for r in good[1:3])
        print(f"Use it:  export MODEL={best[0]}" + (f" FALLBACK_MODELS={backups}" if backups else "") +
              "   (then restart the server)")


def _show_tools(entries: list[dict]) -> None:
    """One line per tool the agent used: what it asked for and what the code answered."""
    for e in entries:
        result = e.get("result", {})
        outcome = "ok" if result.get("ok") else result.get("error", "error")
        args = ", ".join(f"{k}={v}" for k, v in e.get("args", {}).items() if v not in ("", None, [], False))
        print(f"  [tool] {e['tool']}({args[:100]}) -> {outcome}")


def chat(world: World, retailer_id: str, trace: bool = False) -> None:
    """Talk to the agent as the retailer, in the terminal (text only). Type 'quit' to hang up.
    With `trace`, every tool the agent uses is printed, to show how each decision was made."""
    agent = Agent(world, default_llm())
    try:
        session, opening = agent.start_call(retailer_id)
    except CallBlocked as blocked:
        print(f"Call blocked: {blocked}")
        return
    print(f"[calling {session.retailer.name}, {session.retailer.city}, {session.language.name}]\n")
    print(f"Agent: {opening}")
    shown_flags = shown_tools = 0
    while not session.ended:
        try:
            said = input("You:   ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if said.lower() in {"quit", "exit"}:
            break
        if said:
            reply = agent.say(session, said)
            if trace:
                _show_tools(session.tool_log[shown_tools:])
                shown_tools = len(session.tool_log)
            print(f"Agent: {reply}")
        for flag in session.flags[shown_flags:]:
            print(f"  [flag] {flag}")
        shown_flags = len(session.flags)
    if not session.ended:
        session.finish("DROPPED")
    print(f"\n[call {session.disposition}]")
    if session.order:
        print(json.dumps(session.order, indent=2, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(prog="app.cli", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    plan_cmd = sub.add_parser("plan", help="show today's call queue")
    plan_cmd.add_argument("--limit", type=int, default=15)
    insights_cmd = sub.add_parser("insights", help="what the agent would recommend to a retailer, and why")
    insights_cmd.add_argument("retailer_id", help="e.g. R003")
    sub.add_parser("data", help="data quality report")
    sub.add_parser("check", help="test the configured model key: which models answer, and how fast")
    sub.add_parser("speed", help="find the fastest model that answers correctly in good Hindi (3 real call turns each)")
    chat_cmd = sub.add_parser("chat", help="text chat with the agent as a retailer")
    chat_cmd.add_argument("retailer_id", help="e.g. R003")
    chat_cmd.add_argument("--trace", action="store_true", help="print each tool the agent uses, and its result")
    args = parser.parse_args()

    if args.command == "check":
        check_model()
        return
    if args.command == "speed":
        speed_test()
        return
    world = World()
    if args.command == "plan":
        show_plan(world, args.limit)
    elif args.command == "insights":
        show_insights(world, args.retailer_id.upper())
    elif args.command == "data":
        show_data_report(world)
    else:
        chat(world, args.retailer_id, args.trace)


if __name__ == "__main__":
    main()
