"""The per-call retailer brief: everything the agent may know, handed over only after identity is verified."""
from app.data import Retailer
from app.features import line_stats
from app.recommend import cross_sell, declined_recently, replenishment
from app.world import World


def _product_view(world: World, sku_id: str, retailer: Retailer) -> dict:
    p = world.store.products[sku_id]
    avail = world.inventory.available(retailer.distributor_id, sku_id)
    return {"sku_id": sku_id, "product": p.name, "pack": p.pack, "unit": p.unit, "price": p.price, "mrp": p.mrp,
            "available_units": avail, "stock": world.inventory.status(retailer.distributor_id, sku_id)}


def build_brief(world: World, retailer: Retailer) -> tuple[dict, dict]:
    """Return (brief for the model, attribution map for the cart)."""
    store = world.store
    proactive = replenishment(store, world.inventory, retailer)
    pitch = cross_sell(store, world.inventory, retailer, declined_recently(world.records, retailer))

    attribution = {s.sku_id: ("recommended", s.reason_code) for s in proactive}
    brief = {
        "retailer": {"name": retailer.name, "city": retailer.city, "segment": retailer.segment,
                     "outlet_type": retailer.outlet_type, "language": retailer.language,
                     "owner_name": world.records.memory(retailer.id)["owner_name"],
                     "typical_order_value": retailer.typical_order_value,
                     "orders_every_days": retailer.frequency_days},
        "suggested_lines": [],
        "other_purchase_history": [],
        "cross_sell": None,
    }
    for s in proactive:
        h = store.history_line(retailer.id, s.sku_id)
        brief["suggested_lines"].append({
            **_product_view(world, s.sku_id, retailer), "suggested_qty": s.qty, "why": s.reason,
            "last_order_qty": h.last_qty, "previous_order_qty": h.prev_qty, "avg_monthly_qty": h.avg_monthly})
    suggested = {s.sku_id for s in proactive}
    for h in store.history(retailer.id):
        if h.sku_id not in suggested:
            brief["other_purchase_history"].append({
                **_product_view(world, h.sku_id, retailer), "last_order_qty": h.last_qty,
                "est_days_of_stock_left": max(0, round(line_stats(h).days_left))})
    if pitch:
        attribution[pitch.sku_id] = ("cross_sell", pitch.reason_code)
        brief["cross_sell"] = {**_product_view(world, pitch.sku_id, retailer), "trial_qty": pitch.qty,
                               "why": pitch.reason, "margin_per_unit": store.products[pitch.sku_id].mrp
                               - store.products[pitch.sku_id].price}
    return brief, attribution
