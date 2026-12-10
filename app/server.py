"""Web server for the ops console: queue, live call, order and event panels.

Run:  python -m app.server   (http://127.0.0.1:8000)
The Claude client is created on the first call, so the server boots without credentials.
"""
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app import config
from app.agent import Agent, CallBlocked
from app.llm import default_llm
from app.planner import demo_now, plan
from app.session import CallSession
from app.tts import Speech
from app.world import World

STATIC_DIR = Path(__file__).parent / "static"


class StartCall(BaseModel):
    retailer_id: str


class SpeakText(BaseModel):
    text: str
    lang: str = "hi-IN"


class Say(BaseModel):
    text: str
    confidence: float | None = None  # from browser speech recognition, if the retailer spoke
    alternatives: list[str] = []


def create_app(world: World | None = None, llm=None, speech: Speech | None = None) -> FastAPI:
    world = world or World()
    speech = speech or Speech()
    calls: dict[str, CallSession] = {}
    agent: list[Agent] = []  # filled on first use so a missing API key doesn't stop the server booting

    def get_agent() -> Agent:
        if not agent:
            try:
                agent.append(Agent(world, llm or default_llm()))
            except Exception as exc:
                raise HTTPException(503, f"The AI model is unavailable: {exc}")
        return agent[0]

    def get_call(call_id: str) -> CallSession:
        if call_id not in calls:
            raise HTTPException(404, f"Unknown call {call_id}")
        return calls[call_id]

    app = FastAPI(title="Marico AI Telecaller")
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/")
    def index():
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/health")
    def health():
        """Is the service ready, with what setup, and what is wrong with the data (for ops and evaluators)."""
        model = getattr(agent[0].llm, "model", None) if agent else None
        return {"status": "ok", "data_as_of": config.AS_OF_DATE.isoformat(),
                "demo_time": demo_now().isoformat(timespec="minutes"), "model": model or "chosen on the first call",
                "voice": speech.label, "live_calls": sum(not c.ended for c in calls.values()),
                "orders_placed": len(world.orders.all()), "data_quality_notes": world.store.validate()}

    @app.get("/api/plan")
    def get_plan():
        return {"now": demo_now().isoformat(timespec="minutes"), "rows": [asdict(r) for r in plan(world)]}

    @app.post("/api/calls")
    def start_call(body: StartCall):
        try:
            session, text = get_agent().start_call(body.retailer_id)
        except CallBlocked as exc:
            raise HTTPException(409, str(exc))
        calls[session.call_id] = session
        return {"call_id": session.call_id, "agent_text": text, "state": session.state()}

    @app.post("/api/calls/{call_id}/say")
    def say(call_id: str, body: Say):
        session = get_call(call_id)
        text = get_agent().say(session, body.text, body.confidence, body.alternatives)
        return {"agent_text": text, "state": session.state()}

    @app.post("/api/calls/{call_id}/end")
    def end_call(call_id: str):
        session = get_call(call_id)
        if not session.ended:
            session.finish("DROPPED")  # releases any stock still held
        return {"state": session.state()}

    @app.get("/api/calls/{call_id}")
    def call_state(call_id: str):
        return get_call(call_id).state()

    @app.post("/api/tts")
    def tts(body: SpeakText):
        """Natural voice for one agent reply; 204 means: use the browser's own voice."""
        audio = speech.speak(body.text, body.lang)
        if audio is None:
            return Response(status_code=204, headers={"X-Voice-Note": speech.last_error})
        return Response(content=audio, media_type="audio/wav", headers={"X-Voice": speech.label})

    @app.get("/api/orders")
    def orders():
        return world.orders.all()

    @app.get("/api/events")
    def events():
        return list(reversed(world.records.events))

    @app.post("/api/reset")
    def reset():
        world.reset()
        calls.clear()
        return {"ok": True}

    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
