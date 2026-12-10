import json
import os
import re

from flask import (Blueprint, current_app, flash, g, redirect, render_template,
                   request, send_file, session, url_for)
from werkzeug.security import generate_password_hash

from app.auth.utils import (PHONE_RE, REG_NO_RE, email_taken, login_required,
                            seller_profile, validate_common)
from app.db import get_db
from app.ratelimit import rate_limit
from services import gst_ownership
from services import gstin as gstin_mod
from services.file_utils import UploadError, store_file, validate_upload
from services.notifications import notify, notify_admins
from services.seller_verification import (CATEGORY_LABEL, _doc_path,
                                          is_action_required,
                                          start_verification,
                                          summarize_doc_issues)

bp = Blueprint("sellers", __name__, url_prefix="/seller")

BUSINESS_TYPES = ["Sole proprietorship", "Partnership", "LLP", "Private limited company",
                  "Registered retailer", "Manufacturer", "Other"]
DOC_SLOTS = [
    ("business_registration", "Business Registration Document", "Certificate of registration"),
    ("identity", "Owner Identity Document", "Owner's government photo ID"),
    ("supporting", "Supporting Business Document", "Tax certificate, licence or bank statement"),
]
ROLES = [("owner", "Owner, proprietor, partner or director"), ("authorized_representative", "Authorised representative"),
         ("employee", "Employee managing the store")]
EXTRA_SLOTS = [("gst_certificate", "GST certificate", "GST Registration Certificate — required if you enter a GSTIN"),
               ("authorization", "Authorisation letter", "Required if you are not the owner: a letter from the owner naming you")]
STATUS_STEPS = [("pending", "Submitted"), ("processing", "Processing"), ("review_required", "Review"),
                ("decision", "Decision")]


def can_resubmit(profile):
    """True when the seller needs to edit details or re-upload documents to resolve a mismatch/rejection."""
    return is_action_required(profile)


def _validate_business(f, errors):
    business = f.get("business_name", "").strip()
    address = f.get("address", "").strip()
    btype = f.get("business_type", "")
    reg_no = f.get("registration_number", "").strip()
    if len(business) < 2 or len(business) > 120:
        errors["business_name"] = "Enter your business name."
    if len(address) < 10 or len(address) > 300:
        errors["address"] = "Enter the full business address (street, city, state, PIN)."
    if btype not in BUSINESS_TYPES:
        errors["business_type"] = "Select a business type."
    if not REG_NO_RE.match(reg_no):
        errors["registration_number"] = "Use 5 to 30 letters, numbers, hyphens or slashes."
    return business, address, btype, reg_no


def _validate_gst(f, errors):
    """GSTIN is optional (only GST-registered businesses have one). Anything typed must be 15 letters and digits;
    whether it is a real, matching GSTIN is checked afterwards by the GST engine and shown to the administrator."""
    gstin = gstin_mod.normalize(f.get("gstin"))
    role = f.get("seller_role", "")
    if gstin and not re.fullmatch(r"[0-9A-Z]{15}", gstin):
        errors["gstin"] = "A GSTIN has exactly 15 letters and digits, with no spaces or dashes. Leave it blank if you are not GST-registered."
    if role not in {k for k, _ in ROLES}:
        errors["seller_role"] = "Choose your role in the business."
    return gstin, role


def _collect_extras(errors, gstin, role, have=()):
    """GST certificate (when a GSTIN is given) and authorisation letter (when the seller is not the owner)."""
    max_bytes = current_app.config["MAX_UPLOAD_BYTES"]
    needed = {"gst_certificate": bool(gstin), "authorization": role in ("authorized_representative", "employee")}
    out = {}
    for key, label, _hint in EXTRA_SLOTS:
        fs = request.files.get(key)
        has_file = fs is not None and bool(fs.filename)
        if not has_file and not (needed[key] and key not in have):
            continue
        try:
            out[key] = validate_upload(fs, max_bytes, label)
        except UploadError as exc:
            errors[key] = str(exc)
            current_app.logger.warning("Rejected seller upload (%s): %s", key, exc)
    return out


def _collect_uploads(errors, required):
    max_bytes = current_app.config["MAX_UPLOAD_BYTES"]
    uploads = {}
    for key, label, _hint in DOC_SLOTS:
        fs = request.files.get(key)
        if not required and (fs is None or not fs.filename):
            continue
        try:
            uploads[key] = validate_upload(fs, max_bytes, label)
        except UploadError as exc:
            errors[key] = str(exc)
            current_app.logger.warning("Rejected seller upload (%s): %s", key, exc)
    return uploads


def _save_documents(db, pid, uploads, attempt):
    folder = os.path.join(current_app.config["UPLOAD_FOLDER"], "seller_documents", str(pid))
    for key, (data, ext, original) in uploads.items():
        stored, digest = store_file(data, ext, folder)
        db.execute("""INSERT INTO seller_documents (seller_id,category,stored_path,original_name,file_hash,attempt)
                      VALUES (?,?,?,?,?,?)""", (pid, key, os.path.join(str(pid), stored), original, digest, attempt))


@bp.route("/register", methods=["GET", "POST"])
@rate_limit(10, 3600, scope="post_only")
def register():
    if g.user:
        flash("You are already signed in.", "error")
        return redirect(url_for("main.home"))
    errors = {}
    if request.method == "POST":
        f = request.form
        name, email, phone = validate_common(f, errors)
        business, address, btype, reg_no = _validate_business(f, errors)
        gstin, role = _validate_gst(f, errors)
        if "email" not in errors and email_taken(email):
            errors["email"] = "An account with this email already exists."
        uploads = _collect_uploads(errors, required=True)
        uploads.update(_collect_extras(errors, gstin, role))

        if not errors:
            db = get_db()
            uid = db.execute(
                "INSERT INTO users (name,email,phone,password_hash,role) VALUES (?,?,?,?,'seller')",
                (name, email, phone, generate_password_hash(f["password"]))).lastrowid
            pid = db.execute(
                """INSERT INTO seller_profiles (user_id,business_name,address,registration_number,business_details,gstin,seller_role)
                   VALUES (?,?,?,?,?,?,?)""", (uid, business, address, reg_no, btype, gstin or None, role)).lastrowid
            _save_documents(db, pid, uploads, 1)
            notify(db, uid, "We received your documents. Verification has started.", url_for("sellers.dashboard"))
            notify_admins(db, f"New seller application: {business}.", f"/admin/sellers/{pid}")
            db.commit()
            session.clear()
            session["user_id"] = uid
            session["role"] = "seller"
            start_verification(current_app._get_current_object(), pid, "submission", uid)
            flash("Application submitted. Your documents are being checked.", "success")
            return redirect(url_for("sellers.dashboard"))
        flash("Please fix the highlighted fields. Re-select your documents before submitting again.", "error")
    return render_template("sellers/register.html", errors=errors, values=request.form,
                           business_types=BUSINESS_TYPES, slots=DOC_SLOTS, roles=ROLES, extra_slots=EXTRA_SLOTS)


def _dashboard_data(db, profile):
    runs = db.execute("SELECT * FROM verification_runs WHERE seller_id=? ORDER BY id DESC", (profile["id"],)).fetchall()
    latest = next((r for r in runs if r["status"] == "completed"), None)
    report = json.loads(latest["report"]) if latest and latest["report"] else None
    current = db.execute("SELECT * FROM seller_documents WHERE seller_id=? AND is_current=1 ORDER BY id",
                         (profile["id"],)).fetchall()
    previous = db.execute("SELECT * FROM seller_documents WHERE seller_id=? AND is_current=0 ORDER BY id DESC",
                          (profile["id"],)).fetchall()
    return runs, report, current, previous


@bp.route("/")
@login_required("seller")
def dashboard():
    db = get_db()
    profile = seller_profile(g.user["id"])
    runs, report, current, previous = _dashboard_data(db, profile)
    stats = db.execute("SELECT COUNT(*), COALESCE(SUM(stock),0) FROM products WHERE seller_id=?",
                       (profile["id"],)).fetchone()
    orders = db.execute("""SELECT
        SUM(CASE WHEN status IN ('placed','confirmed','packing') THEN 1 ELSE 0 END) AS to_pack,
        SUM(CASE WHEN status IN ('packing_completed','ready_for_delivery','delivered') THEN 1 ELSE 0 END) AS packed
        FROM orders WHERE seller_id=?""", (profile["id"],)).fetchone()
    open_reports = db.execute("""SELECT COUNT(*) FROM mismatch_reports r JOIN orders o ON o.id=r.order_id
                                 WHERE o.seller_id=? AND r.status IN ('submitted','under_review')""",
                              (profile["id"],)).fetchone()[0]
    status = profile["verification_status"]
    gst_report, _ = gst_ownership.latest_report(db, profile["id"])
    action_required = can_resubmit(profile)
    doc_issues = summarize_doc_issues(profile, current, report, gst_report)
    mismatched_docs = [info for info in doc_issues.values() if info["status"] in ("action_required", "review")]
    all_labels = {k: l for k, l, _ in DOC_SLOTS + EXTRA_SLOTS}
    step = {"pending": 0, "processing": 1, "review_required": 2}.get(status, 3)
    return render_template("sellers/dashboard.html", profile=profile, runs=runs, report=report,
                           docs=current, previous=previous, labels=all_labels,
                           doc_issues=doc_issues, mismatched_docs=mismatched_docs,
                           action_required=action_required,
                           product_count=stats[0], stock_total=stats[1], to_pack=orders["to_pack"] or 0,
                           packed=orders["packed"] or 0, open_reports=open_reports, steps=STATUS_STEPS, step=step,
                           can_resubmit=action_required, gst_report=gst_report, role_labels=dict(ROLES),
                           refresh=(status in ("processing",) or (status == "pending" and any(r["status"] == "running" for r in runs))))


@bp.route("/documents/<int:doc_id>")
@login_required("seller")
def document(doc_id):
    """Let the authenticated seller preview their own uploaded documents only."""
    profile = seller_profile(g.user["id"])
    doc = get_db().execute(
        "SELECT * FROM seller_documents WHERE id=? AND seller_id=?",
        (doc_id, profile["id"]),
    ).fetchone()
    path = _doc_path(doc["stored_path"]) if doc else None
    if not path or not os.path.isfile(path):
        return ("Not found", 404)
    return send_file(path, as_attachment=False, download_name=doc["original_name"] or os.path.basename(path))


@bp.route("/resubmit", methods=["GET", "POST"])
@login_required("seller")
def resubmit():
    db = get_db()
    profile = seller_profile(g.user["id"])
    if not can_resubmit(profile):
        flash("Resubmission is only available when action is required or corrections were requested.", "error")
        return redirect(url_for("sellers.dashboard"))
    runs, report, current, previous = _dashboard_data(db, profile)
    gst_report, _ = gst_ownership.latest_report(db, profile["id"])
    doc_issues = summarize_doc_issues(profile, current, report, gst_report)
    focus_doc = request.args.get("doc", "")
    mode = request.args.get("mode", "")
    errors = {}
    values = request.form if request.method == "POST" else {
        "name": g.user["name"], "phone": g.user["phone"] or "",
        "business_name": profile["business_name"], "address": profile["address"],
        "business_type": profile["business_details"], "registration_number": profile["registration_number"],
        "gstin": profile["gstin"] or "", "seller_role": profile["seller_role"] or ""}
    current_docs = {d["category"]: d for d in current}
    have = set(current_docs.keys())
    if request.method == "POST":
        owner_name = request.form["name"].strip() if "name" in request.form else g.user["name"]
        owner_phone = request.form["phone"].strip() if "phone" in request.form else (g.user["phone"] or "")
        if "name" in request.form and (len(owner_name) < 2 or len(owner_name) > 80):
            errors["name"] = "Enter your full name (2 to 80 characters)."
        if "phone" in request.form and owner_phone and not PHONE_RE.match(owner_phone):
            errors["phone"] = "Enter a valid phone number (7 to 15 digits)."
        business, address, btype, reg_no = _validate_business(request.form, errors)
        gstin, role = _validate_gst(request.form, errors)
        uploads = _collect_uploads(errors, required=False)
        uploads.update(_collect_extras(errors, gstin, role, have))
        submit_action = request.form.get("submit_action", "resubmit")
        if not errors:
            if uploads:
                attempt = db.execute("SELECT COALESCE(MAX(attempt),1)+1 FROM seller_documents WHERE seller_id=?",
                                     (profile["id"],)).fetchone()[0]
                for key in uploads:
                    db.execute("UPDATE seller_documents SET is_current=0 WHERE seller_id=? AND category=? AND is_current=1",
                               (profile["id"], key))
                _save_documents(db, profile["id"], uploads, attempt)
            if owner_name != g.user["name"] or owner_phone != (g.user["phone"] or ""):
                db.execute("UPDATE users SET name=?, phone=? WHERE id=?", (owner_name, owner_phone or None, g.user["id"]))
            if submit_action == "save_only":
                db.execute("""UPDATE seller_profiles SET business_name=?, address=?, registration_number=?,
                              business_details=?, gstin=?, seller_role=? WHERE id=?""",
                           (business, address, reg_no, btype, gstin or None, role, profile["id"]))
                db.commit()
                flash("Your changes have been saved. Review your documents and click Resubmit for Verification when ready.", "success")
                return redirect(url_for("sellers.resubmit", doc=focus_doc) if focus_doc else url_for("sellers.resubmit"))
            db.execute("""UPDATE seller_profiles SET business_name=?, address=?, registration_number=?,
                          business_details=?, gstin=?, seller_role=?, gst_status=NULL,
                          verification_status='pending', verification_outcome=NULL,
                          ai_risk_level=NULL, match_percent=NULL, admin_decision=NULL WHERE id=?""",
                       (business, address, reg_no, btype, gstin or None, role, profile["id"]))
            notify(db, g.user["id"], "We received your updated application. Verification has started.",
                   url_for("sellers.dashboard"))
            notify_admins(db, f"{business} resubmitted its application.", f"/admin/sellers/{profile['id']}")
            db.commit()
            start_verification(current_app._get_current_object(), profile["id"], "resubmission", g.user["id"])
            flash("Resubmitted. Your documents are being checked again.", "success")
            return redirect(url_for("sellers.dashboard"))
        flash("Please fix the highlighted fields.", "error")
    return render_template("sellers/resubmit.html", errors=errors, values=values, profile=profile,
                           business_types=BUSINESS_TYPES, slots=DOC_SLOTS, roles=ROLES, extra_slots=EXTRA_SLOTS,
                           have=have, current_docs=current_docs, previous=previous, doc_issues=doc_issues,
                           focus_doc=focus_doc, mode=mode, gst_report=gst_report)


# Products and orders live in their own modules but share this blueprint.
from app.sellers import orders, products  # noqa: E402,F401
