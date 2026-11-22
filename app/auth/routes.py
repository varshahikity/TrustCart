import click
from flask import (Blueprint, flash, g, redirect, render_template, request,
                   session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

from app.auth.utils import (email_taken, home_endpoint, safe_next,
                            validate_common, validate_password)
from app.db import get_db
from app.ratelimit import rate_limit

bp = Blueprint("auth", __name__)

_GENERIC_FAIL = "Incorrect email or password."


@bp.route("/login", methods=["GET", "POST"])
@rate_limit(15, 300, scope="post_only")
def login():
    if g.user:
        return redirect(url_for(home_endpoint(g.user["role"])))
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        row = get_db().execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        # Admins sign in only through /admin/login.
        if row is None or row["role"] == "admin" or not check_password_hash(row["password_hash"], password):
            flash(_GENERIC_FAIL, "error")
        elif row["status"] != "active":
            flash("This account is suspended. Please contact support.", "error")
        else:
            session.clear()
            session["user_id"] = row["id"]
            return redirect(safe_next(request.args.get("next")) or url_for(home_endpoint(row["role"])))
    return render_template("auth/login.html", email=request.form.get("email", ""))


@bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("You have been signed out.", "success")
    return redirect(url_for("main.home"))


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
            flash("Welcome! Your customer account is ready.", "success")
            return redirect(url_for("customers.dashboard"))
    return render_template("auth/register.html", errors=errors, values=values)


# ---- CLI: create the first administrator (never through a public form) ----
@click.command("create-admin")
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
