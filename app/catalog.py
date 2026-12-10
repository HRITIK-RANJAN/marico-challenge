"""Find products from the loose words a retailer uses ("Parachute small bottle", "gold 5 litre")."""
import re

from app.data import DataStore, Product

# Colloquial words mapped to words that appear in the catalogue: Hinglish, common misspellings, Hindi script (what a
# Hindi speech recogniser writes), and brand names it is known to mishear (बिहार for Nihar).
_ALIASES = {
    "nariyal": "coconut", "tel": "oil", "shahad": "honey", "deo": "deodorant", "deodorant": "deodorant",
    "chhoti": "small", "chhota": "small", "choti": "small", "chota": "small",
    "badi": "big", "bada": "big", "large": "big",
    "setwet": "set wet", "sachets": "sachet", "packet": "sachet",
    "parashoot": "parachute", "parachut": "parachute", "parasoot": "parachute", "safola": "saffola",
    "saffolla": "saffola", "safolla": "saffola", "liven": "livon", "livo": "livon", "livan": "livon",
    "nihaar": "nihar", "nehar": "nihar", "bihar": "nihar", "oat": "oats",
    "पैराशूट": "parachute", "पेराशूट": "parachute", "पैरासूट": "parachute", "पैराशूट्स": "parachute",
    "सफोला": "saffola", "सफ़ोला": "saffola", "लिवॉन": "livon", "लिवोन": "livon", "लीवो": "livon", "लिवो": "livon",
    "निहार": "nihar", "बिहार": "nihar", "सेटवेट": "set wet", "सेट": "set", "वेट": "wet",
    "नारियल": "coconut", "तेल": "oil", "शहद": "honey", "ओट्स": "oats", "जेल": "gel", "सीरम": "serum",
    "गोल्ड": "gold", "एक्टिव": "active", "डियो": "deodorant", "डिओ": "deodorant", "क्रीम": "cream",
    "हेयर": "hair", "मसाला": "masala", "पीनट": "peanut", "बटर": "butter", "जैस्मिन": "jasmine", "एलोवेरा": "aloe vera",
    "छोटी": "small", "छोटा": "small", "बड़ी": "big", "बड़ा": "big",
}
# Pack units as a Hindi recogniser writes them, rewritten so the pack-size pattern below can read them.
_UNIT_WORDS = {"लीटर": "litre", "लिटर": "litre", "किलो": "kg", "ग्राम": "g", "एमएल": "ml", "मिली": "ml"}
_STOPWORDS = {"the", "a", "an", "of", "ka", "ki", "ke", "wala", "wali", "bottle", "pack", "piece", "pieces", "ek", "do"}
_PACK_UNITS = {"ml": ("ml", 1), "l": ("ml", 1000), "ltr": ("ml", 1000), "litre": ("ml", 1000), "liter": ("ml", 1000),
               "g": ("g", 1), "gm": ("g", 1), "gram": ("g", 1), "kg": ("g", 1000), "kilo": ("g", 1000)}
_QTY_PACK = re.compile(r"(\d+(?:\.\d+)?)\s*(ml|ltr|litre|liter|l|gm|gram|g|kg|kilo)\b")


def pack_amount(product: Product) -> tuple[float, str]:
    """Pack size in base units, e.g. '1 litre' -> (1000, 'ml'), '500 g' -> (500, 'g')."""
    value, unit = product.pack.split()
    base, factor = _PACK_UNITS[unit]
    return float(value) * factor, base


def _words(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[a-z]+|[\u0900-\u0DFF]+", text.lower()):  # Latin, or any Indian script
        out.extend(_ALIASES.get(w, w).split())
    return [w for w in out if w not in _STOPWORDS]


def search(store: DataStore, query: str, limit: int = 4) -> list[Product]:
    """Best-matching products, most relevant first. Several close matches means: ask the retailer."""
    q = query.lower()
    for word, unit in _UNIT_WORDS.items():
        q = q.replace(word, unit)
    wanted_packs = {(float(v) * _PACK_UNITS[u][1], _PACK_UNITS[u][0]) for v, u in _QTY_PACK.findall(q)}
    words = set(_words(_QTY_PACK.sub(" ", q)))
    scored = []
    for p in store.products.values():
        terms = set(_words(f"{p.brand} {p.name} {p.category} {p.unit}"))
        score = 2 * len(words & terms)
        if pack_amount(p) in wanted_packs:
            score += 3
        amount, base = pack_amount(p)
        if "small" in words and base == "ml" and amount <= 200:
            score += 2
        if "big" in words and base == "ml" and amount >= 500:
            score += 2
        if score:
            scored.append((score, p))
    scored.sort(key=lambda sp: (-sp[0], sp[1].sku_id))
    if not scored:
        return []
    best = scored[0][0]
    return [p for s, p in scored if s >= best - 1][:limit]
