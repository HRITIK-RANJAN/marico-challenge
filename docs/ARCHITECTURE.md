# Architecture

The diagrams render on GitHub (and in VS Code with a Mermaid preview extension). The full reasoning behind each choice
is in [`../../SOLUTION_DESIGN.md`](../../SOLUTION_DESIGN.md) §5; the slides are in
[`../Marico_AI_Telecaller_Solution.pptx`](../Marico_AI_Telecaller_Solution.pptx).

**Design rule: the model handles language, code handles facts.** The language model understands the retailer and
decides what to say. Prices, stock, quantities, the order, privacy and do-not-call are plain Python, reached only
through 13 strict tools. The model cannot add an out-of-stock product, exceed stock, skip the read-back, grant a
discount or place an order without a yes, because the code refuses.

## 1. The prototype

```mermaid
flowchart LR
    R(["Retailer"])
    subgraph B["Browser: simulated phone line"]
        MIC["Speech to text<br/>Web Speech API, call language<br/>+ confidence and other guesses"]
        SPK["Voice out<br/>server clip, or browser voice"]
        UI["Ops console<br/>queue · live call · order · tool log · events"]
    end
    subgraph S["FastAPI server (app/server.py)"]
        AG["agent.py<br/>turn loop · speech hints · fail-safe"]
        TL["tools.py<br/>13 tools · identity gate · error codes"]
        subgraph D["Deterministic services"]
            PL["planner.py<br/>who and when"]
            RC["recommend.py + features.py<br/>what, how much, cross-sell, substitutes"]
            BR["brief.py<br/>what the AI may know"]
            CT["catalog.py + quantity.py<br/>product and unit resolution"]
            CA["cart.py<br/>versioned order, confirm guard"]
            IN["inventory.py<br/>stock + per-call holds"]
            RE["records.py<br/>callbacks, complaints, DNC, memory"]
            OR["orders.py<br/>order record, mock OMS"]
        end
        TT["tts.py<br/>Gemini TTS or Sarvam"]
    end
    LLM{{"Any tool-calling LLM<br/>llm.py: Gemini, Groq, OpenRouter, Ollama, Claude"}}
    XL[/"Marico_Synthetic_Data.xlsx<br/>data.py validates on load"/]
    subgraph O["out/"]
        O1["orders/ORD-*.json"]
        O2["orders_oms_export.csv"]
        O3["events.jsonl"]
        O4["calls/CALL-*.json"]
    end
    R -- speech --> MIC -- "text + hints" --> AG
    AG <--> LLM
    AG --> TL --> CT & CA & RE & BR
    CA --> IN
    BR --> RC --> IN
    PL --> RC
    AG -- reply --> TT -- audio --> SPK -- voice --> R
    XL --> D
    OR --> O1 & O2
    RE --> O3
    AG --> O4
    UI <--> S
    classDef ext fill:#fff4e0,stroke:#e09f3e,color:#333
    classDef out fill:#eef4f0,stroke:#2e7d5b,color:#0f3d2e
    class R,LLM,XL ext
    class O1,O2,O3,O4 out
```

| Layer | Prototype | Production path (SOLUTION_DESIGN §5.4, §12.2) |
|---|---|---|
| Voice in | Browser speech recognition in the call's language; pauses end a turn | Streaming Indian-language STT over telephony (SIP / CPaaS) |
| Language model | One adapter, any provider; fails over on busy or slow models | Chosen per language by evaluation; hosted or self-hosted |
| Voice out | Gemini TTS or Sarvam Bulbul; browser voice as fallback | Streaming Indian-language TTS, self-hosted for the largest languages |
| Business logic | Plain Python modules with an offline test suite | Same code as stateless services |
| Data | Excel workbook, validated on load | DMS / SFA / ERP feeds, Postgres, Redis for stock holds |
| Orders | JSON per order + CSV for import | DMS / OMS API, idempotent |

## 2. One turn, end to end

```mermaid
sequenceDiagram
    autonumber
    actor R as Retailer
    participant B as Browser
    participant A as agent.py
    participant M as LLM
    participant T as tools.py + services
    participant V as tts.py
    R->>B: "पैराशूट 500 ml के 12 दे दो"
    B->>A: text, confidence, other guesses ("120 दे दो")
    Note over A: a guess with another number adds a hint: confirm it first
    Note over B: reply not back in 1.2 s: plays a short "जी, एक सेकंड।"
    A->>M: system prompt + history + 13 tool schemas
    M->>A: "Parachute 500 ml, 12 लिख लिए।" + add_or_update_item(P001, 12)
    A->>T: validate SKU, unit, MOQ, stock and unusual size, then hold stock
    T-->>A: ok, cart version 3
    Note over A: tool ok and a real reply was spoken: no second model request
    A-->>B: reply text + call state
    B->>V: reply (long replies: first sentence first)
    V-->>B: natural voice clip
    B->>R: speaks, then the mic re-opens
```

If a tool fails (for example only 13 in stock), the optimistic sentence is withdrawn and the model is asked again, so
the retailer hears one consistent reply. If the model fails three times in a row, a person takes over (section 4).

## 3. Call flow

```mermaid
flowchart TD
    A(["Call connected"]) --> G["Scripted greeting in the preferred language<br/>AI disclosure, 'am I speaking with the shop?'"]
    G --> V{"Right shop?"}
    V -- "wrong person" --> W["Apologise, reveal nothing"] --> E1(["end_call: WRONG_PERSON"])
    V -- "busy" --> CB["schedule_callback"] --> E2(["end_call: CALLBACK_SCHEDULED"])
    V -- "yes" --> VI["verify_identity: brief unlocked<br/>due products, quantities, live stock, one cross-sell"]
    VI --> O["Open with the top due lines, anchored on the last order"]
    O --> L["Retailer names product and quantity"]
    L --> P{"Product clear?"}
    P -- "several packs" --> P1["Ask which pack"] --> L
    P -- "clear" --> Q{"Quantity clear?"}
    Q -- "box / vague / misheard" --> Q1["Ask for an exact number"] --> L
    Q -- "clear" --> S{"Stock?"}
    S -- "none" --> S1["Say so once, offer an in-stock alternative"] --> L
    S -- "short" --> S2["Offer what is available"] --> L
    S -- "ok" --> ADD["add_or_update_item: latest number wins"] --> M{"More?"}
    M -- "yes" --> L
    M -- "no" --> X["One cross-sell, only after an item is in<br/>not after a complaint, callback or escalation"]
    X --> RB["get_order_summary: read back every line and the total"]
    RB --> Y{"Explicit yes?"}
    Y -- "changes" --> L
    Y -- "yes" --> CF["confirm_order: order record, stock committed"] --> E3(["end_call: ORDER_PLACED"])
    subgraph ANY["At any point"]
        direction LR
        X1["Complaint: log_complaint"]
        X2["Person or discount asked: escalate_to_human"]
        X3["Do not call: set_do_not_call"]
        X4["Market news: log_market_insight"]
        X5["Language switch: set_language"]
    end
```

## 4. The order and its guarantees

```mermaid
stateDiagram-v2
    [*] --> Building
    Building --> Building : add / change / remove a line (checked, version + 1, logged in edit_history)
    Building --> ReadBack : get_order_summary (this version is what the retailer hears)
    ReadBack --> Building : any change makes the read-back stale (CART_CHANGED)
    ReadBack --> Placed : confirm_order with the retailer's words, same version only
    Building --> Draft : call ends unconfirmed (kept for a person, never auto-placed)
    ReadBack --> Draft : call ends unconfirmed
    Placed --> [*] : JSON + CSV row per line, idempotency key = call + version
    Draft --> [*] : stock holds released
```

The order record carries retailer, distributor, every line (SKU, pack, quantity, billing price, value, source and
reason), totals, `discount_applied_inr: 0`, the confirmation (retailer's words, version read back), lost demand and the
`edit_history` ("10", then "नहीं, 15 कर दो"). The same order is appended to `out/orders_oms_export.csv`, one row per
line, in a typical DMS import layout.

**Fail-safe.** A slow or busy model is swapped for another. One failed reply: the agent apologises and asks the retailer
to repeat. Three in a row: the agent says someone from the team will call back, an urgent `technical_failure`
escalation is logged with the context, and the call ends; anything agreed so far is kept as a draft.

## 5. At 5 lakh calls a day

```mermaid
flowchart LR
    SCH["Planner + dialer<br/>window · due · DNC · callbacks"] --> TEL["Telephony<br/>several CPaaS / SIP providers"]
    TEL <--> R(["Retailer"])
    TEL <--> W["Stateless call workers<br/>autoscaled, India regions"]
    W <--> STT["Streaming STT / TTS<br/>multi-vendor, self-hosted"]
    W <--> GW["Model gateway<br/>per-language choice, failover"]
    W <--> BIZ["Business services<br/>stock holds (Redis), catalogue, recommendations"]
    W --> BUS[["Event stream"]]
    BUS --> DMS["DMS / OMS orders"] & CRM["CRM tasks, human desk"] & LAKE["Analytics, auto-QA"]
    LAKE -. outcomes .-> SCH
```

Peak is about 5,000 calls at once (evening windows). Phases, gates and costs:
[`../Marico_AI_Telecaller_Scaling.pptx`](../Marico_AI_Telecaller_Scaling.pptx) and SOLUTION_DESIGN §12.
