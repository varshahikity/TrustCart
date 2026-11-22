"""Customer-facing QR verification and mismatch reporting."""
import os

from flask import (Blueprint, abort, current_app, flash, g, redirect, render_template, request,
                   send_file, session, url_for)

from app.auth.utils import login_required
from app.db import get_db
from app.ratelimit import rate_limit
from services import order_workflow as wf
from services import qr_service
from services.file_utils import UploadError, store_file, validate_upload
from services.notifications import notify, notify_admins

bp = Blueprint("verification", __name__)

CATEGORIES = [("wrong_product", "Wrong product"), ("incorrect_quantity", "Incorrect quantity"),
              ("seller_details_mismatch", "Seller details do not match"),
              ("package_info_mismatch", "Package information mismatch"),
              ("suspected_counterfeit", "Suspected counterfeit"),
              ("damaged_package", "Damaged or tampered package"), ("other", "Other")]
CATEGORY_LABEL = dict(CATEGORIES)
REPORT_STATUS_LABEL = {"submitted": "Submitted", "under_review": "Under review",
                       "resolved": "Resolved", "dismissed": "Dismissed"}
ISSUE_TYPES = [("no_qr_found", "I could not find a QR code on the package or in my photo"),
               ("qr_unreadable", "The QR code is damaged or will not scan"),
               ("wrong_website", "The QR code opens a different website"),
               ("code_not_recognised", "TrustCart does not recognise this code"),
               ("belongs_to_other", "The code belongs to someone else's order"),
               ("misleading_label", "The label or code looks fake or misleading"),
               ("other", "Something else")]
ISSUE_LABEL = dict(ISSUE_TYPES)
VERIFIABLE = ("packing_completed", "ready_for_delivery", "delivered", "mismatch_reported")
MAX_EVIDENCE = 3


def event(db, order_id, actor, kind, detail=None):
    db.execute("INSERT INTO verification_events (order_id,actor_user_id,event_type,detail) VALUES (?,?,?,?)",
               (order_id, actor, kind, detail))


# ------------------------------------------------------------------ scanning
def scan_problem(kind, message, detail=""):
    """Remember a failed scan so the scanner page can offer 'Report this issue', and log it."""
    db = get_db()
    event(db, None, g.user["id"] if g.user else None, "scan_rejected", message[:120])
    db.commit()
    session["scan_issue"] = {"type": kind, "message": message, "detail": detail[:150]}
    return redirect(url_for("verification.scanner"))


@bp.route("/verify")
def scanner():
    return render_template("verification/scan.html", scan_issue=session.pop("scan_issue", None))


@bp.route("/verify/lookup", methods=["POST"])
@rate_limit(30, 60)
def lookup():
    """Receives the text the browser's camera scanner read from a QR code."""
    text = request.form.get("payload", "")
    token, err = qr_service.parse_payload(text, current_app.config["APP_BASE_URL"])
    if err:
        return scan_problem(qr_service.error_kind(err), err, f"scanned text starts: {text[:40]!r}")
    return redirect(url_for("verification.result", token=token))


@bp.route("/verify/upload", methods=["POST"])
@rate_limit(20, 60)
def upload():
    try:
        data, _ext, _name = validate_upload(request.files.get("image"), current_app.config["MAX_UPLOAD_BYTES"], "QR image")
    except UploadError as exc:
        return scan_problem("qr_unreadable", str(exc).replace("only PDF, JPG or PNG", "only JPG or PNG"))
    if data.startswith(b"%PDF"):
        return scan_problem("qr_unreadable", "QR image: please upload a JPG or PNG picture.")
    text = qr_service.decode_image(data)
    if not text:
        return scan_problem("no_qr_found", "No QR code could be found in that photo. Try a clearer, closer picture, "
                            "or report the problem if the package has no QR code.")
    token, err = qr_service.parse_payload(text, current_app.config["APP_BASE_URL"])
    if err:
        return scan_problem(qr_service.error_kind(err), err, f"scanned text starts: {text[:40]!r}")
    return redirect(url_for("verification.result", token=token))


# ------------------------------------------------------------------ result
def _load(token):
    db = get_db()
    if not qr_service.TOKEN_RE.match(token):
        return None, None
    t = db.execute("SELECT * FROM order_verification_tokens WHERE token_hash=?", (qr_service.hash_token(token),)).fetchone()
    if t is None:
        return None, None
    o = db.execute("""SELECT o.*, s.business_name, s.verification_status, s.id AS sid FROM orders o
                      JOIN seller_profiles s ON s.id=o.seller_id WHERE o.id=?""", (t["order_id"],)).fetchone()
    return t, o


@bp.route("/verify/<token>")
@login_required()
@rate_limit(60, 60)
def result(token):
    db = get_db()
    t, o = _load(token)
    uid = g.user["id"]
    if t is None:
        event(db, None, uid, "scan_unknown", "Unknown or malformed token")
        db.commit()
        return render_template("verification/result.html", state="unknown",
                               issue_detail=f"token starts {token[:8]}... (length {len(token)})"), 404
    role = g.user["role"]
    is_owner = role == "customer" and o["customer_id"] == uid
    seller_view = role == "seller" and o["sid"] == (db.execute("SELECT id FROM seller_profiles WHERE user_id=?", (uid,)).fetchone() or {"id": None})["id"]
    if not (is_owner or seller_view or role == "admin"):
        event(db, o["id"], uid, "scan_wrong_customer", "Signed-in user does not own this order")
        db.commit()
        return render_template("verification/result.html", state="not_yours",
                               issue_detail="signed-in customer does not own this order"), 403
    if not t["active"] or o["status"] == "cancelled":
        event(db, o["id"], uid, "scan_revoked", t["revoked_reason"] or "Order cancelled")
        db.commit()
        return render_template("verification/result.html", state="revoked", o=o, t=t,
                               issue_detail=f"order {o['public_id']} reported as cancelled or revoked")
    if o["status"] not in VERIFIABLE:
        event(db, o["id"], uid, "scan_rejected", "Order not ready for verification")
        db.commit()
        return render_template("verification/result.html", state="not_ready", o=o)
    db.execute("UPDATE order_verification_tokens SET last_verified_at=datetime('now'), verify_count=verify_count+1 WHERE id=?",
               (t["id"],))
    event(db, o["id"], uid, "scan_valid", f"viewed as {role}")
    db.commit()
    items = db.execute("SELECT product_name, quantity FROM order_items WHERE order_id=? ORDER BY id", (o["id"],)).fetchall()
    open_report = db.execute("SELECT id FROM mismatch_reports WHERE order_id=? AND status IN ('submitted','under_review')",
                             (o["id"],)).fetchone()
    return render_template("verification/result.html", state="valid", o=o, t=t, items=items, token=token,
                           is_owner=is_owner, labels=wf.STATUS_LABEL, open_report=open_report,
                           already_confirmed=bool(o["customer_confirmed_at"]),
                           now=db.execute("SELECT datetime('now')").fetchone()[0],
                           can_confirm=is_owner and o["status"] in ("packing_completed", "ready_for_delivery")
                           and not o["customer_confirmed_at"])


@bp.route("/verify/<token>/confirm", methods=["POST"])
@login_required("customer")
@rate_limit(20, 60)
def confirm(token):
    db = get_db()
    t, o = _load(token)
    if t is None or o["customer_id"] != g.user["id"]:
        abort(404)
    if not t["active"] or o["status"] == "cancelled":
        flash("This order was cancelled, so it cannot be confirmed.", "error")
        return redirect(url_for("verification.result", token=token))
    db.execute("BEGIN IMMEDIATE")
    try:
        fresh = db.execute("SELECT * FROM orders WHERE id=?", (o["id"],)).fetchone()
        if fresh["customer_confirmed_at"]:
            db.rollback()
            flash("You already confirmed this order. Nothing was changed.", "success")
            return redirect(url_for("verification.result", token=token))
        if fresh["status"] not in ("packing_completed", "ready_for_delivery"):
            db.rollback()
            flash("This order is not in a state that can be confirmed.", "error")
            return redirect(url_for("verification.result", token=token))
        db.execute("""UPDATE orders SET status='delivered', customer_confirmed_at=datetime('now'),
                      updated_at=datetime('now') WHERE id=?""", (o["id"],))
        db.execute("INSERT INTO order_status_history (order_id,from_status,to_status,changed_by,note) VALUES (?,?,?,?,?)",
                   (o["id"], fresh["status"], "delivered", g.user["id"], "Customer confirmed receipt"))
        event(db, o["id"], g.user["id"], "confirmed", "Customer confirmed the package matches")
        seller_user = db.execute("SELECT user_id FROM seller_profiles WHERE id=?", (o["seller_id"],)).fetchone()["user_id"]
        notify(db, seller_user, f"Customer confirmed receipt of order {o['public_id']}.", f"/seller/orders/{o['public_id']}")
        db.commit()
    except Exception:
        db.rollback()
        raise
    flash("Thank you. Your confirmation has been recorded.", "success")
    return redirect(url_for("verification.result", token=token))


# ------------------------------------------------------------------ reports
@bp.route("/reports/new/<public_id>", methods=["GET", "POST"])
@login_required("customer")
@rate_limit(20, 300, scope="post_only")
def report_new(public_id):
    db = get_db()
    o = db.execute("SELECT o.*, s.business_name FROM orders o JOIN seller_profiles s ON s.id=o.seller_id "
                   "WHERE o.public_id=? AND o.customer_id=?", (public_id, g.user["id"])).fetchone()
    if o is None:
        abort(404)
    if o["status"] not in ("packing_completed", "ready_for_delivery", "delivered", "mismatch_reported"):
        flash("You can report a mismatch once the seller has finished packing the order.", "error")
        return redirect(url_for("orders.order_detail", public_id=public_id))
    existing = db.execute("SELECT id FROM mismatch_reports WHERE order_id=? AND customer_id=? "
                          "AND status IN ('submitted','under_review')", (o["id"], g.user["id"])).fetchone()
    if existing:
        flash("You already have an open report for this order. You can follow it here.", "success")
        return redirect(url_for("verification.report_detail", report_id=existing["id"]))
    errors = {}
    if request.method == "POST":
        cat = request.form.get("category", "")
        desc = request.form.get("description", "").strip()
        if cat not in CATEGORY_LABEL: errors["category"] = "Choose what does not match."
        if len(desc) < 20: errors["description"] = "Please describe the problem in at least 20 characters."
        if len(desc) > 2000: errors["description"] = "Keep the description under 2000 characters."
        files = [f for f in request.files.getlist("evidence") if f and f.filename]
        evidence = []
        if len(files) > MAX_EVIDENCE:
            errors["evidence"] = f"Attach at most {MAX_EVIDENCE} photos."
        else:
            for f in files:
                ext = f.filename.rsplit(".", 1)[-1].lower() if "." in f.filename else ""
                if ext not in ("jpg", "jpeg", "png"):
                    errors["evidence"] = "Evidence must be JPG or PNG photos."; break
                try:
                    evidence.append(validate_upload(f, current_app.config["MAX_UPLOAD_BYTES"], "Evidence photo"))
                except UploadError as exc:
                    errors["evidence"] = str(exc); break
        if not errors:
            db.execute("BEGIN IMMEDIATE")
            try:
                rid = db.execute("INSERT INTO mismatch_reports (order_id,customer_id,category,description) VALUES (?,?,?,?)",
                                 (o["id"], g.user["id"], cat, desc)).lastrowid
                folder = os.path.join(current_app.config["UPLOAD_FOLDER"], "mismatch_evidence", str(rid))
                for data, ext, original in evidence:
                    stored, _ = store_file(data, ext, folder)
                    db.execute("INSERT INTO report_evidence (report_id,stored_path,original_name) VALUES (?,?,?)",
                               (rid, os.path.join(str(rid), stored), original))
                if o["status"] in ("packing_completed", "ready_for_delivery", "delivered"):
                    db.execute("UPDATE orders SET status='mismatch_reported', updated_at=datetime('now') WHERE id=?", (o["id"],))
                    db.execute("INSERT INTO order_status_history (order_id,from_status,to_status,changed_by,note) VALUES (?,?,?,?,?)",
                               (o["id"], o["status"], "mismatch_reported", g.user["id"], f"Report MR-{rid:05d}"))
                event(db, o["id"], g.user["id"], "mismatch_reported", f"MR-{rid:05d}: {CATEGORY_LABEL[cat]}")
                seller_user = db.execute("SELECT user_id FROM seller_profiles WHERE id=?", (o["seller_id"],)).fetchone()["user_id"]
                notify(db, seller_user, f"A customer reported a mismatch on order {o['public_id']} (MR-{rid:05d}).",
                       f"/seller/orders/{o['public_id']}")
                notify_admins(db, f"New mismatch report MR-{rid:05d} on order {o['public_id']}.", f"/admin/reports/{rid}")
                db.commit()
            except Exception:
                db.rollback()
                raise
            flash(f"Report submitted. Your reference is MR-{rid:05d}.", "success")
            return redirect(url_for("verification.report_detail", report_id=rid))
        flash("Please fix the highlighted fields.", "error")
    return render_template("verification/report_new.html", o=o, errors=errors, values=request.form,
                           categories=CATEGORIES, max_files=MAX_EVIDENCE)


@bp.route("/reports")
@login_required("customer")
def reports():
    db = get_db()
    rows = db.execute("""SELECT r.*, o.public_id FROM mismatch_reports r JOIN orders o ON o.id=r.order_id
                         WHERE r.customer_id=? ORDER BY r.id DESC""", (g.user["id"],)).fetchall()
    issues = db.execute("SELECT * FROM qr_issue_reports WHERE customer_id=? ORDER BY id DESC", (g.user["id"],)).fetchall()
    return render_template("verification/reports.html", rows=rows, issues=issues, cat=CATEGORY_LABEL,
                           st=REPORT_STATUS_LABEL, itypes=ISSUE_LABEL)


@bp.route("/reports/<int:report_id>")
@login_required("customer")
def report_detail(report_id):
    db = get_db()
    r = db.execute("""SELECT r.*, o.public_id FROM mismatch_reports r JOIN orders o ON o.id=r.order_id
                      WHERE r.id=? AND r.customer_id=?""", (report_id, g.user["id"])).fetchone()
    if r is None:
        abort(404)
    ev = db.execute("SELECT * FROM report_evidence WHERE report_id=?", (report_id,)).fetchall()
    return render_template("verification/report_detail.html", r=r, ev=ev, cat=CATEGORY_LABEL, st=REPORT_STATUS_LABEL)


@bp.route("/reports/evidence/<int:evidence_id>")
@login_required()
def evidence(evidence_id):
    """Evidence is visible to the reporting customer, the seller of that order, and administrators only."""
    db = get_db()
    e = db.execute("""SELECT e.stored_path, r.customer_id, o.seller_id FROM report_evidence e
                      JOIN mismatch_reports r ON r.id=e.report_id JOIN orders o ON o.id=r.order_id
                      WHERE e.id=?""", (evidence_id,)).fetchone()
    if e is None:
        abort(404)
    role, uid = g.user["role"], g.user["id"]
    seller = db.execute("SELECT id FROM seller_profiles WHERE user_id=?", (uid,)).fetchone() if role == "seller" else None
    if not (role == "admin" or (role == "customer" and e["customer_id"] == uid) or (seller and seller["id"] == e["seller_id"])):
        abort(404)
    base = os.path.realpath(os.path.join(current_app.config["UPLOAD_FOLDER"], "mismatch_evidence"))
    path = os.path.realpath(os.path.join(base, e["stored_path"]))
    if not path.startswith(base + os.sep) or not os.path.isfile(path):
        abort(404)
    return send_file(path)


# ------------------------------------------------------- QR scan problem reports
@bp.route("/verify/report-issue", methods=["GET", "POST"])
@login_required("customer")
@rate_limit(20, 300, scope="post_only")
def issue_new():
    """Report a wrong, missing or misleading QR code (no order needed)."""
    db = get_db()
    errors = {}
    prefill = request.form if request.method == "POST" else {
        "issue_type": request.args.get("issue", ""), "scan_detail": request.args.get("detail", "")[:150]}
    if request.method == "POST":
        kind = request.form.get("issue_type", "")
        desc = request.form.get("description", "").strip()
        ref = request.form.get("order_ref", "").strip()
        detail = request.form.get("scan_detail", "")[:150]
        order = None
        if kind not in ISSUE_LABEL: errors["issue_type"] = "Choose what went wrong."
        if len(desc) < 10: errors["description"] = "Please describe the problem in at least 10 characters."
        if len(desc) > 2000: errors["description"] = "Keep the description under 2000 characters."
        if ref:
            order = db.execute("SELECT id FROM orders WHERE public_id=? AND customer_id=?", (ref, g.user["id"])).fetchone()
            if order is None:
                errors["order_ref"] = "We could not find that order reference on your account."
        photo = None
        fs = request.files.get("photo")
        if fs and fs.filename:
            ext = fs.filename.rsplit(".", 1)[-1].lower() if "." in fs.filename else ""
            if ext not in ("jpg", "jpeg", "png"):
                errors["photo"] = "The photo must be a JPG or PNG."
            else:
                try:
                    photo = validate_upload(fs, current_app.config["MAX_UPLOAD_BYTES"], "Photo")
                except UploadError as exc:
                    errors["photo"] = str(exc)
        if not errors:
            db.execute("BEGIN IMMEDIATE")
            try:
                iid = db.execute("""INSERT INTO qr_issue_reports (customer_id,order_id,issue_type,description,scan_detail)
                                    VALUES (?,?,?,?,?)""", (g.user["id"], order["id"] if order else None, kind, desc, detail or None)).lastrowid
                if photo:
                    stored, _ = store_file(photo[0], photo[1], os.path.join(current_app.config["UPLOAD_FOLDER"],
                                                                            "mismatch_evidence", "qr_issues", str(iid)))
                    db.execute("UPDATE qr_issue_reports SET evidence_path=? WHERE id=?",
                               (os.path.join("qr_issues", str(iid), stored), iid))
                event(db, order["id"] if order else None, g.user["id"], "qr_issue_reported", f"QI-{iid:05d}: {ISSUE_LABEL[kind]}")
                notify_admins(db, f"New QR problem report QI-{iid:05d}: {ISSUE_LABEL[kind]}.", f"/admin/qr-issues/{iid}")
                db.commit()
            except Exception:
                db.rollback()
                raise
            flash(f"Thank you. Your report reference is QI-{iid:05d}.", "success")
            return redirect(url_for("verification.issue_detail", issue_id=iid))
        flash("Please fix the highlighted fields.", "error")
    return render_template("verification/issue_new.html", errors=errors, values=prefill, types=ISSUE_TYPES)


@bp.route("/qr-issues/<int:issue_id>")
@login_required("customer")
def issue_detail(issue_id):
    r = get_db().execute("""SELECT i.*, o.public_id FROM qr_issue_reports i LEFT JOIN orders o ON o.id=i.order_id
                            WHERE i.id=? AND i.customer_id=?""", (issue_id, g.user["id"])).fetchone()
    if r is None:
        abort(404)
    return render_template("verification/issue_detail.html", r=r, types=ISSUE_LABEL, st=REPORT_STATUS_LABEL)


@bp.route("/reports/qr-evidence/<int:issue_id>")
@login_required()
def issue_evidence(issue_id):
    """The photo on a QR problem report is visible to the reporting customer and administrators only."""
    r = get_db().execute("SELECT customer_id, evidence_path FROM qr_issue_reports WHERE id=?", (issue_id,)).fetchone()
    if r is None or not r["evidence_path"] or not (g.user["role"] == "admin" or r["customer_id"] == g.user["id"]):
        abort(404)
    base = os.path.realpath(os.path.join(current_app.config["UPLOAD_FOLDER"], "mismatch_evidence"))
    path = os.path.realpath(os.path.join(base, r["evidence_path"]))
    if not path.startswith(base + os.sep) or not os.path.isfile(path):
        abort(404)
    return send_file(path)
