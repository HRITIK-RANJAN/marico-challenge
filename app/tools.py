"""The actions the model can take. Each one is validated here, so the model never touches data directly.

Gates: nothing about the retailer is revealed before `verify_identity` succeeds, and an order
can only be confirmed through the cart's read-back guard.
"""
from datetime import datetime

from app import catalog, config, quantity
from app.brief import build_brief
from app.languages import LANGUAGES, get_language
from app.orders import build_order
from app.recommend import substitutes
from app.session import CallSession


# --- schemas (strict: every property is required, so "unknown" values use "" or 0) ---------------
def _str(desc: str, enum: list[str] | None = None) -> dict:
    return {"type": "string", "description": desc, **({"enum": enum} if enum else {})}


def _tool(name: str, description: str, props: dict | None = None) -> dict:
    props = props or {}
    return {"name": name, "description": description, "strict": True,
            "input_schema": {"type": "object", "properties": props, "required": list(props),
                             "additionalProperties": False}}


DISPOSITIONS = ["ORDER_PLACED", "CALLBACK_SCHEDULED", "NOT_INTERESTED", "ESCALATED", "DO_NOT_CALL",
                "WRONG_PERSON", "NO_ORDER_STOCKED_UP", "NO_ORDER_OTHER"]

TOOLS = [
    _tool("verify_identity",
          "Call once the person confirms this is the named shop. Unlocks the retailer brief. Call again with owner_name "
          "when you learn the owner's name. If it is the wrong party, pass is_correct_party=false.",
          {"is_correct_party": {"type": "boolean"}, "owner_name": _str("Owner's name, or empty string if unknown")}),
    _tool("search_products",
          "Look up products by the retailer's words (brand, product, pack size). Returns live stock for this retailer.",
          {"query": _str("e.g. 'Parachute small bottle' or 'saffola gold 5 litre'")}),
    _tool("add_or_update_item",
          "Add a product to the order or replace its quantity. Use only after the retailer clearly named the product and "
          "quantity. Pass the unit exactly as spoken (box/case/carton and vague amounts are rejected so you can ask).",
          {"sku_id": _str("Catalogue id such as P001"),
           "quantity_value": {"type": "number", "description": "Number as spoken; 0 if not stated"},
           "quantity_unit": _str("Unit the retailer used", ["selling_unit", "dozen", "litre", "ml", "kg", "gram", "box",
                                                            "case", "carton", "same_as_last", "vague"]),
           "raw_text": _str("The retailer's exact words for this item"),
           "retailer_confirmed_large_qty": {"type": "boolean", "description": "True only after the retailer, in a later "
                                                                              "reply, re-confirmed an unusually large "
                                                                              "quantity"}}),
    _tool("remove_item", "Remove a product from the order.", {"sku_id": _str("Catalogue id such as P001")}),
    _tool("get_order_summary",
          "Get the current order to read back to the retailer: every line plus the total. Call before asking for confirmation."),
    _tool("confirm_order",
          "Place the order. Call ONLY after reading back the full summary and hearing an explicit yes. Fails if the order "
          "changed after the read-back.",
          {"cart_version": {"type": "integer", "description": "cart_version from the last get_order_summary"},
           "confirmation_text": _str("The retailer's exact confirming words")}),
    _tool("schedule_callback", "Book a call-back when the retailer is busy or wants to be called later. Then close politely.",
          {"requested_time_text": _str("What the retailer said, e.g. 'after 5 PM'"),
           "resolved_iso_datetime": _str("That time as ISO 8601 in IST, e.g. 2026-11-20T17:00:00+05:30"),
           "reason": _str("Why", ["busy", "requested_later", "refused_but_open", "language_issue", "other"])}),
    _tool("log_complaint", "Record a complaint about a previous order or product.",
          {"category": _str("Type of complaint", ["wrong_quantity", "wrong_product", "damaged", "short_delivery",
                                                  "billing", "quality", "other"]),
           "description": _str("What the retailer said, in one or two sentences"),
           "related_sku_ids": {"type": "array", "items": {"type": "string"}, "description": "Products involved, if any"},
           "severity": _str("high for quality/safety problems or an angry retailer", ["low", "high"])}),
    _tool("escalate_to_human",
          "Hand over to a human sales representative: retailer asks for a person, discount or credit requests, "
          "serious complaints, or repeated misunderstanding.",
          {"reason": _str("Why", ["human_requested", "complaint", "quality_safety", "commercial_negotiation",
                                  "comprehension_failure", "other"]),
           "urgency": _str("p1 = within 4 hours, p2 = same day, p3 = within 48 hours", ["p1", "p2", "p3"]),
           "summary": _str("Two or three sentences for the human taking over")}),
    _tool("set_do_not_call", "The retailer asked not to be called again. Records it permanently.",
          {"reason": _str("What the retailer said")}),
    _tool("log_market_insight", "Record useful market information, e.g. a competitor's promotion.",
          {"insight_type": _str("Kind of insight", ["competitor_promotion", "competitor_price", "new_product",
                                                    "demand_signal", "other"]),
           "brand": _str("Brand or company concerned, or empty string"),
           "details": _str("What the retailer said")}),
    _tool("set_language", "The retailer switched language. Switches speech recognition and voice; the order stays as is.",
          {"language": _str("New language", list(LANGUAGES))}),
    _tool("end_call", "End the call after saying goodbye. Always call this last.",
          {"disposition": _str("Outcome of the call", DISPOSITIONS), "summary": _str("One-sentence summary of the call"),
           "cross_sell_response": _str("What happened with the cross-sell pitch", ["not_pitched", "accepted", "declined"])}),
]

# After a complaint, a callback request or an escalation, a sales pitch is the wrong move for the rest of the call.
_NO_PITCH = " Do not make the cross-sell suggestion in this call: it would sound tone-deaf now."

BEFORE_VERIFICATION = {"verify_identity", "set_language", "schedule_callback", "set_do_not_call",
                       "escalate_to_human", "end_call"}


def _error(code: str, message: str) -> dict:
    return {"ok": False, "error": code, "message": message}


class Toolbox:
    """Runs the model's tool calls against one call session."""

    def __init__(self, session: CallSession):
        self.s = session
        self.world = session.world
        self.handlers = {t["name"]: getattr(self, t["name"]) for t in TOOLS}

    def dispatch(self, name: str, args: dict) -> dict:
        s = self.s
        if name not in self.handlers:
            result = _error("UNKNOWN_TOOL", f"There is no tool called {name}.")
        elif s.ended:
            result = _error("CALL_ENDED", "The call has already ended.")
        elif not s.verified and name not in BEFORE_VERIFICATION:
            result = _error("IDENTITY_NOT_VERIFIED",
                            "Confirm you are speaking with the shop and call verify_identity first. "
                            "Do not mention products or orders yet.")
        else:
            try:
                result = self.handlers[name](**args)
            except TypeError as exc:  # model sent missing or unexpected arguments
                result = _error("BAD_ARGUMENTS", str(exc))
            except Exception as exc:  # a bug here must never leave a tool call unanswered in the history
                s.flags.append(f"tool error in {name}: {exc!r}")
                result = _error("INTERNAL_ERROR", "Something went wrong. Apologise and offer a callback.")
        s.tool_log.append({"tool": name, "args": args, "result": result})
        return result

    # --- identity and discovery -----------------------------------------------------------------
    def verify_identity(self, is_correct_party: bool, owner_name: str = "") -> dict:
        s, records = self.s, self.world.records
        if not is_correct_party:
            records.add("wrong_party", s.retailer.id, s.call_id)
            return {"ok": True, "verified": False,
                    "instruction": "Apologise briefly, share nothing, say goodbye and call end_call with WRONG_PERSON."}
        saved = {}
        if owner_name and owner_name != records.memory(s.retailer.id)["owner_name"]:
            records.add("owner_name", s.retailer.id, s.call_id, name=owner_name)
            saved = {"owner_name_saved": owner_name}
        if s.verified:
            if s.brief and owner_name:
                s.brief["retailer"]["owner_name"] = owner_name
            return {"ok": True, "verified": True, **saved}
        s.brief, s.cart.attribution = build_brief(self.world, s.retailer)
        s.verified = True
        return {"ok": True, "verified": True, "brief": s.brief, **saved}

    def search_products(self, query: str) -> dict:
        dist = self.s.retailer.distributor_id
        results = []
        for p in catalog.search(self.world.store, query):
            h = self.world.store.history_line(self.s.retailer.id, p.sku_id)
            results.append({"sku_id": p.sku_id, "product": p.name, "pack": p.pack, "unit": p.unit, "price": p.price,
                            "available_units": self.world.inventory.available(dist, p.sku_id, self.s.call_id),
                            "stock": self.world.inventory.status(dist, p.sku_id, self.s.call_id),
                            "in_purchase_history": h is not None, "last_order_qty": h.last_qty if h else None})
        note = ("Several products match: ask the retailer which pack size." if len(results) > 1 else
                "No match: ask the retailer to describe the product." if not results else "")
        return {"ok": True, "results": results, "note": note}

    # --- building the order ---------------------------------------------------------------------
    def add_or_update_item(self, sku_id: str, quantity_value: float, quantity_unit: str, raw_text: str = "",
                           retailer_confirmed_large_qty: bool = False) -> dict:
        s, store = self.s, self.world.store
        product = store.products.get(sku_id)
        if not product:
            return _error("UNKNOWN_SKU", f"{sku_id} is not in the catalogue. Use search_products.")
        if s.open_questions.get(sku_id) == s.retailer_turns:
            return _error("ASK_RETAILER_FIRST", "You have just raised a question about this product's quantity. Ask the "
                          "retailer and wait for their reply; do not choose a quantity for them.")
        history = store.history_line(s.retailer.id, sku_id)
        qty = quantity.normalise(product, quantity_value, quantity_unit, history.last_qty if history else None)
        if qty.error:
            return _error(qty.error, qty.message)
        typical = history.avg_monthly if history else store.peer_monthly(sku_id)
        if qty.units > max(config.UNUSUAL_QTY_FACTOR * typical, config.UNUSUAL_QTY_FLOOR) and not retailer_confirmed_large_qty:
            s.open_questions[sku_id] = s.retailer_turns
            return _error("IMPLAUSIBLE_QTY", f"{qty.units} is far above this retailer's usual {typical} a month. Ask them to "
                          "confirm the number; if they do, call again with retailer_confirmed_large_qty=true.")
        result = s.cart.set_item(product, qty.units, raw_text)
        result["product"] = product.label
        if result.get("error") in ("STOCK_EXCEEDED", "OUT_OF_STOCK"):
            s.open_questions[sku_id] = s.retailer_turns  # the retailer decides what to take instead
        if result.get("error") == "OUT_OF_STOCK":
            alternatives = substitutes(store, self.world.inventory, s.retailer, sku_id)
            result["alternatives"] = [{"sku_id": p.sku_id, "product": p.name, "pack": p.pack, "price": p.price,
                                       "available_units": self.world.inventory.available(s.retailer.distributor_id, p.sku_id)}
                                      for p in alternatives]
        return result

    def remove_item(self, sku_id: str) -> dict:
        return self.s.cart.remove_item(sku_id)

    def get_order_summary(self) -> dict:
        cart = self.s.cart
        if not cart.lines:
            return _error("EMPTY_CART", "There is nothing in the order yet.")
        summary = cart.summary()
        if summary["total"] > config.BASKET_CONFIRM_VS_TOV * self.s.retailer.typical_order_value:
            summary["warning"] = "This total is unusually large for this retailer. Double-check it when reading back."
        return {"ok": True, **summary}

    def confirm_order(self, cart_version: int, confirmation_text: str) -> dict:
        s = self.s
        if error := s.cart.confirm_error(cart_version):
            return error
        if not confirmation_text.strip():
            return _error("NO_CONFIRMATION", "Pass the retailer's exact confirming words.")
        order = self.world.orders.submit(build_order(s, confirmation_text))
        self.world.inventory.commit(s.call_id)
        s.order = order
        return {"ok": True, "order_id": order["order_id"], "order_value": order["order_value"],
                "instruction": "Order placed. Thank the retailer, then call end_call."}

    # --- exceptions: callbacks, complaints, escalation, do-not-call, insights ------------------------
    def schedule_callback(self, requested_time_text: str, resolved_iso_datetime: str, reason: str) -> dict:
        try:
            due = datetime.fromisoformat(resolved_iso_datetime)
        except ValueError:
            return _error("BAD_DATETIME", "Use ISO 8601, e.g. 2026-11-20T17:00:00+05:30.")
        self.world.records.add("callback", self.s.retailer.id, self.s.call_id, due_at=due.isoformat(),
                               requested_time_text=requested_time_text, reason=reason)
        return {"ok": True, "instruction": "Confirm the time with the retailer, thank them and call end_call "
                                           "with CALLBACK_SCHEDULED. Do not push the order." + _NO_PITCH}

    def log_complaint(self, category: str, description: str, related_sku_ids: list[str], severity: str) -> dict:
        s = self.s
        self.world.records.add("complaint", s.retailer.id, s.call_id, category=category, description=description,
                               related_sku_ids=related_sku_ids, severity=severity)
        if severity == "high":
            self.world.records.add("escalation", s.retailer.id, s.call_id, reason="complaint", urgency="p1",
                                   summary=description)
        return {"ok": True, "instruction": "Apologise sincerely and say the complaint is recorded and the sales team "
                                           "will follow up. Offer to continue with today's order only if the retailer wants." + _NO_PITCH}

    def escalate_to_human(self, reason: str, urgency: str, summary: str) -> dict:
        self.world.records.add("escalation", self.s.retailer.id, self.s.call_id, reason=reason, urgency=urgency,
                               summary=summary)
        return {"ok": True, "instruction": "Tell the retailer a sales representative will call them. "
                                           "Do not obstruct; continue only if they still want to order." + _NO_PITCH}

    def set_do_not_call(self, reason: str) -> dict:
        self.world.records.add("dnc", self.s.retailer.id, self.s.call_id, reason=reason)
        return {"ok": True, "instruction": "Apologise, say they will not be called again, then call end_call with DO_NOT_CALL."}

    def log_market_insight(self, insight_type: str, brand: str, details: str) -> dict:
        self.world.records.add("insight", self.s.retailer.id, self.s.call_id, insight_type=insight_type, brand=brand,
                               details=details)
        return {"ok": True}

    def set_language(self, language: str) -> dict:
        if language not in LANGUAGES:
            return _error("UNSUPPORTED_LANGUAGE", "Offer Hindi, English or another listed language.")
        self.s.language = get_language(language)
        return {"ok": True, "language": language, "code": self.s.language.code}

    # --- closing --------------------------------------------------------------------------------
    def end_call(self, disposition: str, summary: str, cross_sell_response: str = "not_pitched") -> dict:
        s, records = self.s, self.world.records
        disposition = "ORDER_PLACED" if s.order else disposition
        if s.cart.lines and not s.order:  # call ended with an unconfirmed order: keep it as a draft, never auto-confirm
            records.add("draft_order", s.retailer.id, s.call_id, cart=s.cart.snapshot())
        for lost in s.cart.lost_demand():
            records.add("lost_demand", s.retailer.id, s.call_id, **lost)
        pitch = (s.brief or {}).get("cross_sell")
        if cross_sell_response == "declined" and pitch:
            records.add("pitch_declined", s.retailer.id, s.call_id, sku_id=pitch["sku_id"],
                        date=config.AS_OF_DATE.isoformat())
        records.add("call_summary", s.retailer.id, s.call_id, disposition=disposition, summary=summary,
                    cross_sell_response=cross_sell_response)
        s.finish(disposition)
        return {"ok": True, "ended": True}
