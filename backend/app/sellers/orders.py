import os

from flask import (abort, current_app, flash, g, redirect, render_template, request, send_file, url_for)

from app.auth.utils import approved_seller_required
from app.db import get_db
from app.sellers.routes import bp
from services import order_workflow as wf
from services.order_workflow import WorkflowError


def _own_order(public_id):
    o = get_db().execute("SELECT o.*, u.name AS customer_name FROM orders o JOIN users u ON u.id=o.customer_id "
                         "WHERE o.public_id=? AND o.seller_id=?", (public_id, g.seller["id"])).fetchone()
    if o is None:
        abort(404)
    return o


@bp.route("/orders")
@approved_seller_required
def orders():
    status = request.args.get("status", "")
    sql = ("SELECT o.*, (SELECT COUNT(*) FROM order_items i WHERE i.order_id=o.id) AS lines FROM orders o "
           "WHERE o.seller_id=?")
    args = [g.seller["id"]]
    if status in wf.STATUS_LABEL:
        sql += " AND o.status=?"; args.append(status)
    rows = get_db().execute(sql + " ORDER BY o.id DESC", args).fetchall()
    return render_template("sellers/orders.html", rows=rows, status=status, labels=wf.STATUS_LABEL)


@bp.route("/orders/<public_id>")
@approved_seller_required
def order_detail(public_id):
    db = get_db()
    o = _own_order(public_id)
    items = db.execute("SELECT * FROM order_items WHERE order_id=? ORDER BY id", (o["id"],)).fetchall()
    history = db.execute("""SELECT h.*, u.name FROM order_status_history h LEFT JOIN users u ON u.id=h.changed_by
                            WHERE h.order_id=? ORDER BY h.id""", (o["id"],)).fetchall()
    token = db.execute("SELECT * FROM order_verification_tokens WHERE order_id=?", (o["id"],)).fetchone()
    reports = db.execute("SELECT * FROM mismatch_reports WHERE order_id=? ORDER BY id DESC", (o["id"],)).fetchall()
    return render_template("sellers/order_detail.html", o=o, items=items, history=history, token=token,
                           reports=reports, labels=wf.STATUS_LABEL, next_status=wf.SELLER_NEXT.get(o["status"]),
                           action_labels=wf.SELLER_ACTION_LABEL,
                           can_cancel=o["status"] in wf.SELLER_CANCEL_FROM,
                           all_packed=all(i["packed"] for i in items))


def _act(public_id, fn, ok_msg):
    o = _own_order(public_id)
    try:
        result = fn(get_db(), o)
        flash(ok_msg(result) if callable(ok_msg) else ok_msg, "success")
    except WorkflowError as exc:
        flash(str(exc), "error")
    return redirect(url_for("sellers.order_detail", public_id=public_id))


@bp.route("/orders/<public_id>/advance", methods=["POST"])
@approved_seller_required
def order_advance(public_id):
    return _act(public_id, lambda db, o: wf.advance(db, o["id"], g.seller["id"], g.user["id"]),
                lambda to: f"Order moved to: {wf.STATUS_LABEL[to]}.")


@bp.route("/orders/<public_id>/tick", methods=["POST"])
@approved_seller_required
def order_tick(public_id):
    def do(db, o):
        wf.tick_item(db, o["id"], request.form.get("item_id", type=int), g.seller["id"],
                     request.form.get("packed") == "1")
    return _act(public_id, do, "Checklist updated.")


@bp.route("/orders/<public_id>/complete-packing", methods=["POST"])
@approved_seller_required
def order_complete_packing(public_id):
    o = _own_order(public_id)
    try:
        created = wf.complete_packing(get_db(), o["id"], g.seller["id"], g.user["id"], current_app.config)
        flash("Packing completed. The package QR code is ready." if created else
              "Packing was already completed. The existing QR code is unchanged.", "success")
        return redirect(url_for("sellers.order_label", public_id=public_id) if created
                        else url_for("sellers.order_detail", public_id=public_id))
    except WorkflowError as exc:
        flash(str(exc), "error")
        return redirect(url_for("sellers.order_detail", public_id=public_id))


@bp.route("/orders/<public_id>/ready", methods=["POST"])
@approved_seller_required
def order_ready(public_id):
    return _act(public_id, lambda db, o: wf.mark_ready(db, o["id"], g.seller["id"], g.user["id"]),
                "Order marked ready for delivery.")


@bp.route("/orders/<public_id>/cancel", methods=["POST"])
@approved_seller_required
def order_cancel(public_id):
    return _act(public_id, lambda db, o: wf.cancel_order(db, o["id"], g.user["id"], wf.SELLER_CANCEL_FROM,
                                                         "seller_id=?", g.seller["id"], "Cancelled by seller"),
                "Order cancelled and stock restored.")


@bp.route("/orders/<public_id>/label")
@approved_seller_required
def order_label(public_id):
    db = get_db()
    o = _own_order(public_id)
    token = db.execute("SELECT * FROM order_verification_tokens WHERE order_id=?", (o["id"],)).fetchone()
    if token is None:
        flash("No QR code exists yet. Complete packing first.", "error")
        return redirect(url_for("sellers.order_detail", public_id=public_id))
    items = db.execute("SELECT product_name, quantity FROM order_items WHERE order_id=?", (o["id"],)).fetchall()
    return render_template("sellers/label.html", o=o, items=items, token=token, seller=g.seller)


@bp.route("/orders/<public_id>/qr.png")
@approved_seller_required
def order_qr(public_id):
    o = _own_order(public_id)
    t = get_db().execute("SELECT qr_path FROM order_verification_tokens WHERE order_id=?", (o["id"],)).fetchone()
    if t is None or not t["qr_path"]:
        abort(404)
    base = os.path.realpath(os.path.join(current_app.config["UPLOAD_FOLDER"], "qr_codes"))
    path = os.path.realpath(os.path.join(base, t["qr_path"]))
    if not path.startswith(base + os.sep) or not os.path.isfile(path):
        abort(404)
    return send_file(path, mimetype="image/png")
