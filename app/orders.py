"""Structured order record (SOLUTION_DESIGN.md 5.8) and a mock OMS that accepts it."""
import csv
import json
import threading
from datetime import datetime
from pathlib import Path

from app import config

CSV_COLUMNS = ["order_id", "order_date", "distributor_id", "retailer_id", "retailer_name", "line_no", "sku_id", "product",
               "pack_size", "qty_units", "unit_price_inr", "line_value_inr", "order_value_inr", "status", "call_id"]


def build_order(session, confirmation_text: str) -> dict:
    """Assemble the OMS-ready order from the confirmed cart. Totals come from the cart, never from the model."""
    cart, retailer, store = session.cart, session.retailer, session.world.store
    lines = []
    for n, line in enumerate(cart.lines.values(), start=1):
        p = store.products[line.sku_id]
        entry = {"line_no": n, "sku_id": p.sku_id, "product": p.name, "pack_size": p.pack, "selling_unit": p.unit,
                 "qty_units": line.qty, "unit_price": p.price, "line_value": line.qty * p.price,
                 "source": line.source, "reason_code": line.reason_code}
        lines.append(entry)
    return {
        "idempotency_key": f"{session.call_id}:v{cart.version}",
        "source_channel": "AI_TELECALL",
        "call_id": session.call_id,
        "retailer_id": retailer.id,
        "retailer_name": retailer.name,
        "distributor_id": retailer.distributor_id,
        "language": session.language.code,
        "currency": "INR",
        "price_basis": "Distributor_Billing_Price_INR",
        "lines": lines,
        "total_units": sum(line["qty_units"] for line in lines),
        "order_value": cart.total(),
        "discount_applied_inr": 0,  # the agent can never grant one; requests go to the sales team
        "confirmation": {"status": "CONFIRMED", "confirmed_at": datetime.now().isoformat(timespec="seconds"),
                         "retailer_utterance": confirmation_text, "read_back_cart_version": cart.version},
        "inventory_snapshot_date": config.AS_OF_DATE.isoformat(),
        "lost_demand": cart.lost_demand(),
        "edit_history": list(cart.edits),  # how the order got here: "10", then "nahi, 15 kar do"
    }


class OrderBook:
    """Mock OMS: stores each order as JSON on disk and acknowledges it. Idempotent per key."""

    def __init__(self, out_dir: Path):
        self.dir = out_dir / "orders"
        self.csv_path = out_dir / "orders_oms_export.csv"  # the same orders, one row per line, for DMS/OMS import
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._orders: dict[str, dict] = {}
        for f in sorted(self.dir.glob("*.json")):
            order = json.loads(f.read_text())
            self._orders[order["idempotency_key"]] = order

    def submit(self, order: dict) -> dict:
        with self._lock:
            key = order["idempotency_key"]
            if key in self._orders:  # same call and cart version: already submitted
                return self._orders[key]
            order["order_id"] = f"ORD-{config.AS_OF_DATE:%Y%m%d}-{order['distributor_id']}-{len(self._orders) + 1:06d}"
            order["status"] = "SUBMITTED_TO_OMS"
            self._orders[key] = order
            (self.dir / f"{order['order_id']}.json").write_text(json.dumps(order, indent=2, ensure_ascii=False))
            self._append_csv(order)
            return order

    def _append_csv(self, order: dict) -> None:
        new_file = not self.csv_path.exists()
        with self.csv_path.open("a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
            if new_file:
                writer.writeheader()
            for line in order["lines"]:
                writer.writerow({"order_id": order["order_id"], "order_date": config.AS_OF_DATE.isoformat(),
                                 "distributor_id": order["distributor_id"], "retailer_id": order["retailer_id"],
                                 "retailer_name": order["retailer_name"], "line_no": line["line_no"],
                                 "sku_id": line["sku_id"], "product": line["product"], "pack_size": line["pack_size"],
                                 "qty_units": line["qty_units"], "unit_price_inr": line["unit_price"],
                                 "line_value_inr": line["line_value"], "order_value_inr": order["order_value"],
                                 "status": order["status"], "call_id": order["call_id"]})

    def all(self) -> list[dict]:
        return list(self._orders.values())

    def clear(self) -> None:
        with self._lock:
            for f in self.dir.glob("*.json"):
                f.unlink()
            self.csv_path.unlink(missing_ok=True)
            self._orders = {}
