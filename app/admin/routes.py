import json
import os

from flask import (Blueprint, abort, current_app, flash, g, redirect, render_template,
                   request, send_file, session, url_for)
from werkzeug.security import check_password_hash

from app.auth.utils import login_required
from app.db import get_db
from app.ratelimit import rate_limit
from services import gst_ownership, gst_provider
from services import order_workflow as wf
from services.notifications import notify
from services.seller_verification import (CATEGORY_LABEL, start_verification,
                                          summarize_doc_issues)
from app.verification.routes import CATEGORY_LABEL as REPORT_CAT, ISSUE_LABEL, REPORT_STATUS_LABEL

bp = Blueprint("admin", __name__, url_prefix="/admin")

STATUS_FILTERS = ["action_required", "pending", "processing", "review_required", "corrections_requested", "approved", "rejected", "suspended"]
# action -> (allowed current statuses, new status, reason always required)
ACTIONS = {
    "approve":     ({"pending", "review_required", "rejected", "corrections_requested"}, "approved", False),
    "reject":      ({"pending", "review_required", "corrections_requested"}, "rejected", True),
    "corrections": ({"pending", "review_required", "rejected"}, "corrections_requested", True),
    "suspend":     ({"approved"}, "suspended", True),
    "reactivate":  ({"suspended"}, "approved", False),
}
GST_RECORD_STATUSES = ["Active", "Cancelled", "Suspended", "Provisional", "Inactive"]
RERUN_FROM = {"pending", "processing", "review_required"}
SELLER_MESSAGES = {
    "approve": "Congratulations, your seller account was approved. You can now list products.",
    "reject": "Your seller application was rejected.",
    "corrections": "The administrator asked for corrections to your application.",
    "suspend": "Your seller account was suspended.",
    "reactivate": "Your seller account was reactivated.",
}


def audit(action, target_type, target_id, meta=None):
    get_db().execute(
        "INSERT INTO admin_audit_logs (admin_id,action,target_type,target_id,metadata) VALUES (?,?,?,?,?)",
        (g.user["id"], action, target_type, target_id, json.dumps(meta) if meta else None))


@bp.route("/login", methods=["GET", "POST"])
@rate_limit(10, 300, scope="post_only")
def login():
    if g.user and g.user["role"] == "admin":
        return redirect(url_for("admin.dashboard"))
    username_val = ""
    if request.method == "POST":
        raw_identifier = (request.form.get("username") or request.form.get("email") or "").strip()
        username_val = raw_identifier
        identifier = raw_identifier.lower()
        password = request.form.get("password", "")
        db = get_db()
        row = db.execute("SELECT * FROM users WHERE email=? AND role='admin'", (identifier,)).fetchone()
        if row is None and identifier and "@" not in identifier:
            matches = db.execute(
                "SELECT * FROM users WHERE LOWER(name)=? AND role='admin' AND status='active' ORDER BY id DESC",
                (identifier,),
            ).fetchall()
            for candidate in matches:
                if check_password_hash(candidate["password_hash"], password):
                    row = candidate
                    break
        if row is None or row["status"] != "active" or not check_password_hash(row["password_hash"], password):
            flash("Incorrect email or password.", "error")
        else:
            session.clear()
            session["user_id"] = row["id"]
            session["role"] = "admin"
            return redirect(url_for("admin.dashboard"))
    return render_template("admin/login.html", username=username_val)


# ---------------------------------------------------------------- dashboard
@bp.route("/")
@login_required("admin")
def dashboard():
    db = get_db()
    one = lambda sql: db.execute(sql).fetchone()[0]
    stats = {
        "sellers": one("SELECT COUNT(*) FROM seller_profiles"),
        "pending": one("SELECT COUNT(*) FROM seller_profiles WHERE verification_status IN ('pending','processing','review_required')"),
        "approved": one("SELECT COUNT(*) FROM seller_profiles WHERE verification_status='approved'"),
        "rejected": one("SELECT COUNT(*) FROM seller_profiles WHERE verification_status='rejected'"),
        "corrections": one("SELECT COUNT(*) FROM seller_profiles WHERE verification_status='corrections_requested'"),
        "action_required": one("""SELECT COUNT(*) FROM seller_profiles WHERE verification_status='corrections_requested'
                                  OR (verification_status='rejected' AND admin_decision='auto_reject')
                                  OR (verification_status='review_required' AND (
                                      verification_outcome IN ('mismatch_detected','expired_document','incomplete_documents','processing_failed')
                                      OR gst_status IN ('identity_mismatch','invalid_gstin','registration_inactive','gstin_in_use')))"""),
        "failures": one("""SELECT COUNT(*) FROM seller_profiles s WHERE s.verification_outcome='processing_failed'
                           OR (SELECT r.status FROM verification_runs r WHERE r.seller_id=s.id ORDER BY r.id DESC LIMIT 1)='failed'"""),
        "products": one("SELECT COUNT(*) FROM products"),
        "orders": one("SELECT COUNT(*) FROM orders"),
        "awaiting": one("SELECT COUNT(*) FROM orders WHERE status IN ('placed','confirmed','packing')"),
        "packed": one("SELECT COUNT(*) FROM orders WHERE status IN ('packing_completed','ready_for_delivery','delivered')"),
        "reports": one("SELECT COUNT(*) FROM mismatch_reports"),
        "open_reports": one("SELECT COUNT(*) FROM mismatch_reports WHERE status IN ('submitted','under_review')"),
        "qr_issues": one("SELECT COUNT(*) FROM qr_issue_reports"),
        "open_qr_issues": one("SELECT COUNT(*) FROM qr_issue_reports WHERE status IN ('submitted','under_review')"),
        "customers": one("SELECT COUNT(*) FROM users WHERE role='customer'"),
        "gst_issues": one("SELECT COUNT(*) FROM seller_profiles WHERE gst_status IN ('identity_mismatch','invalid_gstin','registration_inactive','gstin_in_use')"),
        "gst_pending": one("SELECT COUNT(*) FROM seller_profiles WHERE gst_status IN ('verification_pending','authority_needed')"),
        "auto_approved": one("SELECT COUNT(*) FROM seller_profiles WHERE admin_decision='auto_approve'"),
        "auto_rejected": one("SELECT COUNT(*) FROM seller_profiles WHERE admin_decision='auto_reject'"),
    }
    queue = db.execute(
        """SELECT s.id, s.business_name, s.created_at, s.verification_status, s.verification_outcome, s.match_percent, u.name
           FROM seller_profiles s JOIN users u ON u.id=s.user_id
           WHERE s.verification_status IN ('pending','processing','review_required')
           ORDER BY s.created_at LIMIT 6""").fetchall()
    reports = db.execute("""SELECT r.id, r.category, r.status, r.created_at, o.public_id FROM mismatch_reports r
                            JOIN orders o ON o.id=r.order_id WHERE r.status IN ('submitted','under_review')
                            ORDER BY r.id DESC LIMIT 5""").fetchall()
    return render_template("admin/dashboard.html", stats=stats, queue=queue, reports=reports, rcat=REPORT_CAT)


# ----------------------------------------------------- seller verification
@bp.route("/sellers")
@login_required("admin")
def sellers():
    status = request.args.get("status", "")
    q = request.args.get("q", "").strip()
    where, params = [], []
    if status == "action_required":
        where.append("""(s.verification_status='corrections_requested'
                         OR (s.verification_status='rejected' AND s.admin_decision='auto_reject')
                         OR (s.verification_status='review_required' AND (
                             s.verification_outcome IN ('mismatch_detected','expired_document','incomplete_documents','processing_failed')
                             OR s.gst_status IN ('identity_mismatch','invalid_gstin','registration_inactive','gstin_in_use'))))""")
    elif status in STATUS_FILTERS:
        where.append("s.verification_status=?"); params.append(status)
    if q:
        where.append("(s.business_name LIKE ? OR u.name LIKE ? OR u.email LIKE ?)")
        params += [f"%{q}%"] * 3
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    rows = get_db().execute(
        f"""SELECT s.id, s.business_name, s.business_details, s.verification_status, s.verification_outcome, s.match_percent, s.admin_decision, s.gst_status,
                   s.created_at, u.name, u.email,
                   (SELECT COUNT(*) FROM seller_documents d WHERE d.seller_id=s.id AND d.is_current=1) AS docs
            FROM seller_profiles s JOIN users u ON u.id=s.user_id {clause} ORDER BY s.created_at DESC""", params).fetchall()
    return render_template("admin/sellers.html", rows=rows, status=status, q=q, filters=STATUS_FILTERS)


@bp.route("/sellers/<int:pid>")
@login_required("admin")
def seller_review(pid):
    db = get_db()
    seller = db.execute("""SELECT s.*, u.name, u.email, u.phone FROM seller_profiles s
                           JOIN users u ON u.id=s.user_id WHERE s.id=?""", (pid,)).fetchone()
    if seller is None:
        abort(404)
    docs = db.execute("SELECT * FROM seller_documents WHERE seller_id=? ORDER BY is_current DESC, id", (pid,)).fetchall()
    runs = db.execute("SELECT id,attempt,trigger,status,outcome,risk_level,error,started_at,finished_at FROM verification_runs "
                      "WHERE seller_id=? ORDER BY id DESC", (pid,)).fetchall()
    latest = db.execute("SELECT * FROM verification_runs WHERE seller_id=? AND status='completed' ORDER BY id DESC LIMIT 1",
                        (pid,)).fetchone()
    report = json.loads(latest["report"]) if latest else None
    duplicates = {}
    for d in docs:
        others = db.execute("""SELECT DISTINCT s.business_name FROM seller_documents x JOIN seller_profiles s ON s.id=x.seller_id
                               WHERE x.file_hash=? AND x.seller_id<>?""", (d["file_hash"], pid)).fetchall()
        if others:
            duplicates[d["id"]] = [o["business_name"] for o in others]
    history = db.execute("""SELECT a.action, a.created_at, a.metadata, u.name FROM admin_audit_logs a
                            JOIN users u ON u.id=a.admin_id WHERE a.target_type='seller' AND a.target_id=?
                            ORDER BY a.id DESC LIMIT 20""", (pid,)).fetchall()
    history = [dict(h, meta=json.loads(h["metadata"]) if h["metadata"] else {}) for h in history]
    st = seller["verification_status"]
    allowed = [a for a, (frm, _t, _r) in ACTIONS.items() if st in frm]
    gst_report, gst_row = gst_ownership.latest_report(db, pid)
    doc_issues = summarize_doc_issues(seller, [d for d in docs if d["is_current"]], report, gst_report)
    gst_records = db.execute("""SELECT r.*, u.name AS entered_by_name FROM gst_official_records r LEFT JOIN users u ON u.id=r.entered_by
                                WHERE r.seller_id=? ORDER BY r.id DESC LIMIT 10""", (pid,)).fetchall()
    return render_template("admin/seller_review.html", seller=seller, docs=docs, runs=runs, report=report,
                           doc_issues=doc_issues,
                           gst_report=gst_report, gst_history=gst_ownership.history(db, pid), gst_records=gst_records,
                           gst_api=gst_provider.configured(current_app.config), gst_portal=current_app.config["GST_PORTAL_URL"],
                           gst_statuses=GST_RECORD_STATUSES,
                           role_labels={"owner": "Owner, proprietor, partner or director", "authorized_representative": "Authorised representative", "employee": "Employee managing the store"},
                           duplicates=duplicates, history=history, allowed=allowed, can_rerun=st in RERUN_FROM,
                           labels=CATEGORY_LABEL, latest=latest)


@bp.route("/sellers/<int:pid>/decision", methods=["POST"])
@login_required("admin")
def seller_decision(pid):
    db = get_db()
    seller = db.execute("SELECT * FROM seller_profiles WHERE id=?", (pid,)).fetchone()
    if seller is None:
        abort(404)
    action = request.form.get("action", "")
    reason = request.form.get("reason", "").strip()
    if action not in ACTIONS:
        abort(400)
    allowed_from, new_status, needs_reason = ACTIONS[action]
    # An approval that goes against an uncertain automated result needs a written justification.
    if action == "approve" and seller["verification_outcome"] != "matched":
        needs_reason = True
    if seller["verification_status"] not in allowed_from:
        flash("That action is not available for this seller's current status.", "error")
    elif needs_reason and len(reason) < 5:
        flash("Please give a reason (at least 5 characters)."
              + (" Approving despite a non-matching automated result needs a justification." if action == "approve" else ""), "error")
    else:
        db.execute("""UPDATE seller_profiles SET verification_status=?, admin_decision=?, decision_reason=?,
                      reviewed_at=datetime('now') WHERE id=?""", (new_status, action, reason or None, pid))
        audit(f"seller_{action}", "seller", pid, {"from": seller["verification_status"], "to": new_status,
                                                  "reason": reason, "automated_outcome": seller["verification_outcome"]})
        notify(db, seller["user_id"], SELLER_MESSAGES[action] + (f" Note: {reason}" if reason else ""), "/seller/")
        db.commit()
        flash(f"Seller marked as {new_status.replace('_', ' ')}.", "success")
    return redirect(url_for("admin.seller_review", pid=pid))


@bp.route("/sellers/<int:pid>/rerun", methods=["POST"])
@login_required("admin")
def seller_rerun(pid):
    db = get_db()
    seller = db.execute("SELECT * FROM seller_profiles WHERE id=?", (pid,)).fetchone()
    if seller is None:
        abort(404)
    if seller["verification_status"] not in RERUN_FROM:
        flash("Verification can only be re-run while an application is still being reviewed.", "error")
    else:
        run_id = start_verification(current_app._get_current_object(), pid, "admin_rerun", g.user["id"])
        if run_id is None:
            flash("A verification is already running for this seller (or no documents are on file).", "error")
        else:
            audit("seller_rerun_verification", "seller", pid, {"run_id": run_id})
            db.commit()
            flash("Verification restarted. Refresh this page in a few seconds.", "success")
    return redirect(url_for("admin.seller_review", pid=pid))


# ----------------------------------------------------- GST official record
def _gst_seller(pid):
    seller = get_db().execute("SELECT * FROM seller_profiles WHERE id=?", (pid,)).fetchone()
    if seller is None:
        abort(404)
    return seller


@bp.route("/sellers/<int:pid>/gst/official", methods=["POST"])
@login_required("admin")
def gst_official(pid):
    """The administrator enters what the official GST taxpayer search shows for this seller's GSTIN."""
    db = get_db()
    seller = _gst_seller(pid)
    f = request.form
    gstin = seller["gstin"]
    legal, trade = f.get("legal_name", "").strip(), f.get("trade_name", "").strip()
    status = f.get("status", "")
    url = f.get("source_url", "").strip() or current_app.config["GST_PORTAL_URL"]
    if not gstin:
        flash("This seller did not give a GSTIN, so there is nothing to record.", "error")
    elif not (legal or trade):
        flash("Enter at least the legal name or the trade name shown on the official record.", "error")
    elif status not in GST_RECORD_STATUSES:
        flash("Choose the registration status shown on the official record.", "error")
    elif not url.startswith("https://"):
        flash("The source link must start with https://", "error")
    else:
        rid = gst_ownership.save_official_record(db, pid, {
            "gstin": gstin, "legal_name": legal, "trade_name": trade, "constitution": f.get("constitution", "").strip(),
            "principal_address": f.get("principal_address", "").strip(), "state": f.get("state", "").strip(),
            "status": status, "registration_date": f.get("registration_date", "").strip(),
            "source_name": "Official GST taxpayer search (entered by administrator)", "source_url": url,
            "note": f.get("note", "").strip()[:500]}, "admin_entry", g.user["id"])
        report = gst_ownership.run_check(db, pid, "official_record", g.user["id"])
        audit("gst_official_record_entered", "seller", pid, {"record_id": rid, "result": report["ownership_status"]})
        db.commit()
        flash("Official record saved and the GST checks were run again: " +
              gst_ownership.STATUS_LABELS[report["ownership_status"]] + ".", "success")
    return redirect(url_for("admin.seller_review", pid=pid) + "#gst")


@bp.route("/sellers/<int:pid>/gst/lookup", methods=["POST"])
@login_required("admin")
def gst_lookup(pid):
    """Ask the configured GST API (if any). A failure is recorded as 'pending', never as evidence against the seller."""
    db = get_db()
    seller = _gst_seller(pid)
    if not seller["gstin"]:
        flash("This seller did not give a GSTIN.", "error")
        return redirect(url_for("admin.seller_review", pid=pid) + "#gst")
    rec, err = gst_provider.lookup(current_app.config, seller["gstin"])
    if rec:
        rid = gst_ownership.save_official_record(db, pid, rec, "api", g.user["id"])
        report = gst_ownership.run_check(db, pid, "api_lookup", g.user["id"])
        audit("gst_api_lookup", "seller", pid, {"record_id": rid, "result": report["ownership_status"]})
        db.commit()
        flash("Official record fetched and the GST checks were run again: " + gst_ownership.STATUS_LABELS[report["ownership_status"]] + ".", "success")
    else:
        report = gst_ownership.run_check(db, pid, "api_lookup", g.user["id"], lookup_error=err)
        audit("gst_api_lookup_failed", "seller", pid, {"error": err})
        db.commit()
        flash(f"Lookup did not succeed: {err} The seller is not marked as fake. Try again later or enter the record by hand.", "error")
    return redirect(url_for("admin.seller_review", pid=pid) + "#gst")


@bp.route("/sellers/<int:pid>/gst/recheck", methods=["POST"])
@login_required("admin")
def gst_recheck(pid):
    db = get_db()
    _gst_seller(pid)
    report = gst_ownership.run_check(db, pid, "recheck", g.user["id"])
    audit("gst_recheck", "seller", pid, {"result": report["ownership_status"]})
    db.commit()
    flash("GST checks run again: " + gst_ownership.STATUS_LABELS[report["ownership_status"]] + ".", "success")
    return redirect(url_for("admin.seller_review", pid=pid) + "#gst")


@bp.route("/documents/<int:doc_id>")
@login_required("admin")
def document(doc_id):
    """Seller documents are private: only administrators may open them."""
    d = get_db().execute("SELECT * FROM seller_documents WHERE id=?", (doc_id,)).fetchone()
    if d is None:
        abort(404)
    base = os.path.realpath(os.path.join(current_app.config["UPLOAD_FOLDER"], "seller_documents"))
    path = os.path.realpath(os.path.join(base, d["stored_path"]))
    if not path.startswith(base + os.sep) or not os.path.isfile(path):
        abort(404)
    return send_file(path, as_attachment=False)


# ------------------------------------------------------------------ products
@bp.route("/products")
@login_required("admin")
def products():
    q = request.args.get("q", "").strip()
    cat = request.args.get("category", "")
    status = request.args.get("status", "")
    seller = request.args.get("seller", type=int)
    where, params = [], []
    if q: where.append("p.name LIKE ?"); params.append(f"%{q}%")
    if cat: where.append("p.category=?"); params.append(cat)
    if status in ("active", "inactive"): where.append("p.status=?"); params.append(status)
    if seller: where.append("p.seller_id=?"); params.append(seller)
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    db = get_db()
    rows = db.execute(f"""SELECT p.*, s.business_name, s.verification_status FROM products p
                          JOIN seller_profiles s ON s.id=p.seller_id {clause} ORDER BY p.id DESC""", params).fetchall()
    cats = [r[0] for r in db.execute("SELECT name FROM categories ORDER BY name")]
    sellers = db.execute("SELECT id, business_name FROM seller_profiles ORDER BY business_name").fetchall()
    return render_template("admin/products.html", rows=rows, cats=cats, sellers=sellers,
                           f={"q": q, "category": cat, "status": status, "seller": seller})


@bp.route("/products/<int:product_id>/toggle", methods=["POST"])
@login_required("admin")
def product_toggle(product_id):
    db = get_db()
    p = db.execute("SELECT id,status FROM products WHERE id=?", (product_id,)).fetchone()
    if p is None:
        abort(404)
    new = "inactive" if p["status"] == "active" else "active"
    db.execute("UPDATE products SET status=?, updated_at=datetime('now') WHERE id=?", (new, product_id))
    audit(f"product_{new}", "product", product_id)
    db.commit()
    flash(f"Product is now {new}.", "success")
    return redirect(request.referrer or url_for("admin.products"))


# -------------------------------------------------------------------- orders
@bp.route("/orders")
@login_required("admin")
def orders():
    status = request.args.get("status", "")
    q = request.args.get("q", "").strip()
    where, params = [], []
    if status in wf.STATUS_LABEL: where.append("o.status=?"); params.append(status)
    if q: where.append("(o.public_id LIKE ? OR s.business_name LIKE ?)"); params += [f"%{q}%"] * 2
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    rows = get_db().execute(f"""SELECT o.*, s.business_name, u.name AS customer,
               (SELECT active FROM order_verification_tokens t WHERE t.order_id=o.id) AS qr_active,
               (SELECT COUNT(*) FROM order_verification_tokens t WHERE t.order_id=o.id) AS has_qr
               FROM orders o JOIN seller_profiles s ON s.id=o.seller_id JOIN users u ON u.id=o.customer_id
               {clause} ORDER BY o.id DESC""", params).fetchall()
    return render_template("admin/orders.html", rows=rows, status=status, q=q, labels=wf.STATUS_LABEL)


@bp.route("/orders/<public_id>")
@login_required("admin")
def order_detail(public_id):
    db = get_db()
    o = db.execute("""SELECT o.*, s.business_name, u.name AS customer, u.email AS customer_email FROM orders o
                      JOIN seller_profiles s ON s.id=o.seller_id JOIN users u ON u.id=o.customer_id
                      WHERE o.public_id=?""", (public_id,)).fetchone()
    if o is None:
        abort(404)
    items = db.execute("SELECT * FROM order_items WHERE order_id=?", (o["id"],)).fetchall()
    history = db.execute("""SELECT h.*, u.name FROM order_status_history h LEFT JOIN users u ON u.id=h.changed_by
                            WHERE h.order_id=? ORDER BY h.id""", (o["id"],)).fetchall()
    token = db.execute("SELECT * FROM order_verification_tokens WHERE order_id=?", (o["id"],)).fetchone()
    events = db.execute("""SELECT e.*, u.name FROM verification_events e LEFT JOIN users u ON u.id=e.actor_user_id
                           WHERE e.order_id=? ORDER BY e.id DESC LIMIT 50""", (o["id"],)).fetchall()
    reports = db.execute("SELECT * FROM mismatch_reports WHERE order_id=? ORDER BY id DESC", (o["id"],)).fetchall()
    return render_template("admin/order_detail.html", o=o, items=items, history=history, token=token, events=events,
                           reports=reports, labels=wf.STATUS_LABEL, rcat=REPORT_CAT, rst=REPORT_STATUS_LABEL)


@bp.route("/orders/<public_id>/revoke-qr", methods=["POST"])
@login_required("admin")
def revoke_qr(public_id):
    db = get_db()
    o = db.execute("SELECT id FROM orders WHERE public_id=?", (public_id,)).fetchone()
    if o is None:
        abort(404)
    reason = request.form.get("reason", "").strip()
    if len(reason) < 5:
        flash("Please give a reason for revoking the QR code.", "error")
    elif wf.revoke_token(db, o["id"], g.user["id"], reason):
        audit("qr_revoked", "order", o["id"], {"reason": reason})
        db.commit()
        flash("QR code revoked. Scans will now show the order as cancelled or revoked.", "success")
    else:
        flash("There is no active QR code on this order.", "error")
    return redirect(url_for("admin.order_detail", public_id=public_id))


@bp.route("/events")
@login_required("admin")
def events():
    kind = request.args.get("type", "")
    where, params = "", []
    if kind:
        where, params = "WHERE e.event_type=?", [kind]
    rows = get_db().execute(f"""SELECT e.*, o.public_id, u.name FROM verification_events e
                                LEFT JOIN orders o ON o.id=e.order_id LEFT JOIN users u ON u.id=e.actor_user_id
                                {where} ORDER BY e.id DESC LIMIT 300""", params).fetchall()
    kinds = [r[0] for r in get_db().execute("SELECT DISTINCT event_type FROM verification_events ORDER BY 1")]
    return render_template("admin/events.html", rows=rows, kinds=kinds, kind=kind)


# ------------------------------------------------------------------- reports
@bp.route("/reports")
@login_required("admin")
def reports():
    status = request.args.get("status", "")
    where, params = "", []
    if status in REPORT_STATUS_LABEL:
        where, params = "WHERE r.status=?", [status]
    rows = get_db().execute(f"""SELECT r.*, o.public_id, u.name AS customer, s.business_name FROM mismatch_reports r
                                JOIN orders o ON o.id=r.order_id JOIN users u ON u.id=r.customer_id
                                JOIN seller_profiles s ON s.id=o.seller_id {where} ORDER BY r.id DESC""", params).fetchall()
    return render_template("admin/reports.html", rows=rows, status=status, rcat=REPORT_CAT, rst=REPORT_STATUS_LABEL)


@bp.route("/reports/<int:report_id>")
@login_required("admin")
def report_detail(report_id):
    db = get_db()
    r = db.execute("""SELECT r.*, o.public_id, o.status AS order_status, u.name AS customer, s.business_name, s.id AS sid
                      FROM mismatch_reports r JOIN orders o ON o.id=r.order_id JOIN users u ON u.id=r.customer_id
                      JOIN seller_profiles s ON s.id=o.seller_id WHERE r.id=?""", (report_id,)).fetchone()
    if r is None:
        abort(404)
    ev = db.execute("SELECT * FROM report_evidence WHERE report_id=?", (report_id,)).fetchall()
    items = db.execute("SELECT product_name, quantity FROM order_items WHERE order_id=?", (r["order_id"],)).fetchall()
    return render_template("admin/report_detail.html", r=r, ev=ev, items=items, rcat=REPORT_CAT, rst=REPORT_STATUS_LABEL)


@bp.route("/reports/<int:report_id>/update", methods=["POST"])
@login_required("admin")
def report_update(report_id):
    db = get_db()
    r = db.execute("SELECT r.*, o.public_id FROM mismatch_reports r JOIN orders o ON o.id=r.order_id WHERE r.id=?",
                   (report_id,)).fetchone()
    if r is None:
        abort(404)
    new = request.form.get("status", "")
    notes = request.form.get("resolution_notes", "").strip()
    if new not in REPORT_STATUS_LABEL or new == "submitted":
        abort(400)
    if new in ("resolved", "dismissed") and len(notes) < 5:
        flash("Please record the investigation result before resolving or dismissing a report.", "error")
    else:
        db.execute("""UPDATE mismatch_reports SET status=?, resolution_notes=COALESCE(NULLIF(?,''),resolution_notes),
                      reviewed_by=?, updated_at=datetime('now') WHERE id=?""", (new, notes, g.user["id"], report_id))
        audit(f"report_{new}", "report", report_id, {"notes": notes})
        notify(db, r["customer_id"], f"Your report MR-{report_id:05d} is now: {REPORT_STATUS_LABEL[new]}.",
               f"/reports/{report_id}")
        db.commit()
        flash(f"Report marked as {REPORT_STATUS_LABEL[new].lower()}.", "success")
    return redirect(url_for("admin.report_detail", report_id=report_id))


# -------------------------------------------------------- QR problem reports
@bp.route("/qr-issues")
@login_required("admin")
def qr_issues():
    status = request.args.get("status", "")
    where, params = "", []
    if status in REPORT_STATUS_LABEL:
        where, params = "WHERE i.status=?", [status]
    rows = get_db().execute(f"""SELECT i.*, u.name AS customer, o.public_id FROM qr_issue_reports i
                                JOIN users u ON u.id=i.customer_id LEFT JOIN orders o ON o.id=i.order_id
                                {where} ORDER BY i.id DESC""", params).fetchall()
    return render_template("admin/qr_issues.html", rows=rows, status=status, itypes=ISSUE_LABEL, rst=REPORT_STATUS_LABEL)


@bp.route("/qr-issues/<int:issue_id>")
@login_required("admin")
def qr_issue_detail(issue_id):
    r = get_db().execute("""SELECT i.*, u.name AS customer, u.email AS customer_email, o.public_id
                            FROM qr_issue_reports i JOIN users u ON u.id=i.customer_id
                            LEFT JOIN orders o ON o.id=i.order_id WHERE i.id=?""", (issue_id,)).fetchone()
    if r is None:
        abort(404)
    return render_template("admin/qr_issue_detail.html", r=r, itypes=ISSUE_LABEL, rst=REPORT_STATUS_LABEL)


@bp.route("/qr-issues/<int:issue_id>/update", methods=["POST"])
@login_required("admin")
def qr_issue_update(issue_id):
    db = get_db()
    r = db.execute("SELECT * FROM qr_issue_reports WHERE id=?", (issue_id,)).fetchone()
    if r is None:
        abort(404)
    new = request.form.get("status", "")
    notes = request.form.get("resolution_notes", "").strip()
    if new not in REPORT_STATUS_LABEL or new == "submitted":
        abort(400)
    if new in ("resolved", "dismissed") and len(notes) < 5:
        flash("Please record what you found before resolving or dismissing a report.", "error")
    else:
        db.execute("""UPDATE qr_issue_reports SET status=?, resolution_notes=COALESCE(NULLIF(?,''),resolution_notes),
                      reviewed_by=?, updated_at=datetime('now') WHERE id=?""", (new, notes, g.user["id"], issue_id))
        audit(f"qr_issue_{new}", "qr_issue", issue_id, {"notes": notes})
        notify(db, r["customer_id"], f"Your QR problem report QI-{issue_id:05d} is now: {REPORT_STATUS_LABEL[new]}.",
               f"/qr-issues/{issue_id}")
        db.commit()
        flash(f"Report marked as {REPORT_STATUS_LABEL[new].lower()}.", "success")
    return redirect(url_for("admin.qr_issue_detail", issue_id=issue_id))


@bp.route("/audit")
@login_required("admin")
def audit_log():
    rows = get_db().execute("""SELECT a.*, u.name FROM admin_audit_logs a JOIN users u ON u.id=a.admin_id
                               ORDER BY a.id DESC LIMIT 300""").fetchall()
    return render_template("admin/audit.html", rows=rows)
