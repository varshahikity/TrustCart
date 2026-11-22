import secrets
import string
import uuid

from flask import (Blueprint, abort, current_app, flash, g, redirect, render_template, request,
                   session, url_for)

from app.auth.utils import PHONE_RE, login_required
from app.db import get_db
from app.ratelimit import rate_limit
from services import order_workflow as wf
from services.notifications import notify
from services.order_workflow import WorkflowError

bp = Blueprint("orders", __name__)

VISIBLE_SQL = """p.status='active' AND p.stock>0 AND s.verification_status='approved' AND su.status='active'"""


class OrderError(ValueError):
    pass


def cart_rows(db, user_id):
    return db.execute(
        f"""SELECT c.id AS cart_id, c.quantity, p.id AS product_id, p.name, p.price, p.stock, p.status AS pstatus,
                   p.image_path, p.category, p.seller_id, s.business_name, s.verification_status, su.status AS ustatus
            FROM cart_items c JOIN products p ON p.id=c.product_id
            JOIN seller_profiles s ON s.id=p.seller_id JOIN users su ON su.id=s.user_id
            WHERE c.user_id=? ORDER BY c.id""", (user_id,)).fetchall()


def line_problem(r):
    if r["pstatus"] != "active" or r["verification_status"] != "approved" or r["ustatus"] != "active":
        return "No longer available"
    if r["stock"] < r["quantity"]:
        return f"Only {r['stock']} left in stock" if r["stock"] else "Out of stock"
    return None


def _public_id(db):
    from datetime import date
    while True:
        pid = f"TC-{date.today():%Y%m%d}-" + "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(6))
        if not db.execute("SELECT 1 FROM orders WHERE public_id=?", (pid,)).fetchone():
            return pid


def place_orders(db, user, delivery):
    """Turn the cart into one order per seller in a single transaction. Stock is reduced atomically."""
    db.execute("BEGIN IMMEDIATE")
    try:
        rows = cart_rows(db, user["id"])
        if not rows:
            raise OrderError("Your cart is empty.")
        for r in rows:
            problem = line_problem(r)
            if problem:
                raise OrderError(f"{r['name']}: {problem}. Update your cart and try again.")
        group = uuid.uuid4().hex[:10]
        by_seller = {}
        for r in rows:
            by_seller.setdefault(r["seller_id"], []).append(r)
        created = []
        for sid, lines in by_seller.items():
            total = round(sum(l["price"] * l["quantity"] for l in lines), 2)
            public_id = _public_id(db)
            oid = db.execute(
                """INSERT INTO orders (public_id,checkout_group,customer_id,seller_id,total_amount,delivery_name,
                   delivery_phone,delivery_address,payment_method) VALUES (?,?,?,?,?,?,?,?,'cod')""",
                (public_id, group, user["id"], sid, total, *delivery)).lastrowid
            for l in lines:
                cur = db.execute("UPDATE products SET stock=stock-? WHERE id=? AND stock>=? AND status='active'",
                                 (l["quantity"], l["product_id"], l["quantity"]))
                if cur.rowcount != 1:
                    raise OrderError(f"{l['name']} just sold out. Update your cart and try again.")
                db.execute("""INSERT INTO order_items (order_id,product_id,product_name,unit_price,quantity,subtotal)
                              VALUES (?,?,?,?,?,?)""",
                           (oid, l["product_id"], l["name"], l["price"], l["quantity"],
                            round(l["price"] * l["quantity"], 2)))
            db.execute("INSERT INTO order_status_history (order_id,from_status,to_status,changed_by,note) VALUES (?,?,?,?,?)",
                       (oid, None, "placed", user["id"], "Order placed"))
            seller_user = db.execute("SELECT user_id FROM seller_profiles WHERE id=?", (sid,)).fetchone()["user_id"]
            notify(db, seller_user, f"New order {public_id} is waiting for you.", f"/seller/orders/{public_id}")
            created.append(public_id)
        db.execute("DELETE FROM cart_items WHERE user_id=?", (user["id"],))
        db.commit()
        return created
    except Exception:
        db.rollback()
        raise


# ------------------------------------------------------------------ cart
@bp.route("/cart")
@login_required("customer")
def cart():
    db = get_db()
    rows = cart_rows(db, g.user["id"])
    lines = [dict(r, problem=line_problem(r), subtotal=round(r["price"] * r["quantity"], 2)) for r in rows]
    total = round(sum(l["subtotal"] for l in lines), 2)
    return render_template("orders/cart.html", lines=lines, total=total,
                           blocked=any(l["problem"] for l in lines), max_qty=current_app.config["MAX_LINE_QTY"])


@bp.route("/cart/add", methods=["POST"])
@login_required("customer")
def cart_add():
    db = get_db()
    pid = request.form.get("product_id", type=int)
    qty = request.form.get("quantity", 1, type=int)
    p = db.execute(f"""SELECT p.* FROM products p JOIN seller_profiles s ON s.id=p.seller_id
                       JOIN users su ON su.id=s.user_id WHERE p.id=? AND {VISIBLE_SQL}""", (pid,)).fetchone()
    if p is None:
        flash("That product is not available.", "error")
        return redirect(url_for("products.catalogue"))
    cap = min(current_app.config["MAX_LINE_QTY"], p["stock"])
    existing = db.execute("SELECT quantity FROM cart_items WHERE user_id=? AND product_id=?", (g.user["id"], pid)).fetchone()
    new_qty = max(1, min((qty or 1) + (existing["quantity"] if existing else 0), cap))
    db.execute("""INSERT INTO cart_items (user_id,product_id,quantity) VALUES (?,?,?)
                  ON CONFLICT(user_id,product_id) DO UPDATE SET quantity=excluded.quantity""",
               (g.user["id"], pid, new_qty))
    db.commit()
    if request.form.get("buy_now"):
        return redirect(url_for("orders.checkout"))
    flash(f"Added {p['name']} to your cart" + (f" (limited to {cap})." if new_qty == cap else "."), "success")
    return redirect(request.form.get("next") if (request.form.get("next") or "").startswith("/") and not (request.form.get("next") or "").startswith("//") else url_for("orders.cart"))


@bp.route("/cart/update", methods=["POST"])
@login_required("customer")
def cart_update():
    db = get_db()
    cart_id = request.form.get("cart_id", type=int)
    qty = request.form.get("quantity", type=int)
    row = db.execute("""SELECT c.id, p.stock FROM cart_items c JOIN products p ON p.id=c.product_id
                        WHERE c.id=? AND c.user_id=?""", (cart_id, g.user["id"])).fetchone()
    if row is None:
        abort(404)
    if not qty or qty < 1:
        db.execute("DELETE FROM cart_items WHERE id=?", (cart_id,))
    else:
        db.execute("UPDATE cart_items SET quantity=? WHERE id=?",
                   (min(qty, current_app.config["MAX_LINE_QTY"], max(row["stock"], 1)), cart_id))
    db.commit()
    return redirect(url_for("orders.cart"))


@bp.route("/cart/remove", methods=["POST"])
@login_required("customer")
def cart_remove():
    db = get_db()
    db.execute("DELETE FROM cart_items WHERE id=? AND user_id=?", (request.form.get("cart_id", type=int), g.user["id"]))
    db.commit()
    flash("Item removed.", "success")
    return redirect(url_for("orders.cart"))


# -------------------------------------------------------------- checkout
@bp.route("/checkout", methods=["GET", "POST"])
@login_required("customer")
@rate_limit(20, 60, scope="post_only")
def checkout():
    db = get_db()
    rows = cart_rows(db, g.user["id"])
    errors, values = {}, request.form
    if request.method == "POST":
        sent, expected = request.form.get("checkout_token", ""), session.pop("checkout_token", None)
        if not expected or sent != expected:
            flash("This checkout was already submitted or has expired. Check My Orders before trying again.", "error")
            return redirect(url_for("orders.orders"))
        name = request.form.get("delivery_name", "").strip()
        phone = request.form.get("delivery_phone", "").strip()
        address = request.form.get("delivery_address", "").strip()
        if len(name) < 2: errors["delivery_name"] = "Enter the receiver's name."
        if not PHONE_RE.match(phone): errors["delivery_phone"] = "Enter a valid phone number."
        if len(address) < 10: errors["delivery_address"] = "Enter the full delivery address."
        if not errors:
            try:
                ids = place_orders(db, g.user, (name, phone, address))
            except OrderError as exc:
                flash(str(exc), "error")
                return redirect(url_for("orders.cart"))
            flash("Order placed (cash on delivery, demo). Reference: " + ", ".join(ids), "success")
            return redirect(url_for("orders.order_detail", public_id=ids[0]) if len(ids) == 1 else url_for("orders.orders"))
        session["checkout_token"] = request.form.get("checkout_token")  # keep the form usable
    if not rows:
        flash("Your cart is empty.", "error")
        return redirect(url_for("products.catalogue"))
    lines = [dict(r, problem=line_problem(r), subtotal=round(r["price"] * r["quantity"], 2)) for r in rows]
    if any(l["problem"] for l in lines):
        flash("Some items in your cart are no longer available. Review them first.", "error")
        return redirect(url_for("orders.cart"))
    if request.method == "GET":
        values = {"delivery_name": g.user["name"], "delivery_phone": g.user["phone"] or ""}
    token = session.get("checkout_token") or uuid.uuid4().hex
    session["checkout_token"] = token
    return render_template("orders/checkout.html", lines=lines, total=round(sum(l["subtotal"] for l in lines), 2),
                           errors=errors, values=values, token=token,
                           sellers=len({l["seller_id"] for l in lines}))


# ----------------------------------------------------------------- orders
@bp.route("/orders")
@login_required("customer")
def orders():
    rows = get_db().execute("""SELECT o.*, s.business_name,
                (SELECT COUNT(*) FROM order_items i WHERE i.order_id=o.id) AS lines
                FROM orders o JOIN seller_profiles s ON s.id=o.seller_id
                WHERE o.customer_id=? ORDER BY o.id DESC""", (g.user["id"],)).fetchall()
    return render_template("orders/list.html", rows=rows, labels=wf.STATUS_LABEL)


def _mine(public_id):
    o = get_db().execute("""SELECT o.*, s.business_name, s.verification_status, s.id AS sid FROM orders o
                            JOIN seller_profiles s ON s.id=o.seller_id WHERE o.public_id=? AND o.customer_id=?""",
                         (public_id, g.user["id"])).fetchone()
    if o is None:
        abort(404)  # another customer's order looks the same as a missing one
    return o


@bp.route("/orders/<public_id>")
@login_required("customer")
def order_detail(public_id):
    db = get_db()
    o = _mine(public_id)
    items = db.execute("SELECT * FROM order_items WHERE order_id=? ORDER BY id", (o["id"],)).fetchall()
    history = db.execute("SELECT * FROM order_status_history WHERE order_id=? ORDER BY id", (o["id"],)).fetchall()
    reports = db.execute("SELECT * FROM mismatch_reports WHERE order_id=? AND customer_id=? ORDER BY id DESC",
                         (o["id"], g.user["id"])).fetchall()
    return render_template("orders/detail.html", o=o, items=items, history=history, reports=reports,
                           labels=wf.STATUS_LABEL, can_cancel=o["status"] in wf.CUSTOMER_CANCEL_FROM,
                           can_report=o["status"] in ("packing_completed", "ready_for_delivery", "delivered"))


@bp.route("/orders/<public_id>/cancel", methods=["POST"])
@login_required("customer")
def order_cancel(public_id):
    o = _mine(public_id)
    try:
        wf.cancel_order(get_db(), o["id"], g.user["id"], wf.CUSTOMER_CANCEL_FROM, "customer_id=?",
                        g.user["id"], "Cancelled by customer")
        flash("Order cancelled.", "success")
    except WorkflowError as exc:
        flash(str(exc), "error")
    return redirect(url_for("orders.order_detail", public_id=public_id))
