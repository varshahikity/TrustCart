import os
import re

import click
from flask import (Blueprint, current_app, flash, g, redirect, render_template,
                   request, session, url_for)
from flask.cli import with_appcontext
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash

from app.auth.utils import (email_taken, home_endpoint, safe_next,
                            validate_common, validate_password)
from app.db import get_db
from app.ratelimit import rate_limit

bp = Blueprint("auth", __name__)

_GENERIC_FAIL = "Incorrect email or password."
_RESET_SALT = "trustcart-password-reset"
_RESET_MAX_AGE = 900  # 15 minutes


def _reset_serializer():
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt=_RESET_SALT)


def _digits(value):
    return re.sub(r"\D", "", value or "")


def _handle_login(expected_role=None):
    if g.user:
        return redirect(url_for(home_endpoint(g.user["role"])))

    card_errors = {}
    customer_email = ""
    seller_email = ""
    submitted_role = (expected_role or "").strip().lower()

    if request.method == "POST":
        login_role = (expected_role or request.form.get("login_role", "")).strip().lower()
        submitted_role = login_role
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if login_role == "customer":
            customer_email = request.form.get("email", "").strip()
        elif login_role == "seller":
            seller_email = request.form.get("email", "").strip()

        err = None
        if login_role not in ("", "customer", "seller"):
            err = _GENERIC_FAIL
        else:
            row = get_db().execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
            # Admins sign in only through /admin/login.
            if row is None or row["role"] == "admin" or not check_password_hash(row["password_hash"], password):
                err = _GENERIC_FAIL
            elif login_role and row["role"] != login_role:
                other = "Seller Login" if row["role"] == "seller" else "Customer Login"
                err = f"This account is registered as a {row['role']}. Please sign in using the {other} card."
            elif row["status"] != "active":
                err = "This account is suspended. Please contact support."
            else:
                session.clear()
                session["user_id"] = row["id"]
                session["role"] = row["role"]
                return redirect(safe_next(request.args.get("next")) or url_for(home_endpoint(row["role"])))

        if login_role in ("customer", "seller"):
            card_errors[login_role] = err
        else:
            flash(err, "error")

    return render_template(
        "auth/login.html",
        email=request.form.get("email", "") if not submitted_role else "",
        customer_email=customer_email,
        seller_email=seller_email,
        card_errors=card_errors,
        active_role=submitted_role,
    )


@bp.route("/login", methods=["GET", "POST"])
@rate_limit(15, 300, scope="post_only")
def login():
    return _handle_login()


@bp.route("/login/customer", methods=["GET", "POST"])
@rate_limit(15, 300, scope="post_only")
def customer_login():
    return _handle_login("customer")


@bp.route("/login/seller", methods=["GET", "POST"])
@rate_limit(15, 300, scope="post_only")
def seller_login():
    return _handle_login("seller")


@bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("You have been signed out.", "success")
    return redirect(url_for("main.home"))


@bp.route("/forgot-password", methods=["GET", "POST"])
@rate_limit(10, 300, scope="post_only")
def forgot_password():
    if g.user:
        return redirect(url_for(home_endpoint(g.user["role"])))

    role = (request.values.get("role") or "customer").strip().lower()
    if role not in ("customer", "seller"):
        role = "customer"

    error = None
    email_val = ""
    phone_val = ""

    if request.method == "POST":
        email_val = request.form.get("email", "").strip()
        phone_val = request.form.get("phone", "").strip()
        email = email_val.lower()
        digits = _digits(phone_val)
        row = get_db().execute(
            "SELECT id, role, status, phone, password_hash FROM users WHERE email = ? AND role = ?",
            (email, role),
        ).fetchone()

        if (
            row is None
            or row["status"] != "active"
            or not digits
            or _digits(row["phone"]) != digits
        ):
            error = f"We could not verify a {role} account with that email and registered phone number."
        else:
            token = _reset_serializer().dumps({"uid": row["id"], "fp": row["password_hash"][-16:]})
            return redirect(url_for("auth.reset_password", token=token))

    return render_template(
        "auth/forgot_password.html",
        role=role,
        email=email_val,
        phone=phone_val,
        error=error,
    )


@bp.route("/reset-password/<token>", methods=["GET", "POST"])
@rate_limit(10, 300, scope="post_only")
def reset_password(token):
    if g.user:
        return redirect(url_for(home_endpoint(g.user["role"])))

    try:
        payload = _reset_serializer().loads(token, max_age=_RESET_MAX_AGE)
    except (BadSignature, SignatureExpired):
        flash("That password reset link is invalid or has expired. Please try again.", "error")
        return redirect(url_for("auth.forgot_password"))

    db = get_db()
    row = db.execute(
        "SELECT id, role, status, email, password_hash FROM users WHERE id = ?",
        (payload.get("uid"),),
    ).fetchone()

    if (
        row is None
        or row["role"] not in ("customer", "seller")
        or row["status"] != "active"
        or row["password_hash"][-16:] != payload.get("fp")
    ):
        flash("That password reset link is no longer valid. Please request a new one.", "error")
        return redirect(url_for("auth.forgot_password"))

    error = None
    if request.method == "POST":
        pw = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")
        error = validate_password(pw, confirm)
        if not error:
            db.execute("UPDATE users SET password_hash = ? WHERE id = ?", (generate_password_hash(pw), row["id"]))
            db.commit()
            flash("Your password has been updated. Please sign in.", "success")
            return redirect(url_for("auth.login"))

    return render_template("auth/reset_password.html", role=row["role"], email=row["email"], error=error)


@bp.route("/register", methods=["GET", "POST"])
@rate_limit(15, 3600, scope="post_only")
def register():
    if g.user:
        return redirect(url_for(home_endpoint(g.user["role"])))
    errors, values = {}, request.form
    if request.method == "POST":
        name, email, phone = validate_common(request.form, errors)
        if "email" not in errors and email_taken(email):
            errors["email"] = "An account with this email already exists."
        if not errors:
            db = get_db()
            uid = db.execute(
                "INSERT INTO users (name,email,phone,password_hash,role) VALUES (?,?,?,?,'customer')",
                (name, email, phone, generate_password_hash(request.form["password"]))).lastrowid
            db.commit()
            session.clear()
            session["user_id"] = uid
            session["role"] = "customer"
            flash("Welcome! Your customer account is ready.", "success")
            return redirect(url_for("customers.dashboard"))
    return render_template("auth/register.html", errors=errors, values=values)


# ---- CLI: create the first administrator (never through a public form) ----
@click.command("create-admin")
@with_appcontext
@click.option("--name", prompt=True)
@click.option("--email", prompt=True)
@click.password_option()
def create_admin_command(name, email, password):
    """Create an administrator account."""
    email = email.strip().lower()
    err = validate_password(password)
    if err:
        raise click.ClickException(err)
    db = get_db()
    if email_taken(email):
        raise click.ClickException("That email already exists.")
    db.execute("INSERT INTO users (name,email,password_hash,role) VALUES (?,?,?,'admin')",
               (name.strip(), email, generate_password_hash(password)))
    db.commit()
    click.echo(f"Administrator {email} created. Sign in at /admin/login")


@click.command("bootstrap-admin")
@with_appcontext
def bootstrap_admin_command():
    """Idempotently create an administrator from ADMIN_EMAIL / ADMIN_PASSWORD env vars."""
    email = os.environ.get("ADMIN_EMAIL", "").strip().lower()
    password = os.environ.get("ADMIN_PASSWORD", "")
    name = os.environ.get("ADMIN_NAME", "TrustCart Admin").strip() or "TrustCart Admin"
    if not email or not password:
        click.echo("ADMIN_EMAIL or ADMIN_PASSWORD not set; skipping admin bootstrap.")
        return
    err = validate_password(password)
    if err:
        raise click.ClickException(err)
    db = get_db()
    if email_taken(email):
        click.echo(f"Administrator {email} already exists; skipping.")
        return
    db.execute("INSERT INTO users (name,email,password_hash,role) VALUES (?,?,?,'admin')",
               (name, email, generate_password_hash(password)))
    db.commit()
    click.echo(f"Administrator {email} created. Sign in at /admin/login")
