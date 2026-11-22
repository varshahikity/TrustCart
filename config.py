import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def _bool(name, default):
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


class Config:
    # ---- Secrets and identity (set real values in .env) ----
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-secret-change-me")
    BRAND_NAME = os.environ.get("BRAND_NAME", "TrustCart")
    # Used inside QR codes. Must be the address customers will actually open.
    APP_BASE_URL = os.environ.get("APP_BASE_URL", "http://127.0.0.1:5000").rstrip("/")

    # ---- Storage ----
    DATABASE = str(BASE_DIR / "instance" / "trustcart.db")
    UPLOAD_FOLDER = str(BASE_DIR / "uploads")
    MAX_CONTENT_LENGTH = 24 * 1024 * 1024   # whole request
    MAX_UPLOAD_BYTES = int(os.environ.get("MAX_UPLOAD_MB", "5")) * 1024 * 1024  # per file

    # ---- Sessions ----
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _bool("SESSION_COOKIE_SECURE", False)  # True behind HTTPS

    # ---- Document verification ----
    OCR_ENGINE = os.environ.get("OCR_ENGINE", "auto")          # auto | rapidocr | tesseract
    TESSERACT_CMD = os.environ.get("TESSERACT_CMD", "")         # e.g. C:\Program Files\Tesseract-OCR\tesseract.exe
    OCR_MIN_CONFIDENCE = float(os.environ.get("OCR_MIN_CONFIDENCE", "0.80"))
    VERIFICATION_ASYNC = _bool("VERIFICATION_ASYNC", True)      # run OCR in a background thread
    # Automatic decision on the overall match percentage (see README section 5)
    AUTO_APPROVE_MIN_PERCENT = float(os.environ.get("AUTO_APPROVE_MIN_PERCENT", "75"))   # >= this: approved automatically
    AUTO_REJECT_MAX_PERCENT = float(os.environ.get("AUTO_REJECT_MAX_PERCENT", "60"))     # <= this: rejected automatically

    # ---- GST official record (Phase 1/2) ----
    # manual: the administrator enters what they read on the official GST taxpayer search.
    # api:    also allow a lookup through an authorised provider you have a key for (see README).
    GST_PROVIDER = os.environ.get("GST_PROVIDER", "manual")                 # manual | api
    GST_API_URL = os.environ.get("GST_API_URL", "")                         # must contain {gstin}
    GST_API_KEY = os.environ.get("GST_API_KEY", "")
    GST_API_KEY_HEADER = os.environ.get("GST_API_KEY_HEADER", "Authorization")
    GST_API_KEY_PREFIX = os.environ.get("GST_API_KEY_PREFIX", "Bearer ")
    GST_API_FIELD_MAP = os.environ.get("GST_API_FIELD_MAP", "")             # JSON: our field -> path in the response
    GST_API_TIMEOUT = float(os.environ.get("GST_API_TIMEOUT", "10"))
    GST_PORTAL_URL = "https://services.gst.gov.in/services/quicklinks/searchtxp"

    # ---- Shopping ----
    PRODUCTS_PER_PAGE = 12
    MAX_LINE_QTY = 10

    # ---- Abuse controls ----
    RATE_LIMIT_ENABLED = _bool("RATE_LIMIT_ENABLED", True)
