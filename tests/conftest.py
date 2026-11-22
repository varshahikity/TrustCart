import hashlib
import io
from pathlib import Path

import pytest
from werkzeug.security import generate_password_hash

from app import create_app
from app.db import get_db, init_db
from database.seed_demo_data import seed, seed_qr_orders, verify_seeded_sellers

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "demo_samples" / "documents"
QRS = ROOT / "demo_samples" / "qr"
_OCR_CACHE = {}

FORM_A = {"name": "Rohit Sharma (Demo)", "business_name": "Sunrise Traders (Synthetic)",
          "phone": "9876543210", "password": "Demo@12345", "confirm_password": "Demo@12345",
          "address": "21 Demo Market Road, Bengaluru, Karnataka 560002",
          "business_type": "Sole proprietorship", "registration_number": "DEMO-REG-1001", "seller_role": "owner"}
B_FILES = ("B_mismatch/1_business_registration.png", "B_mismatch/2_identity.png", "B_mismatch/3_supporting_tax.png")
C_FILES = ("C_expired/1_business_registration_EXPIRED.png", "A_approval_match/2_identity.png", "A_approval_match/3_supporting_tax.pdf")
H_FILES = ("H_manual_review_band/1_business_registration.png", "H_manual_review_band/2_identity.png",
           "H_manual_review_band/3_supporting_tax.png")
A_FILES = ("A_approval_match/1_business_registration.png", "A_approval_match/2_identity.png",
           "A_approval_match/3_supporting_tax.pdf")


@pytest.fixture(autouse=True)
def cached_ocr(monkeypatch):
    """Real OCR, but each distinct file is only read once per test run (keeps the suite fast)."""
    from services import ocr_service
    real = ocr_service.extract

    def wrapped(path, cfg):
        key = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        if key not in _OCR_CACHE:
            _OCR_CACHE[key] = real(path, cfg)
        return _OCR_CACHE[key]
    monkeypatch.setattr(ocr_service, "extract", wrapped)


@pytest.fixture()
def app(tmp_path):
    app = create_app({"TESTING": True, "WTF_CSRF_ENABLED": False, "RATE_LIMIT_ENABLED": False,
                      "VERIFICATION_ASYNC": False, "DATABASE": str(tmp_path / "t.db"),
                      "UPLOAD_FOLDER": str(tmp_path / "up"), "APP_BASE_URL": "http://127.0.0.1:5000"})
    with app.app_context():
        init_db()
        seed(get_db())
        verify_seeded_sellers(app)
        seed_qr_orders(get_db(), app.config)
        get_db().execute("INSERT INTO users (name,email,password_hash,role) VALUES ('Admin One','admin@test.local',?,'admin')",
                         (generate_password_hash("Admin@12345"),))
        get_db().commit()
    return app


@pytest.fixture()
def client(app):
    return app.test_client()


def new_client(app):
    return app.test_client()


def login(c, email, password="Demo@12345", path="/login"):
    return c.post(path, data={"email": email, "password": password}, follow_redirects=True)


def admin_login(c):
    return login(c, "admin@test.local", "Admin@12345", "/admin/login")


def doc(rel):
    return (io.BytesIO((DOCS / rel).read_bytes()), Path(rel).name)


def seller_data(email, files=A_FILES, **over):
    data = dict(FORM_A, email=email)
    for key, rel in zip(("business_registration", "identity", "supporting"), files):
        data[key] = doc(rel) if isinstance(rel, str) else rel
    data.update(over)
    return data


def register_seller(c, email, files=A_FILES, **over):
    return c.post("/seller/register", data=seller_data(email, files, **over),
                  content_type="multipart/form-data", follow_redirects=True)


def profile_for(app, email):
    with app.app_context():
        return dict(get_db().execute("""SELECT s.* FROM seller_profiles s JOIN users u ON u.id=s.user_id
                                        WHERE u.email=?""", (email,)).fetchone())


def q(app, sql, args=()):
    with app.app_context():
        return [dict(r) for r in get_db().execute(sql, args).fetchall()]


def qone(app, sql, args=()):
    rows = q(app, sql, args)
    return rows[0] if rows else None
