"""Live distributor stock: the Excel snapshot minus holds placed by calls in progress.

A line added to a cart *holds* stock for that call, so two simultaneous calls to
retailers of the same distributor can never promise the same units twice.
"""
import threading
from collections import defaultdict

from app import config
from app.data import DataStore


class Inventory:
    def __init__(self, store: DataStore):
        self._stock = dict(store.stock)
        self._holds: dict[tuple[str, str], dict[str, int]] = defaultdict(dict)  # (dist, sku) -> {call_id: qty}
        self._lock = threading.RLock()
        # Monthly demand of the retailers mapped to each distributor-SKU pair.
        self._demand: dict[tuple[str, str], int] = defaultdict(int)
        for r in store.retailers.values():
            for h in store.history(r.id):
                self._demand[(r.distributor_id, h.sku_id)] += h.avg_monthly

    def on_hand(self, dist: str, sku: str) -> int:
        return self._stock.get((dist, sku), 0)

    def available(self, dist: str, sku: str, call_id: str | None = None) -> int:
        """Units this call may still promise: stock minus holds placed by *other* calls."""
        with self._lock:
            held = sum(q for cid, q in self._holds[(dist, sku)].items() if cid != call_id)
            return max(0, self._stock.get((dist, sku), 0) - held)

    def hold(self, dist: str, sku: str, call_id: str, qty: int) -> None:
        """Set (replace) this call's hold on a SKU. Callers validate against `available` first."""
        with self._lock:
            if qty > 0:
                self._holds[(dist, sku)][call_id] = qty
            else:
                self._holds[(dist, sku)].pop(call_id, None)

    def release(self, call_id: str) -> None:
        with self._lock:
            for holds in self._holds.values():
                holds.pop(call_id, None)

    def commit(self, call_id: str) -> None:
        """The order was confirmed: turn this call's holds into real stock deductions."""
        with self._lock:
            for key, holds in self._holds.items():
                qty = holds.pop(call_id, 0)
                if qty:
                    self._stock[key] = max(0, self._stock[key] - qty)

    def status(self, dist: str, sku: str, call_id: str | None = None) -> str:
        units = self.available(dist, sku, call_id)
        if units == 0:
            return "Out of stock"
        return "Low stock" if units <= config.LOW_STOCK_UNITS else "Available"

    def is_scarce(self, dist: str, sku: str) -> bool:
        """Stock cannot cover a month of demand from the distributor's retailers."""
        return self.available(dist, sku) < self._demand[(dist, sku)]

    def fair_share(self, dist: str, sku: str, monthly_qty: int) -> int:
        """This retailer's slice of the stock, proportional to its share of monthly demand."""
        stock, demand = self.available(dist, sku), self._demand[(dist, sku)]
        if stock >= demand or demand == 0:
            return stock
        return int(stock * monthly_qty / demand)
