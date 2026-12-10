"""Who to call and when (SOLUTION_DESIGN.md section 7.1): hard eligibility gates, then an explainable priority score."""
from dataclasses import dataclass, field
from datetime import datetime, time

from app import config
from app.data import Retailer
from app.features import line_stats
from app.recommend import cross_sell, declined_recently, replenishment
from app.world import World

WEIGHTS = {"urgency": 30, "value": 25, "cadence": 15, "fulfilable": 10, "opportunity": 10, "relationship": 10}


@dataclass
class PlanRow:
    retailer_id: str
    name: str
    city: str
    language: str
    window: str
    score: float
    eligible: bool
    blocked_reason: str | None
    reasons: list[str] = field(default_factory=list)
    lines: int = 0
    value: float = 0.0


def demo_now() -> datetime:
    """The simulated 'now': the data snapshot day at the configured demo time."""
    return datetime.combine(config.AS_OF_DATE, time.fromisoformat(config.DEMO_TIME))


def in_window(window: str, now: datetime) -> bool:
    start, end = (time.fromisoformat(t) for t in window.split("-"))
    return start <= now.time() < end


def _score(world: World, r: Retailer, suggestions, pitch, callback_due: bool) -> tuple[float, list[str]]:
    store, inv = world.store, world.inventory
    history = store.history(r.id)
    monthly_value = {h.sku_id: h.avg_monthly * store.products[h.sku_id].price for h in history}
    urgent = [h for h in history if line_stats(h).urgent]
    urgent_available = [h for h in urgent if inv.available(r.distributor_id, h.sku_id) > 0]

    parts = {
        "urgency": sum(monthly_value[h.sku_id] for h in urgent) / sum(monthly_value.values()),
        "value": min(1.5, sum(s.value for s in suggestions) / r.typical_order_value) / 1.5,
        "cadence": min(2.0, min(h.days_since for h in history) / r.frequency_days) / 2,
        "fulfilable": len(urgent_available) / len(urgent) if urgent else 0.0,
        "opportunity": 1.0 if pitch else 0.0,
        "relationship": 1.0 if callback_due else 0.0,
    }
    reasons = [f"{len(urgent)} products likely out or nearly out",
               f"order worth about Rs {sum(s.value for s in suggestions):,.0f}"]
    if pitch:
        reasons.append(f"cross-sell: {store.products[pitch.sku_id].label}")
    if callback_due:
        reasons.append("callback promised")
    return round(sum(WEIGHTS[k] * v for k, v in parts.items()), 1), reasons


def plan(world: World, now: datetime | None = None) -> list[PlanRow]:
    """Call queue for `now`: eligible retailers first, highest priority first; blocked ones follow with the reason."""
    now = now or demo_now()
    rows = []
    for r in world.store.retailers.values():
        suggestions = replenishment(world.store, world.inventory, r)
        pitch = cross_sell(world.store, world.inventory, r, declined_recently(world.records, r))
        callback_due = any(datetime.fromisoformat(c["due_at"]).date() <= now.date()
                           for c in world.records.pending_callbacks(r.id))
        score, reasons = _score(world, r, suggestions, pitch, callback_due)

        blocked = None
        if r.do_not_call or world.records.is_dnc(r.id):
            blocked = "Do-not-call"
        elif world.records.open_complaints(r.id):  # a person resolves it first; a sales call now would grate
            blocked = "Open complaint: the sales team follows up first"
        elif not callback_due and not in_window(r.window, now):
            blocked = f"Outside calling window ({r.window})"
        elif not callback_due and min(h.days_since for h in world.store.history(r.id)) < config.MIN_GAP_AFTER_ORDER * r.frequency_days:
            blocked = "Ordered recently"
        elif not suggestions:
            blocked = "Nothing to offer (not due, or out of stock)"
        rows.append(PlanRow(r.id, r.name, r.city, r.language, r.window, score, blocked is None, blocked, reasons,
                            len(suggestions), sum(s.value for s in suggestions)))
    rows.sort(key=lambda row: (not row.eligible, -row.score))
    return rows
