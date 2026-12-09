import io
import os

import pytest

from app import create_app
from app.db import get_db, init_db
from tests.conftest import (admin_login, login, new_client, q, qone, register_seller, seller_data)


def test_customer_register_login_logout(client):
    r = client.post("/register", data={"name": "Asha Rao", "email": "asha@test.dev", "phone": "9876543210",
                                       "password": "Passw0rdX", "confirm_password": "Passw0rdX"}, follow_redirects=True)
    assert b"Welcome, Asha" in r.data
    client.post("/logout")
    assert b"Welcome, Asha" in login(client, "asha@test.dev", "Passw0rdX").data


def test_duplicate_email_weak_password_and_bad_credentials(client):
    r = client.post("/register", data={"name": "Dup", "email": "CUSTOMER@demo.trustcart.local", "phone": "9876543210",
                                       "password": "Passw0rdX", "confirm_password": "Passw0rdX"})
    assert b"already exists" in r.data
    r = client.post("/register", data={"name": "A", "email": "nope", "phone": "1", "password": "short", "confirm_password": "x"})
    for msg in (b"full name", b"valid email", b"valid phone", b"at least 8"):
        assert msg in r.data
    assert b"Incorrect email or password" in login(client, "customer@demo.trustcart.local", "wrong").data
    assert b"Incorrect email or password" in login(client, "nobody@x.com", "whatever1").data


def test_admin_and_public_logins_are_separate(client):
    assert b"Incorrect email or password" in login(client, "admin@test.local", "Admin@12345").data
    assert b"Incorrect email or password" in login(client, "customer@demo.trustcart.local", path="/admin/login").data
    assert b"Dashboard" in admin_login(client).data


def test_role_restrictions(client, app):
    assert client.get("/account/").status_code == 302
    assert client.get("/admin/").headers["Location"].endswith("/admin/login")
    login(client, "customer@demo.trustcart.local")
    for url in ("/seller/", "/admin/", "/admin/sellers", "/admin/orders", "/admin/reports", "/seller/orders", "/seller/products"):
        assert client.get(url).status_code == 403, url
    client.post("/logout")
    login(client, "seller1@demo.trustcart.local")
    for url in ("/admin/", "/account/", "/cart", "/orders"):
        assert client.get(url).status_code == 403, url
    client.post("/logout")
    admin_login(client)
    for url in ("/account/", "/seller/", "/cart"):
        assert client.get(url).status_code == 403, url


def test_open_redirect_blocked(client):
    r = client.post("/login?next=//evil.com", data={"email": "customer@demo.trustcart.local", "password": "Demo@12345"})
    assert "evil.com" not in r.headers["Location"]


def test_csrf_enforced_when_enabled(tmp_path):
    app = create_app({"TESTING": True, "WTF_CSRF_ENABLED": True, "RATE_LIMIT_ENABLED": False,
                      "DATABASE": str(tmp_path / "c.db"), "UPLOAD_FOLDER": str(tmp_path / "u")})
    with app.app_context():
        init_db()
    c = app.test_client()
    assert c.post("/login", data={"email": "a@b.co", "password": "x"}).status_code == 400
    assert c.post("/logout").status_code == 400


def test_rate_limit_on_login(tmp_path):
    app = create_app({"TESTING": True, "WTF_CSRF_ENABLED": False, "RATE_LIMIT_ENABLED": True,
                      "DATABASE": str(tmp_path / "r.db"), "UPLOAD_FOLDER": str(tmp_path / "u")})
    with app.app_context():
        init_db()
    from app import ratelimit
    ratelimit.reset()
    c = app.test_client()
    codes = [c.post("/login", data={"email": "a@b.co", "password": "x"}).status_code for _ in range(17)]
    assert codes[0] == 200 and codes[-1] == 429
    ratelimit.reset()


def test_security_headers_and_error_pages(client):
    r = client.get("/")
    assert r.headers["X-Frame-Options"] == "DENY" and r.headers["X-Content-Type-Options"] == "nosniff"
    assert client.get("/nope").status_code == 404


def test_upload_filter_rejects_unsafe_files(client, app):
    bad = seller_data("x@y.test", identity=(io.BytesIO(b"MZ binary"), "virus.exe"))
    assert b"only PDF, JPG or PNG" in client.post("/seller/register", data=bad, content_type="multipart/form-data").data
    fake = seller_data("x@y.test", identity=(io.BytesIO(b"not really a png"), "id.png"))
    assert b"does not match its extension" in client.post("/seller/register", data=fake, content_type="multipart/form-data").data
    big = seller_data("x@y.test", identity=(io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"0" * (6 * 1024 * 1024)), "big.png"))
    assert b"larger than" in client.post("/seller/register", data=big, content_type="multipart/form-data").data
    assert q(app, "SELECT COUNT(*) AS n FROM users WHERE email='x@y.test'")[0]["n"] == 0


def test_documents_are_private_and_path_traversal_blocked(client, app):
    register_seller(client, "priv@seller.test")
    client.post("/logout")
    doc = qone(app, "SELECT id FROM seller_documents ORDER BY id DESC LIMIT 1")
    assert client.get(f"/admin/documents/{doc['id']}").status_code == 302
    login(client, "customer@demo.trustcart.local")
    assert client.get(f"/admin/documents/{doc['id']}").status_code == 403
    client.post("/logout")
    admin_login(client)
    assert client.get(f"/admin/documents/{doc['id']}").status_code == 200
    with app.app_context():
        get_db().execute("UPDATE seller_documents SET stored_path='../../../etc/passwd' WHERE id=?", (doc["id"],))
        get_db().commit()
    assert client.get(f"/admin/documents/{doc['id']}").status_code == 404


def test_login_page_and_admin_page_structure(client):
    r = client.get("/login")
    assert r.status_code == 200
    for text in (
        b"Welcome to",
        b"TrustCart",
        b"Choose your account and sign in.",
        b"Customer Login",
        b"Seller Login",
        b"Email Address",
        b"Seller Email",
        b"Forgot Password?",
        b"New customer?",
        b"New seller?",
        b"Administrator Access",
        b"Secure Admin Login",
        b'href="/admin/login"',
        b'name="login_role" value="customer"',
        b'name="login_role" value="seller"',
        b"data-toggle-password",
    ):
        assert text in r.data

    ar = client.get("/admin/login")
    assert ar.status_code == 200
    for text in (b"Administrator Access", b"Admin Login", b"Admin Username", b"Secure Login", b"data-toggle-password"):
        assert text in ar.data
    assert b"Register" not in ar.data
    assert client.get("/admin/register").status_code == 404


def test_separate_customer_and_seller_card_logins(client, app):
    # Customer login card -> Customer Dashboard
    r = client.post("/login", data={
        "login_role": "customer",
        "email": "customer@demo.trustcart.local",
        "password": "Demo@12345",
    }, follow_redirects=True)
    assert b"Your customer dashboard" in r.data
    client.post("/logout")

    # Seller login card -> Seller Dashboard
    r = client.post("/login", data={
        "login_role": "seller",
        "email": "seller1@demo.trustcart.local",
        "password": "Demo@12345",
    }, follow_redirects=True)
    assert b"Seller dashboard" in r.data
    client.post("/logout")

    # Cross-role login attempts are blocked
    r = client.post("/login", data={
        "login_role": "customer",
        "email": "seller1@demo.trustcart.local",
        "password": "Demo@12345",
    })
    assert r.status_code == 200 and b"Seller Login card" in r.data
    assert client.get("/seller/").status_code == 302

    r = client.post("/login", data={
        "login_role": "seller",
        "email": "customer@demo.trustcart.local",
        "password": "Demo@12345",
    })
    assert r.status_code == 200 and b"Customer Login card" in r.data
    assert client.get("/account/").status_code == 302

    # Admin rejected on both public cards
    for role in ("customer", "seller"):
        r = client.post("/login", data={
            "login_role": role,
            "email": "admin@test.local",
            "password": "Admin@12345",
        })
        assert b"Incorrect email or password" in r.data


def test_admin_login_with_username_and_email(client):
    r = client.post("/admin/login", data={"username": "Admin One", "password": "Admin@12345"}, follow_redirects=True)
    assert b"Dashboard" in r.data
    client.post("/logout")

    r = client.post("/admin/login", data={"username": "admin@test.local", "password": "Admin@12345"}, follow_redirects=True)
    assert b"Dashboard" in r.data
    client.post("/logout")

    r = client.post("/admin/login", data={"username": "Admin One", "password": "wrong"})
    assert b"Incorrect email or password" in r.data


def test_admin_login_duplicate_username_resolves_by_password(client, app):
    from werkzeug.security import generate_password_hash
    with app.app_context():
        db = get_db()
        db.execute(
            "INSERT INTO users (name,email,password_hash,role) VALUES (?,?,?,'admin')",
            ("SharedAdmin", "shared1@test.local", generate_password_hash("FirstPass1")),
        )
        db.execute(
            "INSERT INTO users (name,email,password_hash,role) VALUES (?,?,?,'admin')",
            ("SharedAdmin", "shared2@test.local", generate_password_hash("SecondPass2")),
        )
        db.commit()

    r1 = client.post("/admin/login", data={"username": "SharedAdmin", "password": "FirstPass1"}, follow_redirects=True)
    assert b"Dashboard" in r1.data
    client.post("/logout")

    r2 = client.post("/admin/login", data={"username": "sharedadmin", "password": "SecondPass2"}, follow_redirects=True)
    assert b"Dashboard" in r2.data
    client.post("/logout")

    r_bad = client.post("/admin/login", data={"username": "SharedAdmin", "password": "WrongPass9"})
    assert b"Incorrect email or password" in r_bad.data


def test_forgot_and_reset_password_flow(client):
    # Wrong phone rejected
    r = client.post("/forgot-password", data={
        "role": "customer",
        "email": "customer@demo.trustcart.local",
        "phone": "1111111111",
    })
    assert b"could not verify" in r.data

    # Admin cannot reset via public form even if role=admin is passed
    r = client.post("/forgot-password", data={
        "role": "admin",
        "email": "admin@test.local",
        "phone": "",
    })
    assert b"could not verify" in r.data

    # Valid customer verification redirects to reset token page
    r = client.post("/forgot-password", data={
        "role": "customer",
        "email": "customer@demo.trustcart.local",
        "phone": "9000000003",
    }, follow_redirects=False)
    assert r.status_code == 302
    reset_url = r.headers["Location"]
    assert "/reset-password/" in reset_url

    # Reset password
    r = client.post(reset_url, data={
        "password": "NewPass123",
        "confirm_password": "NewPass123",
    }, follow_redirects=True)
    assert b"Your password has been updated" in r.data

    # Token is single-use: reusing it fails
    r = client.get(reset_url, follow_redirects=True)
    assert b"no longer valid" in r.data

    # Old password fails, new password succeeds
    assert b"Incorrect email or password" in login(client, "customer@demo.trustcart.local", "Demo@12345").data
    r = client.post("/login", data={
        "login_role": "customer",
        "email": "customer@demo.trustcart.local",
        "password": "NewPass123",
    }, follow_redirects=True)
    assert b"Your customer dashboard" in r.data
