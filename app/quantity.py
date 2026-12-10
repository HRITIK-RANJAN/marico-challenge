"""Turn what the retailer said ("2 box", "10 litre", "aadha darjan") into whole selling units.

The model extracts value + unit from speech; this module does the arithmetic and
refuses to guess: unknown conversions and vague amounts become a clarifying question.
"""
from dataclasses import dataclass

from app.catalog import pack_amount
from app.data import Product

_CASE_UNITS = {"box", "case", "carton"}
_VOLUME_WEIGHT = {"litre": ("ml", 1000), "ml": ("ml", 1), "kg": ("g", 1000), "gram": ("g", 1)}


@dataclass(frozen=True)
class Qty:
    units: int | None = None
    error: str | None = None
    message: str | None = None  # instruction for the agent when there is an error


def _error(code: str, message: str) -> Qty:
    return Qty(error=code, message=message)


def normalise(product: Product, value: float, unit: str, last_qty: int | None = None) -> Qty:
    """Convert (value, unit) to a whole number of selling units of `product`."""
    if unit in _CASE_UNITS:
        return _error("NEEDS_UNIT_CLARIFICATION",
                      "No box/case size is available, so do not convert. Ask how many pieces or packs the retailer wants.")
    if unit == "same_as_last":
        if last_qty:
            return Qty(units=last_qty)
        return _error("NEEDS_QUANTITY", "There is no previous order for this product. Ask for a number.")
    if unit == "vague" or value <= 0:
        return _error("NEEDS_QUANTITY", "The amount is unclear. Ask the retailer for an exact number; do not infer one.")

    if unit in _VOLUME_WEIGHT:  # "10 litre" of a pack product
        base, factor = _VOLUME_WEIGHT[unit]
        pack, pack_base = pack_amount(product)
        if base != pack_base:
            return _error("NEEDS_UNIT_CLARIFICATION", f"{unit} does not match the {product.pack} pack. Ask for packs.")
        packs = value * factor / pack
        if abs(packs - round(packs)) > 1e-6 or round(packs) < 1:
            return _error("NEEDS_UNIT_CLARIFICATION",
                          f"{value:g} {unit} is not a whole number of {product.pack} packs. Ask how many packs.")
        return Qty(units=round(packs))

    count = value * 12 if unit == "dozen" else value  # selling_unit, unspecified, dozen
    if abs(count - round(count)) > 1e-6:
        return _error("NEEDS_QUANTITY", "Quantities must be whole numbers. Ask the retailer to confirm.")
    return Qty(units=round(count))
