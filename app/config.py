"""Central configuration: paths, model settings and business thresholds.

Every tunable lives here so the business rules in SOLUTION_DESIGN.md (section 7)
can be changed in one place. Environment variables override the defaults.
"""
import os
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_env_file(path: Path) -> None:
    """Read KEY=value lines from a .env file into the environment, so keys and model choices survive a new terminal.
    Variables already set in the shell win; blank lines and # comments are skipped."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            value = value.strip().strip('"').strip("'")
            if value:
                os.environ.setdefault(key.strip(), value)


load_env_file(ROOT / ".env")
DATA_FILE = Path(os.getenv("DATA_FILE", ROOT / "data" / "Marico_Synthetic_Data.xlsx"))
OUT_DIR = Path(os.getenv("OUT_DIR", ROOT / "out"))

# The workbook is a snapshot taken on this date; every "days since" is relative to it.
AS_OF_DATE = date.fromisoformat(os.getenv("AS_OF_DATE", "2026-11-20"))
DEMO_TIME = os.getenv("DEMO_TIME", "15:30")  # simulated local time of the demo day (IST)

AGENT_NAME = os.getenv("AGENT_NAME", "Priya")

# --- LLM -----------------------------------------------------------------
MODEL = os.getenv("MODEL", "claude-opus-5-5")
EFFORT = os.getenv("EFFORT", "low")  # low = fastest replies, right for voice
MAX_TOKENS = 4096  # thinking tokens count towards this, so keep headroom
MAX_TOOL_ROUNDS = 6  # tool-call rounds allowed inside one retailer turn
HANDOVER_AFTER_FAILURES = 3  # this many failed replies in a row: hand the call to a person, end it politely
# A phone call can't wait long: fail fast, then try a fallback model (FALLBACK_MODELS) or apologise.
LLM_TIMEOUT_S = float(os.getenv("LLM_TIMEOUT_S", "12"))  # per request; a slow model is swapped for another once
LLM_MAX_RETRIES = 1
LLM_BUSY_PAUSE_S = 1.5
PREFER_FASTER_MODEL_S = 600  # after the main model times out, lead with the model that answered for 10 minutes
ASR_MIN_CONFIDENCE = 0.6  # below this, speech recognition is treated as unsure and numbers get re-confirmed  # when every model is busy, wait this long and try the main model once more

# Balanced mode: fewer model requests per call, so free-tier keys last longer and replies come faster.
SCRIPTED_GREETING = os.getenv("SCRIPTED_GREETING", "1") == "1"  # fixed opening line: instant, no model request
SPEAK_WITH_TOOLS = os.getenv("SPEAK_WITH_TOOLS", "1") == "1"  # skip the follow-up request when a tool just
#                                                               confirms what the agent already said
# Re-run a request on a fallback model if the safety classifier declines it.
ENABLE_FALLBACKS = os.getenv("ENABLE_FALLBACKS", "1") == "1"
FALLBACK_MODEL = os.getenv("FALLBACK_MODEL", "claude-opus-4-8")

# --- Voice: natural speech made on the server (app/tts.py); the browser's voice is the fallback ----
# TTS_PROVIDER = auto (Sarvam if SARVAM_API_KEY, else Gemini if GEMINI_API_KEY) | sarvam | gemini | browser
SARVAM_TTS_MODEL = os.getenv("SARVAM_TTS_MODEL", "bulbul:v3")
SARVAM_SPEAKER = os.getenv("SARVAM_SPEAKER", "priya")
GEMINI_TTS_MODEL = os.getenv("GEMINI_TTS_MODEL", "gemini-3.8-flash-tts")
GEMINI_VOICE = os.getenv("GEMINI_VOICE", "Kore")
# One short style, identical for every clip: Google's guide says long persona/accent styles are the main cause of the
# voice drifting between requests (the voice itself, Kore, carries the persona).
TTS_STYLE = os.getenv("TTS_STYLE", "warm, friendly and natural, at a relaxed pace")
TTS_SEED = 7  # the same decoding seed for every clip, so the parts of one reply are made the same way
TTS_PACE = float(os.getenv("TTS_PACE", "1.0"))
TTS_TIMEOUT_S = 15
TTS_PAUSE_S = 300  # after a quota, credit or key error, use the browser voice for 5 minutes

# --- Business rules (SOLUTION_DESIGN.md section 7) -------------------------
LOW_STOCK_UNITS = 15  # 1..15 units is "Low stock", 0 is "Out of stock"
URGENT_DAYS = 7  # shelf stock expected to last <= 7 days
LEAD_TIME_DAYS = 2  # assumed distributor lead time, used for cover maths only
SAFETY_FACTOR = 0.20  # extra cover on top of expected demand
QTY_CAP_FACTOR = 1.5  # suggestion never exceeds 1.5x the biggest recent order
MAX_PROACTIVE_LINES = 4  # lines the agent raises on its own (voice limit)
MAX_PROACTIVE_LINES_HIGH = 6  # High-segment retailers handle bigger baskets
BASKET_MAX_VS_TOV = 1.5  # trim proactive basket above 1.5x typical order value
BASKET_CONFIRM_VS_TOV = 3.0  # ask the retailer to double-check above 3x TOV
UNUSUAL_QTY_FACTOR = 3  # a line above 3x monthly average needs confirmation...
UNUSUAL_QTY_FLOOR = 12  # ...unless it is below this many units
MIN_GAP_AFTER_ORDER = 0.5  # don't call within 0.5 x purchase frequency of an order
CROSS_SELL_BASKET_SHARE = 0.12  # trial quantity capped at ~12% of typical order value
REFUSAL_COOLDOWN_DAYS = 30  # don't repeat a pitch the retailer declined
