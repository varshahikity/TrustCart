import os
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

BASE_DIR = Path(__file__).resolve().parent


def _bool(name, default):
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


def normalize_database_url(url=""):
    url = (url or "").strip()
    if not url:
        return ""
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    params = parse_qsl(parsed.query, keep_blank_values=True)
    cleaned = []
    seen_ssl = None
    for k, v in params:
        if k.lower() == "sslmode":
            if seen_ssl is None and v:
                seen_ssl = v
            continue
        cleaned.append((k, v))
    if seen_ssl is not None:
        cleaned.append(("sslmode", seen_ssl))
    elif host.endswith(".render.com"):
        cleaned.append(("sslmode", "require"))
    return urlunparse(parsed._replace(query=urlencode(cleaned)))


def _database_url():
    return normalize_database_url(os.environ.get("DATABASE_URL", ""))


_APP_BASE = (os.environ.get("APP_BASE_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "http://127.0.0.1:5000").strip().rstrip("/")
_DEFAULT_SECURE_COOKIE = _APP_BASE.startswith("https://") or _bool("RENDER", False)


class Config:
    # ---- Secrets and identity (set real values in .env / Render env vars) ----
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-secret-change-me")
    BRAND_NAME = os.environ.get("BRAND_NAME", "TrustCart")
    # Used inside QR codes. Must be the address customers will actually open.
    APP_BASE_URL = _APP_BASE

    # ---- Storage ----
    DATABASE_URL = _database_url()
    REQUIRE_POSTGRES = _bool("REQUIRE_POSTGRES", _bool("RENDER", False))
    DATABASE = os.environ.get("DATABASE", str(BASE_DIR / "instance" / "trustcart.db"))
    UPLOAD_FOLDER = os.environ.get("UPLOAD_FOLDER", str(BASE_DIR / "uploads"))
    MAX_CONTENT_LENGTH = 24 * 1024 * 1024   # whole request
    MAX_UPLOAD_BYTES = int(os.environ.get("MAX_UPLOAD_MB", "5")) * 1024 * 1024  # per file

    # ---- Sessions ----
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _bool("SESSION_COOKIE_SECURE", _DEFAULT_SECURE_COOKIE)

    # ---- Document verification ----
    OCR_ENGINE = os.environ.get("OCR_ENGINE", "auto")          # auto | rapidocr | tesseract
    TESSERACT_CMD = os.environ.get("TESSERACT_CMD", "")
    OCR_MIN_CONFIDENCE = float(os.environ.get("OCR_MIN_CONFIDENCE", "0.80"))
    VERIFICATION_ASYNC = _bool("VERIFICATION_ASYNC", True)
    AUTO_APPROVE_MIN_PERCENT = float(os.environ.get("AUTO_APPROVE_MIN_PERCENT", "75"))
    AUTO_REJECT_MAX_PERCENT = float(os.environ.get("AUTO_REJECT_MAX_PERCENT", "60"))

    # ---- GST official record (Phase 1/2) ----
    GST_PROVIDER = os.environ.get("GST_PROVIDER", "manual")
    GST_API_URL = os.environ.get("GST_API_URL", "")
    GST_API_KEY = os.environ.get("GST_API_KEY", "")
    GST_API_KEY_HEADER = os.environ.get("GST_API_KEY_HEADER", "Authorization")
    GST_API_KEY_PREFIX = os.environ.get("GST_API_KEY_PREFIX", "Bearer ")
    GST_API_FIELD_MAP = os.environ.get("GST_API_FIELD_MAP", "")
    GST_API_TIMEOUT = float(os.environ.get("GST_API_TIMEOUT", "10"))
    GST_PORTAL_URL = "https://services.gst.gov.in/services/quicklinks/searchtxp"

    # ---- Shopping ----
    PRODUCTS_PER_PAGE = 12
    MAX_LINE_QTY = 10

    # ---- Abuse controls ----
    RATE_LIMIT_ENABLED = _bool("RATE_LIMIT_ENABLED", True)
