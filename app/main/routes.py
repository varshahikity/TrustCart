from flask import Blueprint, abort, g, redirect, render_template, url_for

from app.auth.utils import login_required
from app.db import get_db

bp = Blueprint("main", __name__)


def _category_counts(db):
    return db.execute(
        """SELECT c.name, c.slug, c.description,
                  (SELECT COUNT(*) FROM products p JOIN seller_profiles s ON s.id=p.seller_id
                   WHERE p.category=c.name AND p.status='active' AND p.stock>0
                         AND s.verification_status='approved') AS n
           FROM categories c ORDER BY c.name"""
    ).fetchall()


@bp.route("/")
def home():
    db = get_db()
    featured = db.execute(
        """SELECT p.*, s.business_name FROM products p
           JOIN seller_profiles s ON s.id = p.seller_id
           WHERE p.status='active' AND p.stock > 0 AND s.verification_status='approved'
           ORDER BY p.created_at DESC, p.id DESC LIMIT 4"""
    ).fetchall()
    return render_template("main/home.html", featured=featured, categories=_category_counts(db))


@bp.route("/categories")
def categories():
    return render_template("main/categories.html", categories=_category_counts(get_db()))


@bp.route("/about")
def about():
    return render_template("main/about.html")


@bp.route("/how-it-works")
def how_it_works():
    return render_template("main/how_it_works.html")


@bp.route("/contact")
def contact():
    return render_template("main/contact.html")


@bp.route("/sellers/<int:seller_id>")
def seller_info(seller_id):
    """Public seller page: shows verification status only, never documents."""
    db = get_db()
    seller = db.execute(
        """SELECT s.id, s.business_name, s.verification_status, s.reviewed_at, s.created_at
           FROM seller_profiles s JOIN users u ON u.id = s.user_id
           WHERE s.id = ? AND u.status = 'active'""", (seller_id,)).fetchone()
    if seller is None:
        abort(404)
    products = db.execute(
        "SELECT p.*, s.business_name FROM products p JOIN seller_profiles s ON s.id=p.seller_id "
        "WHERE p.seller_id=? AND p.status='active' AND p.stock>0 ORDER BY p.id DESC",
        (seller_id,)).fetchall()
    if seller["verification_status"] != "approved":
        products = []
    return render_template("main/seller_info.html", seller=seller, products=products)


@bp.route("/notifications")
@login_required()
def notifications():
    db = get_db()
    rows = db.execute("SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 100", (g.user["id"],)).fetchall()
    unread = [r["id"] for r in rows if not r["is_read"]]
    if unread:
        db.execute("UPDATE notifications SET is_read=1 WHERE user_id=? AND is_read=0", (g.user["id"],))
        db.commit()
    return render_template("notifications/list.html", rows=rows, unread=set(unread))
