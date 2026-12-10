"""Load the Excel workbook into typed records and check it for known problems.

Run `python -m app.data` to print the data-quality report (SOLUTION_DESIGN.md D1-D16).
"""
from __future__ import annotations

import re
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import openpyxl

from app import config


@dataclass(frozen=True)
class Product:
    sku_id: str
    brand: str
    name: str
    pack: str  # e.g. "500 ml"
    category: str
    mrp: float
    price: float  # distributor billing price: used for every order value
    unit: str  # selling unit: piece, sachet, "1-litre pack", ...
    moq: int

    @property
    def label(self) -> str:
        return f"{self.name} {self.pack}"


@dataclass(frozen=True)
class Retailer:
    id: str
    name: str
    city: str
    state: str
    language: str
    outlet_type: str
    segment: str
    distributor_id: str
    contact_id: str
    monthly_sales: int
    window: str  # preferred calling window, "15:00-17:00"
    brands: tuple[str, ...]  # stated preferred brands
    frequency_days: int  # how often they normally order
    typical_order_value: int
    cross_sell_flag: str
    do_not_call: bool


@dataclass(frozen=True)
class HistoryLine:
    """One retailer-SKU summary row from Purchase_History."""
    retailer_id: str
    sku_id: str
    order_date: date
    last_qty: int
    prev_qty: int
    avg_monthly: int
    days_since: int


def _rows(ws) -> list[dict]:
    rows = ws.iter_rows(values_only=True)
    header = [str(h) for h in next(rows)]
    return [dict(zip(header, r)) for r in rows if any(v is not None for v in r)]


def _as_date(value) -> date:
    return value.date() if isinstance(value, datetime) else date.fromisoformat(str(value)[:10])


class DataStore:
    """Read-only master data. Live stock changes are handled by `Inventory`."""

    def __init__(self, path: Path = config.DATA_FILE):
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        sheets = {ws.title: _rows(ws) for ws in wb.worksheets}
        self._readme = " ".join(str(v) for r in wb["README"].iter_rows(values_only=True) for v in r if v)

        self.products = {
            r["SKU_ID"]: Product(r["SKU_ID"], r["Brand"], r["Product_Name"], r["Pack_Size"], r["Category"],
                                 r["MRP_INR"], r["Distributor_Billing_Price_INR"], r["Selling_Unit"], r["MOQ_Units"])
            for r in sheets["Product_Master"]
        }

        prefs = {r["Retailer_ID"]: r for r in sheets["Retailer_Preferences"]}
        self._pref_language = {rid: p["Preferred_Language"] for rid, p in prefs.items()}
        self.retailers = {}
        for r in sheets["Retailer_Master"]:
            p = prefs[r["Retailer_ID"]]
            self.retailers[r["Retailer_ID"]] = Retailer(
                r["Retailer_ID"], r["Retailer_Name"], r["City"], r["State"], r["Preferred_Language"],
                r["Outlet_Type"], r["Retailer_Segment"], r["Distributor_ID"], r["Synthetic_Contact_ID"],
                r["Estimated_Monthly_Sales_INR"], p["Preferred_Calling_Window"],
                tuple(b.strip() for b in p["Preferred_Brands"].split(",")), p["Purchase_Frequency_Days"],
                p["Typical_Order_Value_INR"], p["Cross_Sell_Opportunity"], p["Do_Not_Call_Flag"] == "Yes")

        self._history: dict[str, list[HistoryLine]] = defaultdict(list)
        for r in sheets["Purchase_History"]:
            self._history[r["Retailer_ID"]].append(HistoryLine(
                r["Retailer_ID"], r["SKU_ID"], _as_date(r["Order_Date"]), r["Last_Order_Quantity_Units"],
                r["Previous_Order_Quantity_Units"], r["Average_Monthly_Quantity_Units"], r["Days_Since_Last_Order"]))

        self.stock = {(r["Distributor_ID"], r["SKU_ID"]): r["Available_Stock_Units"]
                      for r in sheets["Distributor_Inventory"]}
        self.scenarios = sheets["Call_Scenarios"]
        self._counts = {"retailers": len(self.retailers), "skus": len(self.products),
                        "history": sum(len(v) for v in self._history.values()),
                        "inventory": len(self.stock), "scenarios": len(self.scenarios)}

        # Popularity and typical run-rate of each SKU, used by cross-sell sizing.
        self.buyers = Counter(h.sku_id for rows in self._history.values() for h in rows)
        self._monthly: dict[str, list[int]] = defaultdict(list)
        for rows in self._history.values():
            for h in rows:
                self._monthly[h.sku_id].append(h.avg_monthly)

    # --- lookups ---------------------------------------------------------
    def history(self, retailer_id: str) -> list[HistoryLine]:
        return self._history.get(retailer_id, [])

    def history_line(self, retailer_id: str, sku_id: str) -> HistoryLine | None:
        return next((h for h in self.history(retailer_id) if h.sku_id == sku_id), None)

    def peer_monthly(self, sku_id: str) -> int:
        """Median monthly quantity of this SKU across the retailers who buy it."""
        values = self._monthly.get(sku_id)
        return int(statistics.median(values)) if values else 1

    def retailer_by_contact(self, contact_id: str) -> Retailer | None:
        return next((r for r in self.retailers.values() if r.contact_id == contact_id), None)

    def products_of_brand(self, brand: str) -> list[Product]:
        return [p for p in self.products.values() if p.brand == brand]

    # --- data quality report --------------------------------------------
    def validate(self) -> list[str]:
        notes = []
        c = self._counts
        claimed = {k: int(m.group(1).replace(",", "")) for k, pat in {
            "inventory": r"([\d,]+) distributor-SKU inventory rows", "scenarios": r"([\d,]+) test scenarios"}.items()
            if (m := re.search(pat, self._readme))}
        for key, label in (("inventory", "inventory rows"), ("scenarios", "scenarios")):
            if key in claimed and claimed[key] != c[key]:
                notes.append(f"README says {claimed[key]} {label} but the data has {c[key]}; trusting the data.")

        for rid, rows in self._history.items():
            if rid not in self.retailers:
                notes.append(f"Purchase history for unknown retailer {rid}.")
            for h in rows:
                if h.sku_id not in self.products:
                    notes.append(f"Purchase history {rid}: unknown SKU {h.sku_id}.")
        for r in self.retailers.values():
            for sku in self.products:
                if (r.distributor_id, sku) not in self.stock:
                    notes.append(f"No stock row for {r.distributor_id}/{sku} (retailer {r.id}).")
                    break
            if self._pref_language[r.id] != r.language:
                notes.append(f"{r.id}: language differs between Retailer_Master and Retailer_Preferences.")

        ages = {h.order_date.toordinal() + h.days_since for rows in self._history.values() for h in rows}
        if len(ages) == 1:
            snapshot = date.fromordinal(ages.pop())
            if snapshot != config.AS_OF_DATE:
                notes.append(f"History implies a snapshot date of {snapshot}, but AS_OF_DATE is {config.AS_OF_DATE}.")

        same = Counter((r.name, r.city) for r in self.retailers.values())
        dupes = [k for k, n in same.items() if n > 1]
        if dupes:
            notes.append(f"{len(dupes)} shop names repeat within a city (e.g. {dupes[0][0]}, {dupes[0][1]}): "
                         "identify retailers by contact ID, never by name.")
        dnc = [r.id for r in self.retailers.values() if r.do_not_call]
        notes.append(f"{len(dnc)} retailers are marked do-not-call: {', '.join(dnc)}.")

        stale = sum(1 for k, units in self.stock.items() if units == 0)
        notes.append(f"{stale} of {len(self.stock)} distributor-SKU pairs are out of stock.")
        return notes


if __name__ == "__main__":
    store = DataStore()
    print(f"Loaded {store._counts}")
    print("\n".join(f"- {n}" for n in store.validate()))
