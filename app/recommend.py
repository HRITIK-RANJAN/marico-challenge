"""What to recommend, how much, and what to offer instead (SOLUTION_DESIGN.md sections 7.2 - 7.7).

Pure functions over the data store and live inventory. Every suggestion carries a
reason code and a plain-English reason so the agent can explain it and the console can show it.
"""
import math
from dataclasses import dataclass
from datetime import date

from app import config
from app.data import DataStore, Product, Retailer
from app.features import is_due, line_stats
from app.inventory import Inventory


@dataclass(frozen=True)
class Suggestion:
    sku_id: str
    qty: int
    reason_code: str
    reason: str
    value: float  # qty x distributor billing price


def replenishment(store: DataStore, inv: Inventory, retailer: Retailer) -> list[Suggestion]:
    """Products the retailer is about to run out of, with a sensible quantity, best first."""
    freq = retailer.frequency_days
    found = []
    for h in store.history(retailer.id):
        stats = line_stats(h)
        product = store.products[h.sku_id]
        dist = retailer.distributor_id
        if not is_due(stats, freq) or inv.available(dist, h.sku_id) <= 0:
            continue
        # Cover the next order cycle + lead time + safety margin, minus what is still on the shelf.
        wanted = math.ceil(stats.daily_rate * (freq + config.LEAD_TIME_DAYS) * (1 + config.SAFETY_FACTOR)
                           - stats.est_on_hand)
        qty = min(max(wanted, product.moq), math.ceil(config.QTY_CAP_FACTOR * max(h.last_qty, h.prev_qty)))
        scarce = inv.is_scarce(dist, h.sku_id)
        qty = min(qty, inv.fair_share(dist, h.sku_id, h.avg_monthly) if scarce else inv.available(dist, h.sku_id))
        if qty < product.moq:
            continue
        code = ("REPLENISH_URGENT" if stats.urgent else "REPLENISH_DUE") + ("_SCARCE" if scarce else "")
        left = max(0, round(stats.days_left))
        reason = (f"last order {h.last_qty}, about {left} days of stock left" if left
                  else f"last order {h.last_qty}, shelf is probably empty")
        found.append((stats.urgent, Suggestion(h.sku_id, qty, code, reason, qty * product.price)))

    found.sort(key=lambda t: (not t[0], -t[1].value))  # urgent first, then biggest value
    limit = config.MAX_PROACTIVE_LINES_HIGH if retailer.segment == "High" else config.MAX_PROACTIVE_LINES
    picks = [s for _, s in found][:limit]
    while len(picks) > 1 and sum(s.value for s in picks) > config.BASKET_MAX_VS_TOV * retailer.typical_order_value:
        picks.pop()  # keep the basket close to what this retailer usually orders
    return picks


def _trial_qty(store: DataStore, retailer: Retailer, product: Product) -> int:
    """A small first order: about two weeks of a typical retailer's sales, capped by the retailer's budget."""
    budget = int(config.CROSS_SELL_BASKET_SHARE * retailer.typical_order_value / product.price)
    return max(1, min(round(store.peer_monthly(product.sku_id) / 2), budget))


def _by_popularity(store: DataStore, products: list[Product]) -> list[Product]:
    """Most-bought first, so an out-of-stock favourite falls through to the brand's next product."""
    return sorted(products, key=lambda p: (-store.buyers[p.sku_id], p.sku_id))


def cross_sell(store: DataStore, inv: Inventory, retailer: Retailer, declined: set[str] = frozenset()) -> Suggestion | None:
    """One relevant, in-stock product the retailer does not buy yet. The stored flag is only a hint:
    it is used when the purchase history agrees with it."""
    bought = {h.sku_id for h in store.history(retailer.id)}
    bought_brands = {store.products[s].brand for s in bought}
    ideas: list[tuple[Product, str, str]] = []  # (product, code, reason)

    # 1. A brand the retailer says they prefer but has never bought (they probably buy it elsewhere).
    for brand in retailer.brands:
        if brand not in bought_brands:
            ideas += [(p, "XSELL_PREFERRED_BRAND", f"lists {brand} as a preferred brand but has never ordered it")
                      for p in _by_popularity(store, store.products_of_brand(brand))]
    # 2. The stored opportunity flag, only when history confirms it still applies.
    flag = retailer.cross_sell_flag
    if "trade-up" in flag and "P002" in bought and "P001" not in bought:
        ideas.append((store.products["P001"], "XSELL_TRADE_UP", "buys 200 ml Parachute but not 500 ml, which has a better margin"))
    elif flag.startswith("Livon"):
        missing = [b for b in ("Livon", "Set Wet") if b not in bought_brands]
        if missing:
            ideas += [(p, "XSELL_PERSONAL_CARE", f"buys personal care but not {missing[0]}")
                      for p in _by_popularity(store, store.products_of_brand(missing[0]))]
    elif "Oats" in flag and "P011" not in bought:
        ideas.append((store.products["P011"], "XSELL_RANGE_EXTENSION", "buys Saffola Oats but not the Masala Oats sachet"))
    # 3. Category white space.
    if not bought & {"P006", "P007"}:
        ideas.append((store.products["P006"], "XSELL_WHITESPACE", "has never bought Saffola Gold"))
    if not bought & {"P009", "P010", "P011"}:
        ideas.append((store.products["P009"], "XSELL_WHITESPACE", "has never bought Saffola Oats"))

    dist = retailer.distributor_id
    for product, code, reason in ideas:
        if product.sku_id in declined or product.sku_id in bought:
            continue
        qty = _trial_qty(store, retailer, product)
        monthly_guess = qty * 2  # a trial pack is about half a month of sales
        if inv.fair_share(dist, product.sku_id, monthly_guess) >= qty:  # in stock, with a fair share to spare
            return Suggestion(product.sku_id, qty, code, reason, qty * product.price)
    return None


def substitutes(store: DataStore, inv: Inventory, retailer: Retailer, sku_id: str, limit: int = 2) -> list[Product]:
    """In-stock alternatives, closest first: other pack, same brand and category, sister brand."""
    wanted = store.products[sku_id]
    bought = {h.sku_id for h in store.history(retailer.id)}
    tiers = [
        [p for p in store.products.values() if p.name == wanted.name],
        [p for p in store.products.values() if p.brand == wanted.brand and p.category == wanted.category],
        [p for p in store.products.values() if p.category == wanted.category],
    ]
    found: list[Product] = []
    for tier in tiers:
        for p in sorted(tier, key=lambda p: (p.sku_id not in bought, p.sku_id)):
            if p.sku_id != sku_id and p not in found and inv.available(retailer.distributor_id, p.sku_id) > 0:
                found.append(p)
    return found[:limit]


def declined_recently(records, retailer: Retailer, today: date = config.AS_OF_DATE) -> set[str]:
    """SKUs this retailer turned down within the cooldown window."""
    declined = records.memory(retailer.id)["declined_pitches"]
    return {sku for sku, d in declined.items()
            if (today - date.fromisoformat(d)).days < config.REFUSAL_COOLDOWN_DAYS}
