"""The order in progress. It lives on the server, never in the model's memory.

Every change bumps `version`. An order can only be confirmed for the version that
was last read back to the retailer, so what they agreed to is exactly what is recorded.
"""
from dataclasses import dataclass

from app.data import DataStore, Product, Retailer
from app.inventory import Inventory


@dataclass
class CartLine:
    sku_id: str
    qty: int
    source: str  # retailer_led | recommended | cross_sell
    reason_code: str
    raw_text: str = ""  # the retailer's own words, kept for audit


class Cart:
    def __init__(self, call_id: str, retailer: Retailer, store: DataStore, inventory: Inventory):
        self.call_id, self.retailer, self.store, self.inventory = call_id, retailer, store, inventory
        self.lines: dict[str, CartLine] = {}
        self.version = 0
        self.attribution: dict[str, tuple[str, str]] = {}  # sku -> (source, reason_code) from the brief
        self._read_back: int | None = None
        self._asked: dict[str, dict] = {}  # sku -> {"requested": n, "reason": ...} for lost-demand tracking
        self.edits: list[dict] = []  # every accepted change, in order: the order record's audit trail

    # --- changes ---------------------------------------------------------
    def set_item(self, product: Product, qty: int, raw_text: str = "") -> dict:
        """Add a line or replace its quantity (15 overrides 10). Checks live stock first."""
        dist = self.retailer.distributor_id
        available = self.inventory.available(dist, product.sku_id, self.call_id)
        if qty < product.moq:
            return {"ok": False, "error": "BELOW_MOQ", "message": f"Minimum order is {product.moq} unit(s)."}
        if qty > available:
            self._asked[product.sku_id] = {"requested": max(qty, self._asked.get(product.sku_id, {}).get("requested", 0)),
                                           "reason": "OUT_OF_STOCK" if available == 0 else "STOCK_CAP"}
            if available == 0:
                return {"ok": False, "error": "OUT_OF_STOCK", "sku_id": product.sku_id,
                        "message": "This product has no stock at the distributor. Say so and offer an alternative."}
            return {"ok": False, "error": "STOCK_EXCEEDED", "sku_id": product.sku_id, "available": available,
                    "message": f"Only {available} available. Tell the retailer and ask whether to take {available}."}
        self.inventory.hold(dist, product.sku_id, self.call_id, qty)
        source, code = self.attribution.get(product.sku_id, ("retailer_led", "RETAILER_REQUEST"))
        old = self.lines.get(product.sku_id)
        self.lines[product.sku_id] = CartLine(product.sku_id, qty, source, code, raw_text)
        self.version += 1
        self.edits.append({"v": self.version, "action": "update" if old else "add", "sku_id": product.sku_id,
                           "old_qty": old.qty if old else None, "new_qty": qty, "retailer_said": raw_text})
        return {"ok": True, "sku_id": product.sku_id, "qty": qty, "line_value": qty * product.price,
                "cart_version": self.version, "cart_total": self.total()}

    def remove_item(self, sku_id: str) -> dict:
        if sku_id not in self.lines:
            return {"ok": False, "error": "NOT_IN_CART", "message": f"{sku_id} is not in the order."}
        old = self.lines.pop(sku_id)
        self.inventory.hold(self.retailer.distributor_id, sku_id, self.call_id, 0)
        self.version += 1
        self.edits.append({"v": self.version, "action": "remove", "sku_id": sku_id, "old_qty": old.qty, "new_qty": 0,
                           "retailer_said": ""})
        return {"ok": True, "cart_version": self.version, "cart_total": self.total()}

    # --- views -----------------------------------------------------------
    def total(self) -> float:
        return sum(line.qty * self.store.products[line.sku_id].price for line in self.lines.values())

    def snapshot(self) -> dict:
        """Current order, without marking it as read back."""
        lines = []
        for line in self.lines.values():
            p = self.store.products[line.sku_id]
            lines.append({"sku_id": p.sku_id, "product": p.name, "pack": p.pack, "unit": p.unit, "qty": line.qty,
                          "unit_price": p.price, "line_value": line.qty * p.price})
        return {"cart_version": self.version, "lines": lines, "total": self.total()}

    def summary(self) -> dict:
        """Snapshot for reading back to the retailer. Records which version was read."""
        self._read_back = self.version
        return self.snapshot()

    def lost_demand(self) -> list[dict]:
        """Requests we could not fully serve because of stock."""
        out = []
        for sku, ask in self._asked.items():
            final = self.lines[sku].qty if sku in self.lines else 0
            if ask["requested"] > final:
                out.append({"sku_id": sku, "requested": ask["requested"], "fulfilled": final, "reason": ask["reason"]})
        return out

    # --- confirmation guard ------------------------------------------------
    def confirm_error(self, version: int) -> dict | None:
        """None if this version may be confirmed, otherwise the reason it may not."""
        if not self.lines:
            return {"ok": False, "error": "EMPTY_CART", "message": "There is nothing in the order."}
        if self._read_back is None:
            return {"ok": False, "error": "NOT_READ_BACK",
                    "message": "Call get_order_summary, read the full order back and get a clear yes first."}
        if version != self.version or self._read_back != self.version:
            return {"ok": False, "error": "CART_CHANGED",
                    "message": "The order changed after the last read-back. Read the full updated order again and get a new yes."}
        return None
