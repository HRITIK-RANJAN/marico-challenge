"""Estimate how much of a product is left on a retailer's shelf.

All inputs come from one Purchase_History row. Formulas: SOLUTION_DESIGN.md section 2.4.
"""
from dataclasses import dataclass

from app import config
from app.data import HistoryLine


@dataclass(frozen=True)
class LineStats:
    daily_rate: float  # units sold per day
    cover_days: float  # how many days the last order should have lasted
    days_left: float  # cover_days - days_since; negative means already out
    est_on_hand: float  # estimated units still on the shelf

    @property
    def urgent(self) -> bool:
        return self.days_left <= config.URGENT_DAYS


def line_stats(h: HistoryLine) -> LineStats:
    daily = h.avg_monthly / 30
    cover = h.last_qty / daily
    return LineStats(
        daily_rate=daily,
        cover_days=cover,
        days_left=cover - h.days_since,
        est_on_hand=max(0.0, h.last_qty - daily * h.days_since),
    )


def is_due(stats: LineStats, frequency_days: int) -> bool:
    """True when the shelf will run dry before the retailer's next normal order."""
    return stats.days_left <= frequency_days + config.LEAD_TIME_DAYS
