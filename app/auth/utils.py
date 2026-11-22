import functools
import re

from flask import abort, flash, g, redirect, request, session, url_for

from app.db import get_db

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_RE = re.compile(r"^\+?[0-9][0-9\s\-]{6,14}$")
REG_NO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-/]{4,29}$")


def load_user():
    """Load the signed-in user for this request into g.user."""
    g.user = None
    uid = session.get("user_id")
    if uid:
        row = get_db().execute(
            "SELECT id, name, email, phone, role, status FROM users WHERE id = ?", (uid,)
        ).fetchone()
        if row and row["status"] == "active":
            g.user = row
        else:
            session.clear()


def login_required(*roles):
    """Backend-enforced access control. Usage: @login_required('seller')."""
    def deco(view):
        @functools.wraps(view)
        def wrapped(*args, **kwargs):
            if g.user is None:
                flash("Please sign in to continue.", "error")
                if roles == ("admin",):
                    return redirect(url_for("admin.login"))
                return redirect(url_for("auth.login", next=request.path))
            if roles and g.user["role"] not in roles:
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return deco


def safe_next(target):
    if target and target.startswith("/") and not target.startswith("//"):
        return target
    return None


def home_endpoint(role):
    return {"customer": "customers.dashboard", "seller": "sellers.dashboard",
            "admin": "admin.dashboard"}.get(role, "main.home")


def validate_password(pw, confirm=None):
    if len(pw) < 8:
        return "Password must be at least 8 characters."
    if not (re.search(r"[A-Za-z]", pw) and re.search(r"[0-9]", pw)):
        return "Password must contain at least one letter and one number."
    if confirm is not None and pw != confirm:
        return "Passwords do not match."
    return None


def validate_common(form, errors):
    """Validate name, email, phone fields shared by both registration forms."""
    name = form.get("name", "").strip()
    email = form.get("email", "").strip().lower()
    phone = form.get("phone", "").strip()
    if len(name) < 2 or len(name) > 80:
        errors["name"] = "Enter your full name (2 to 80 characters)."
    if not EMAIL_RE.match(email) or len(email) > 120:
        errors["email"] = "Enter a valid email address."
    if not PHONE_RE.match(phone):
        errors["phone"] = "Enter a valid phone number (7 to 15 digits)."
    err = validate_password(form.get("password", ""), form.get("confirm_password", ""))
    if err:
        errors["password"] = err
    return name, email, phone


def email_taken(email):
    return get_db().execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone() is not None


def seller_profile(user_id):
    return get_db().execute("SELECT * FROM seller_profiles WHERE user_id=?", (user_id,)).fetchone()


def approved_seller_required(view):
    """Seller routes that need an approved, non-suspended seller (backend-enforced)."""
    @functools.wraps(view)
    @login_required("seller")
    def wrapped(*args, **kwargs):
        prof = seller_profile(g.user["id"])
        if prof is None or prof["verification_status"] != "approved":
            flash("Your seller account must be approved before you can use this feature.", "error")
            return redirect(url_for("sellers.dashboard"))
        g.seller = prof
        return view(*args, **kwargs)
    return wrapped
