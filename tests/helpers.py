"""Small helpers that drive the toolbox the way the model would."""
from app.session import CallSession
from app.tools import Toolbox
from app.world import World


def open_call(world: World, retailer_id: str, owner_name: str = "", verify: bool = True):
    """Start a call session; by default the retailer's identity is already verified."""
    session = CallSession(world, world.store.retailers[retailer_id])
    tools = Toolbox(session)
    if verify:
        result = tools.dispatch("verify_identity", {"is_correct_party": True, "owner_name": owner_name})
        assert result["ok"] and result["verified"]
    return session, tools


def retailer_says(session: CallSession, text: str = "haan") -> None:
    """The retailer answers: needed before a product the agent questioned can be changed."""
    session.log_turn("retailer", text)


def add(tools: Toolbox, sku_id: str, qty: float, unit: str = "selling_unit", raw: str = "", large: bool = False) -> dict:
    return tools.dispatch("add_or_update_item", dict(sku_id=sku_id, quantity_value=qty, quantity_unit=unit,
                                                     raw_text=raw, retailer_confirmed_large_qty=large))


def read_back(tools: Toolbox) -> dict:
    return tools.dispatch("get_order_summary", {})


def confirm(tools: Toolbox, version: int, text: str = "Haan, confirm kar do") -> dict:
    return tools.dispatch("confirm_order", {"cart_version": version, "confirmation_text": text})


def place_order(tools: Toolbox) -> dict:
    """Read back the cart and confirm that exact version."""
    summary = read_back(tools)
    assert summary["ok"], summary
    result = confirm(tools, summary["cart_version"])
    assert result["ok"], result
    return result


def end(tools: Toolbox, disposition: str = "NO_ORDER_OTHER", summary: str = "test", cross: str = "not_pitched") -> dict:
    return tools.dispatch("end_call", {"disposition": disposition, "summary": summary, "cross_sell_response": cross})


def find_line(world: World, predicate):
    """First callable retailer history line for which predicate(retailer, line, available_units) is true."""
    for r in world.store.retailers.values():
        if r.do_not_call:
            continue
        for h in world.store.history(r.id):
            avail = world.inventory.available(r.distributor_id, h.sku_id)
            if predicate(r, h, avail):
                return r, h, avail
    raise LookupError("no retailer in the data matches this scenario")
