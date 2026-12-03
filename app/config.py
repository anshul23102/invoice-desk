import os


def _load_env():
    """Tiny .env loader (no dependency). Keys live in /Users/aj.ts1758/zamp-ps1/.env, never in code or chat."""
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
    if os.path.exists(path):
        for line in open(path):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data")
DB_PATH = os.environ.get("PS1_DB", os.path.join(ROOT, "ps1.db"))
UPLOAD_DIR = os.environ.get("PS1_UPLOADS", os.path.join(ROOT, "uploads"))
OCR_BIN = os.path.join(ROOT, "app", "ocr", "vision_ocr")
MAX_UPLOAD_BYTES = 15 * 1024 * 1024
STAGE_DELAY = float(os.environ.get("PS1_STAGE_DELAY", "0"))   # optional pacing so a live viewer can follow
POLICY_VERSION = "2026-11-26.1"
PIPELINE_VERSION = "ps1-0.1"

DEFAULT_POLICY = {
    "arithmetic_tolerance": "1.00",   # INR rounding allowed when reconciling printed amounts
    "overspend_tolerance": "0.00",    # authorised overspend against a PO line, in rupees
    "overspend_tolerance_pct": "1.0",   # ...or this % of the PO line, whichever is larger, but never more than the cap below
    "overspend_tolerance_cap": "5000.00",
    "price_tolerance": "0.00",        # allowed absolute difference between invoice unit rate and PO unit rate
    "price_tolerance_pct": "0.5",     # ...or this many percent of the PO rate, whichever is larger (rate rounding)
    "buyer_name": "Hexa Retail Pvt Ltd",
    "buyer_gstin": "29AAJCH4821K1Z8",
}
os.makedirs(UPLOAD_DIR, exist_ok=True)

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
GEMINI_MODELS = [m.strip() for m in os.environ.get("GEMINI_MODEL", "gemini-3-flash-preview,gemini-3.1-flash-lite,gemini-3.8-flash,gemini-3.7-flash").split(",") if m.strip()]  # tried in order
GEMINI_MODEL = GEMINI_MODELS[0]
GEMINI_TIMEOUT = float(os.environ.get("GEMINI_TIMEOUT", "90"))
READ_MODE = os.environ.get("PS1_READ_MODE", "always")   # always = second reader on every invoice; auto = only when the rule reader is unsure

READERS = [x.strip() for x in os.environ.get("PS1_READERS", "gemini").split(",") if x.strip()]
GEMINI_BUDGET = float(os.environ.get("GEMINI_BUDGET", "45"))   # seconds one invoice may spend waiting on the second reader
GEMINI_RPM = float(os.environ.get("GEMINI_RPM", "5"))   # hard ceiling on requests per minute sent to Google (every HTTP attempt counts)
