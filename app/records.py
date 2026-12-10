"""Append-only event log: callbacks, complaints, escalations, do-not-call, insights, lost demand.

One JSONL file is the single store. Do-not-call flags and retailer memory are
derived by replaying it, so nothing can get out of step.
"""
import json
import threading
from datetime import datetime
from pathlib import Path


class Records:
    def __init__(self, out_dir: Path):
        self.path = out_dir / "events.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.events: list[dict] = []
        if self.path.exists():
            self.events = [json.loads(line) for line in self.path.read_text().splitlines() if line.strip()]

    def add(self, type: str, retailer_id: str | None = None, call_id: str | None = None, **payload) -> dict:
        event = {"id": f"EV{len(self.events) + 1:05d}", "type": type, "retailer_id": retailer_id,
                 "call_id": call_id, "ts": datetime.now().isoformat(timespec="seconds"), **payload}
        with self._lock:
            self.events.append(event)
            with self.path.open("a") as f:
                f.write(json.dumps(event, ensure_ascii=False) + "\n")
        return event

    def of_type(self, type: str, retailer_id: str | None = None) -> list[dict]:
        return [e for e in self.events if e["type"] == type and (retailer_id is None or e["retailer_id"] == retailer_id)]

    def clear(self) -> None:
        with self._lock:
            self.events = []
            self.path.unlink(missing_ok=True)

    # --- derived state ---------------------------------------------------
    def is_dnc(self, retailer_id: str) -> bool:
        return bool(self.of_type("dnc", retailer_id))

    def open_complaints(self, retailer_id: str) -> list[dict]:
        """Complaints the sales team has not closed yet (a later `complaint_resolved` event closes all earlier ones)."""
        open_ = []
        for e in self.events:
            if e["retailer_id"] != retailer_id:
                continue
            if e["type"] == "complaint":
                open_.append(e)
            elif e["type"] == "complaint_resolved":
                open_ = []
        return open_

    def pending_callbacks(self, retailer_id: str) -> list[dict]:
        """Callbacks promised to this retailer that no later call has followed up on."""
        pending = []
        for i, e in enumerate(self.events):
            if e["type"] == "callback" and e["retailer_id"] == retailer_id:
                followed_up = any(x["type"] == "call_summary" and x["retailer_id"] == retailer_id
                                  and x["call_id"] != e["call_id"] for x in self.events[i + 1:])
                if not followed_up:
                    pending.append(e)
        return pending

    def memory(self, retailer_id: str) -> dict:
        """What we remember about a retailer: owner's name and pitches they declined."""
        mem: dict = {"owner_name": None, "declined_pitches": {}}
        for e in self.events:
            if e["retailer_id"] != retailer_id:
                continue
            if e["type"] == "owner_name":
                mem["owner_name"] = e["name"]
            elif e["type"] == "pitch_declined":
                mem["declined_pitches"][e["sku_id"]] = e["date"]
        return mem
