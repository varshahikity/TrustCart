from flask import Blueprint, g, render_template

from app.auth.utils import login_required
from app.db import get_db
from services import order_workflow as wf

bp = Blueprint("customers", __name__, url_prefix="/account")


@bp.route("/")
@login_required("customer")
def dashboard():
    db = get_db()
    uid = g.user["id"]
    recent = db.execute("""SELECT o.*, s.business_name FROM orders o JOIN seller_profiles s ON s.id=o.seller_id
                           WHERE o.customer_id=? ORDER BY o.id DESC LIMIT 5""", (uid,)).fetchall()
    counts = {r["status"]: r["n"] for r in db.execute(
        "SELECT status, COUNT(*) AS n FROM orders WHERE customer_id=? GROUP BY status", (uid,))}
    reports = db.execute("""SELECT r.*, o.public_id FROM mismatch_reports r JOIN orders o ON o.id=r.order_id
                            WHERE r.customer_id=? ORDER BY r.id DESC LIMIT 3""", (uid,)).fetchall()
    cart_n = db.execute("SELECT COALESCE(SUM(quantity),0) FROM cart_items WHERE user_id=?", (uid,)).fetchone()[0]
    featured = db.execute(
        """SELECT p.*, s.business_name FROM products p JOIN seller_profiles s ON s.id=p.seller_id
           WHERE p.status='active' AND p.stock>0 AND s.verification_status='approved'
           ORDER BY p.id DESC LIMIT 4""").fetchall()
    return render_template("customers/dashboard.html", recent=recent, counts=counts, reports=reports,
                           cart_n=cart_n, featured=featured, labels=wf.STATUS_LABEL,
                           total=sum(counts.values()))
