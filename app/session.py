"""State of one phone call: transcript, order in progress, conversation history for the model."""
import json
import time
import uuid
from datetime import datetime

from app import config, prompts
from app.cart import Cart
from app.data import Retailer
from app.languages import FILLERS, get_language
from app.world import World


class CallSession:
    def __init__(self, world: World, retailer: Retailer):
        self.world, self.retailer = world, retailer
        self.call_id = f"CALL-{uuid.uuid4().hex[:8]}"
        self.language = get_language(retailer.language)
        self.cart = Cart(self.call_id, retailer, world.store, world.inventory)
        self.messages: list[dict] = []  # conversation history sent to the model (append-only)
        self.transcript: list[dict] = []  # what a human reads: {"speaker", "text", "latency_ms"}
        self.tool_log: list[dict] = []
        self.flags: list[str] = []  # guardrail warnings, e.g. the agent mentioned a discount
        self.retailer_turns = 0  # how many times the retailer has spoken
        self.failed_turns = 0  # replies in a row the model could not produce
        self.open_questions: dict[str, int] = {}  # sku -> retailer turn in which the agent questioned its quantity
        self.verified = False
        self.brief: dict | None = None
        self.order: dict | None = None
        self.ended = False
        self.disposition: str | None = None
        self.started_at = datetime.now().isoformat(timespec="seconds")
        self.system = prompts.system_blocks(world.store, retailer, self.language, config.DEMO_TIME)

    # --- transcript ------------------------------------------------------
    def log_turn(self, speaker: str, text: str, latency_ms: int | None = None, timing: str = "") -> None:
        if speaker == "retailer":
            self.retailer_turns += 1
        self.transcript.append({"speaker": speaker, "text": text, "latency_ms": latency_ms,
                                "ts": time.strftime("%H:%M:%S"), "timing": timing})

    # --- views -----------------------------------------------------------
    @property
    def stage(self) -> str:
        if self.ended:
            return "ended"
        if self.order:
            return "ordered"
        if self.cart.lines:
            return "building_order"
        return "talking" if self.verified else "identifying"

    def state(self) -> dict:
        """Everything the console needs to render this call."""
        return {"call_id": self.call_id, "stage": self.stage, "ended": self.ended, "disposition": self.disposition,
                "verified": self.verified, "language": {"name": self.language.name, "code": self.language.code,
                             "fillers": FILLERS.get(self.language.name, [])},
                "retailer": {"id": self.retailer.id, "name": self.retailer.name, "city": self.retailer.city,
                             "distributor_id": self.retailer.distributor_id},
                "cart": self.cart.snapshot(), "order": self.order, "transcript": self.transcript,
                "tool_log": self.tool_log, "flags": self.flags, "previous_orders": self.previous_orders()}

    def previous_orders(self) -> list[dict]:
        """For the console: this retailer's earlier orders, newest first. Orders placed earlier in this demo, then the
        purchase history from the data (the last purchase of each product)."""
        store, rid = self.world.store, self.retailer.id
        lines = [{"date": o["confirmation"]["confirmed_at"][:10], "product": line["product"], "pack": line["pack_size"],
                  "qty": line["qty_units"], "value": line["line_value"], "source": "this demo"}
                 for o in self.world.orders.all() if o["retailer_id"] == rid and o["call_id"] != self.call_id
                 for line in o["lines"]]
        for h in store.history(rid):
            p = store.products.get(h.sku_id)
            if p:
                lines.append({"date": h.order_date.isoformat(), "product": p.name, "pack": p.pack, "qty": h.last_qty,
                              "value": h.last_qty * p.price, "source": "history"})
        return sorted(lines, key=lambda line: line["date"], reverse=True)

    def save(self) -> None:
        """Write the call log to out/calls/ (after every turn, so nothing is lost if the server stops)."""
        calls_dir = self.world.out_dir / "calls"
        calls_dir.mkdir(parents=True, exist_ok=True)
        (calls_dir / f"{self.call_id}.json").write_text(json.dumps(self.state(), indent=2, ensure_ascii=False))

    def finish(self, disposition: str) -> None:
        """Close the call, release any stock still held and save the call log."""
        self.ended, self.disposition = True, disposition
        self.world.inventory.release(self.call_id)
        self.save()
