# Marico AI Telecalling Agent

A voice agent that phones a General Trade retailer, verifies the shop, recommends what they are about to run out of,
checks distributor stock, captures the order, reads it back, and places it only after an explicit "yes".

**One rule shapes the code: the model handles language, code handles facts.** The language model understands
colloquial, multilingual speech. Prices, stock, quantities, the order and every validation live in plain Python,
which the model can reach only through 13 checked tools.

| Deliverable (from the brief) | Where |
|---|---|
| A. Working prototype | This folder; run it below; live demo script: [`docs/DEMO_GUIDE.md`](docs/DEMO_GUIDE.md) |
| B. Architecture and scaling to 5 lakh a day | [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) (diagrams), [`Marico_AI_Telecaller_Solution.pptx`](Marico_AI_Telecaller_Solution.pptx), [`Marico_AI_Telecaller_Scaling.pptx`](Marico_AI_Telecaller_Scaling.pptx), [`SOLUTION_DESIGN.md`](../SOLUTION_DESIGN.md) §5, §12 |
| C. Business logic: when to call, what and how much, cross-sell, escalation | [`SOLUTION_DESIGN.md`](../SOLUTION_DESIGN.md) §7; `python -m app.cli insights R003` shows it for one retailer |
| D. Business impact | [`SOLUTION_DESIGN.md`](../SOLUTION_DESIGN.md) §13 |
| E. Roadmap to production | [`SOLUTION_DESIGN.md`](../SOLUTION_DESIGN.md) §14 |

## Run it

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env                   # put GEMINI_API_KEY in it (free: https://aistudio.google.com/apikey)
.venv/bin/python -m app.cli speed      # pick the fastest model that answers correctly, in good Hindi
                                       # and put the MODEL=... line it prints into .env
.venv/bin/python -m app.server         # open http://127.0.0.1:8000 in Chrome or Edge

.venv/bin/python -m app.cli check      # which models and voice your key can use right now
.venv/bin/python -m app.cli plan       # today's call queue, and why each retailer is (not) callable
.venv/bin/python -m app.cli insights R003  # what the agent will suggest to a retailer, and why
.venv/bin/python -m app.cli chat R003 --trace  # text chat, no browser; --trace shows every tool call
.venv/bin/python -m pytest -q          # offline tests: every workbook and surprise scenario, no key, no cost
.venv/bin/python -m sim.live CS04 CS07 # the real agent against a model-played retailer (uses your key)
```

Calls are simulated in the browser, to synthetic retailers only. The data snapshot is dated 2026-11-20, demo time
15:30 IST. Outputs, all in `out/`:

| File | Contents |
|---|---|
| `orders/ORD-*.json` | The order record: retailer, distributor, lines, value, confirmation, `edit_history`, lost demand |
| `orders_oms_export.csv` | The same orders, one row per line, ready for a DMS/OMS import |
| `events.jsonl` | Callbacks, complaints, escalations, do-not-call, market insights, declined pitches |
| `calls/CALL-*.json` | Every call: transcript, model timings, tool log, flags |
| `sim_report.md` | Result and transcript of each `sim.live` scenario |
| `GET /api/health` | Setup, live calls, orders, and the workbook's data-quality notes |

**Models.** One adapter (`app/llm.py`) works with Gemini (default `gemini-3-flash-preview`), Groq, OpenRouter, Ollama
or Claude: set that provider's key, or `LLM_PROVIDER` and `MODEL`. Free keys are rate-limited, so the agent saves
requests (scripted greeting; speak and act in one request), gives up on a request after 12 s and tries another model,
and then leads with the faster one for 10 minutes. Each agent message in the console shows its model timings.

## Voice

- **Speaking to it:** press *Start voice chat* once, then talk. It sends when you pause (1.4 s, longer if the sentence
  sounds unfinished), and the mic re-opens after each reply. Tap to interrupt. *Check before sending* lets you fix
  misheard words; the recogniser's other guesses go to the agent, which re-confirms numbers it may have misheard.
- **How it sounds:** a neural voice made on the server (`app/tts.py`): Gemini TTS (`gemini-3.8-flash-tts`, voice
  Kore) with the Gemini key, or Sarvam Bulbul with `SARVAM_API_KEY`. The browser's voice is the fallback, so speech
  never stops.
- **Less waiting:** if the reply takes over 1.2 s, the agent says a short acknowledgement ("जी, एक सेकंड।", varied,
  never two turns in a row). Long replies are voiced first sentence first.
- **One consistent voice:** each clip is voiced in the language it is written in (brand names inside Hindi keep
  a Hindi accent), with one style and seed. Clips are evened out to the same loudness and edge silence, and the
  next clip loads while the previous one plays.

## How it works

```
 browser mic/speaker ─► server.py ─► agent.py (one turn: model ⇄ tools) ─► tts.py (voice)
                                       │ llm.py (any provider)
                                    tools.py ── identity gate, validation, error codes the model can act on
        ┌────────────┬───────────────┬─────┴───────┬─────────────┬─────────────┐
     brief.py     cart.py        inventory.py   records.py    orders.py     planner.py
  what the AI   versioned order  stock + holds  callbacks,    order JSON,   who to call,
  may know      + confirm guard  per call       complaints,   mock OMS      and when
        │                                       DNC, memory
   recommend.py (what, how much, cross-sell, substitutes) ◄─ features.py ◄─ data.py (Excel → typed records)
```

## Guardrails

- **Privacy:** nothing about the retailer reaches the model until the shop is verified.
- **No guessing:** boxes and cases, "a few more" and unclear numbers get a question; the model cannot answer its own
  quantity questions for the retailer.
- **Stock is a hard limit:** each call holds what it promises, so concurrent calls can't oversell; out-of-stock items
  get in-stock alternatives.
- **Confirmation:** the order is read back in full and placed only after a yes; any change needs a fresh read-back.
- **No invented offers:** discount requests go to the sales team. A claim whose action failed is withdrawn, so the
  retailer hears one consistent reply.
- **Exceptions are recorded:** callbacks, complaints, escalations, do-not-call and market insights. After a
  complaint, callback or escalation there is no cross-sell for the rest of the call, and a retailer with an open
  complaint is kept out of the call queue until the sales team has dealt with it.
- **Fails safe:** a slow model is swapped for another; after three failed replies in a row a person takes over (an
  urgent escalation is logged and the call ends politely), and anything agreed so far is kept as a draft.
- **Understands how retailers speak:** product search reads Hindi script, common misspellings and brand names the
  speech recogniser mishears ("बिहार" for Nihar).

All 19 workbook scenarios and the 6 live-test surprise scenarios have tests (`tests/test_scenarios.py`).
`python -m sim.live` replays them end to end with a model playing the retailer; a free Gemini key works (use
`--pause 5` and a few scenarios at a time on a free key).

## Differences from the design

Kept simple for the prototype: the browser does speech-to-text (the design's Pipecat and streaming Indic STT are the
production path), no database (JSON event log and order files), no learned models. The tool surface, confirmation
guard, privacy gate, stock holds, planner and recommendation logic follow the design.
