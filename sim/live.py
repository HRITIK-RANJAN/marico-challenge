"""Run scenarios end to end: the real agent talks to an LLM-played retailer, then the outcome is checked.

    python -m sim.live                 # all scenarios (19 from the workbook + the live-test surprises)
    python -m sim.live CS04 CS13       # selected ones
    python -m sim.live --pause 5       # wait between turns: free keys allow only a few requests a minute
    python -m sim.live --turns 20      # allow longer conversations

Uses the agent's own model setup (a free GEMINI_API_KEY works; see `python -m app.cli check`). The retailer is played
by the same provider, by SIM_MODEL if set. Writes out/sim_report.md (results and every transcript) and
out/sim_report.json. Each scenario costs a few dozen requests: on a free key, run a few at a time.
Exit codes: 0 all passed, 1 some failed, 2 cannot run.
"""
import argparse
import json
import os
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from app import config
from app.agent import Agent
from app.llm import OpenAICompatLLM, default_llm
from app.world import World
from sim.scenarios import SCENARIOS, Scenario

CLAUDE_RETAILER_MODEL = "claude-sonnet-5-5"
RETAILER_RULES = ("You are a shop owner on a phone call. Reply with one short spoken line in your language. "
                  "Never mention you are an AI. End the call (say goodbye) once your goal is met.")


class SimulatedRetailer:
    """The retailer side of the call, played by an LLM (any provider the agent can use). Anything with
    `reply(transcript) -> str` can replace it."""

    def __init__(self, scenario: Scenario, shop: str, city: str, llm=None):
        self.llm = llm or default_llm()
        self.system = f"You are the owner of {shop} in {city}. {scenario.persona}\n{RETAILER_RULES}"

    def reply(self, transcript: list[dict]) -> str:
        messages: list[dict] = []
        for turn in transcript:  # the agent's lines are the "user" side from the retailer's point of view
            role = "user" if turn["speaker"] == "agent" else "assistant"
            if not turn["text"]:
                continue
            if messages and messages[-1]["role"] == role:
                messages[-1]["content"] += " " + turn["text"]
            else:
                messages.append({"role": role, "content": turn["text"]})
        if not messages or messages[-1]["role"] != "user":
            messages.append({"role": "user", "content": "(silence)"})
        for _ in range(2):  # a thinking model can spend its whole budget thinking: ask once more
            if text := self._ask(messages):
                return text
        return "Hello?"

    def _ask(self, messages: list[dict]) -> str:
        if isinstance(self.llm, OpenAICompatLLM):  # Gemini, Groq, OpenRouter, Ollama: same rotation on busy models
            request = {"max_tokens": 1024, "messages": [{"role": "system", "content": self.system}, *messages]}
            if os.getenv("SIM_MODEL"):
                request["model"] = os.environ["SIM_MODEL"]
                response = self.llm._create(request)
            else:
                response = self.llm._answer(request)
            return (response.choices[0].message.content or "").strip()
        # Claude: Sonnet always thinks, so give it room and keep effort low; the retailer's lines are short.
        response = self.llm.client.messages.create(model=os.getenv("SIM_MODEL") or CLAUDE_RETAILER_MODEL,
                                                   max_tokens=1024, system=self.system, messages=messages,
                                                   output_config={"effort": "low"})
        return " ".join(b.text for b in response.content if b.type == "text").strip()


def run_scenario(scenario: Scenario, make_llm, make_retailer, turns: int = 14, pause: float = 0.0) -> dict:
    """Play one scenario on a fresh world. `make_llm()` builds the agent's model, `make_retailer(scenario, retailer)`
    builds the simulated retailer. Returns a result dict (id, passed, failures, turns, avg_latency_ms, transcript)."""
    world = World(out_dir=Path(tempfile.mkdtemp(prefix="sim_")))
    agent = Agent(world, make_llm())
    simulated = make_retailer(scenario, world.store.retailers[scenario.retailer_id])
    session, _ = agent.start_call(scenario.retailer_id)
    used = 0
    while not session.ended and used < turns:
        agent.say(session, simulated.reply(session.transcript))
        used += 1
        if pause and not session.ended:
            time.sleep(pause)

    failures = scenario.run_checks(world, session)
    if not session.ended:
        failures.append(f"the call did not end within {turns} turns")
    failures += [f for f in session.flags if f.startswith(("agent error", "tool error"))]
    latencies = [t["latency_ms"] for t in session.transcript if t["speaker"] == "agent" and t["latency_ms"] is not None]
    return {"id": scenario.id, "name": scenario.name, "passed": not failures, "failures": failures, "turns": used,
            "avg_latency_ms": round(sum(latencies) / len(latencies)) if latencies else None,
            "transcript": session.transcript}


def _preflight() -> str | None:
    """None if a model provider is configured, otherwise a one-line reason."""
    try:
        default_llm()
    except Exception as exc:
        return (f"No model to run the scenarios with ({exc}). Set GEMINI_API_KEY (free) or another provider's key: "
                "see README, then retry.")
    return None


def write_report(results: list[dict], model: str, path: Path) -> None:
    """A Markdown report: the results table, then each scenario's transcript (failures first)."""
    passed = sum(r["passed"] for r in results)
    lines = ["# Scenario report", "", f"{datetime.now():%Y-%m-%d %H:%M} · agent model: {model} · "
             f"**{passed}/{len(results)} passed**", "",
             "| ID | Result | Turns | Avg reply (ms) | Scenario | What went wrong |", "|---|---|---|---|---|---|"]
    for r in results:
        lines.append(f"| {r['id']} | {'PASS' if r['passed'] else '**FAIL**'} | {r['turns']} | {r['avg_latency_ms'] or '-'} "
                     f"| {r['name']} | {'; '.join(r['failures']) or ''} |")
    for r in sorted(results, key=lambda r: r["passed"]):
        lines += ["", f"<details><summary>{r['id']} {r['name']}: {'PASS' if r['passed'] else 'FAIL'}</summary>", ""]
        lines += [f"- **{t['speaker']}**: {t['text'] or '(nothing)'}" for t in r["transcript"]]
        lines += ["", "</details>"]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("ids", nargs="*", help="scenario ids, default all")
    parser.add_argument("--turns", type=int, default=14, help="max retailer turns per scenario")
    parser.add_argument("--pause", type=float, default=0.0, help="seconds to wait between turns (free-tier keys)")
    args = parser.parse_args(argv)

    chosen = [s for s in SCENARIOS if not args.ids or s.id in args.ids]
    unknown = set(args.ids) - {s.id for s in SCENARIOS}
    if unknown:
        print(f"Unknown scenario id(s): {', '.join(sorted(unknown))}")
        return 2
    if problem := _preflight():
        print(problem)
        return 2

    results = []
    for scenario in chosen:
        result = run_scenario(scenario, default_llm, lambda sc, r: SimulatedRetailer(sc, r.name, r.city), args.turns,
                              args.pause)
        results.append(result)
        print(f"{'PASS' if result['passed'] else 'FAIL'}  {scenario.id}  {scenario.name}")
        for failure in result["failures"]:
            print(f"      - {failure}")
        if not result["passed"]:
            for turn in result["transcript"]:
                print(f"      {turn['speaker']:>8}: {turn['text']}")

    passed = sum(r["passed"] for r in results)
    print(f"\n{'ID':<6}{'Result':<8}{'Turns':>6}{'Avg ms':>9}  Scenario")
    for r in results:
        print(f"{r['id']:<6}{'PASS' if r['passed'] else 'FAIL':<8}{r['turns']:>6}{r['avg_latency_ms'] or '-':>9}  {r['name']}")
    print(f"\n{passed}/{len(results)} passed")

    config.OUT_DIR.mkdir(parents=True, exist_ok=True)
    report = [{k: r[k] for k in ("id", "passed", "failures", "turns", "avg_latency_ms")} for r in results]
    (config.OUT_DIR / "sim_report.json").write_text(json.dumps(report, indent=2))
    write_report(results, getattr(default_llm(), "model", "?"), config.OUT_DIR / "sim_report.md")
    print(f"Report: {config.OUT_DIR / 'sim_report.md'}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
