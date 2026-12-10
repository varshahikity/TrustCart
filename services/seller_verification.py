"""Seller document verification: OCR -> field extraction -> comparison -> structured report.

The result is an aid for the administrator. It never approves a seller by itself and it
does not prove that a business is legally registered.
"""
import json
import os
import threading
from datetime import date, datetime

from flask import current_app

from app.db import get_db
from services import document_fields as df
from services import ocr_service
from services.notifications import notify, notify_admins

CATEGORY_LABEL = {"business_registration": "Business Registration Document",
                  "identity": "Owner Identity Document", "supporting": "Supporting Business Document",
                  "gst_certificate": "GST certificate", "authorization": "Authorisation letter"}
FIELD_LABEL = {"business_name": "Business name", "registration_number": "Registration number",
               "address": "Address", "owner_name": "Owner name", "id_number": "ID number",
               "business_type": "Business type", "expiry_date": "Expiry date"}
REQUIRED = {"business_registration": ["business_name", "registration_number", "address"],
            "identity": ["owner_name", "id_number"],
            "supporting": ["business_name"]}
OUTCOME_RISK = {"matched": "low", "review_required": "needs_review", "expired_document": "needs_review",
                "incomplete_documents": "needs_review", "processing_failed": "needs_review",
                "mismatch_detected": "high"}
SEVERITY = ["matched", "review_required", "expired_document", "mismatch_detected",
            "incomplete_documents", "processing_failed"]
ACTION_REQUIRED_OUTCOMES = ("mismatch_detected", "expired_document", "incomplete_documents", "processing_failed")
ACTION_REQUIRED_GST = ("identity_mismatch", "invalid_gstin", "registration_inactive", "gstin_in_use")
STALE_MINUTES = 10


def is_action_required(profile):
    """True when the seller can edit details or re-upload documents to resolve a mismatch/rejection."""
    if profile is None:
        return False
    st = profile["verification_status"]
    if st == "corrections_requested":
        return True
    if st == "rejected" and profile["admin_decision"] == "auto_reject":
        return True
    if st == "review_required":
        pct = profile["match_percent"]
        return (
            profile["verification_outcome"] in ACTION_REQUIRED_OUTCOMES
            or profile["gst_status"] in ACTION_REQUIRED_GST
            or (pct is not None and pct < 75)
        )
    return False


def summarize_doc_issues(profile, current_docs, report, gst_report=None):
    """Build per-document verification status and human-readable mismatch/rejection reasons."""
    by_cat = {d["category"]: dict(d) for d in current_docs}
    issues = {}
    doc_meta = {d["category"]: d for d in (report.get("documents", []) if report else [])}
    fields = report.get("fields", []) if report else []

    categories = list(by_cat.keys())
    for cat in ("business_registration", "identity", "supporting"):
        if cat not in categories:
            categories.append(cat)
    if profile and profile["gstin"] and "gst_certificate" not in categories:
        categories.append("gst_certificate")

    for cat in categories:
        doc = by_cat.get(cat)
        label = CATEGORY_LABEL.get(cat, cat)
        reasons = []
        status = "pending"

        if doc is None:
            reasons.append(f"{label} is missing.")
            issues[cat] = {"category": cat, "label": label, "status": "action_required", "reasons": reasons, "doc": None}
            continue

        ocr_st = doc.get("ocr_status") or "pending"
        if ocr_st in ("failed", "unreadable", "unsupported"):
            reasons.append(f"{label} could not be read clearly. Upload a sharper PDF, JPG, or PNG.")

        if cat == "gst_certificate":
            if gst_report and gst_report.get("applicable"):
                for chk in gst_report.get("checks", []):
                    if chk.get("status") in ("fail", "warn"):
                        reasons.append(chk.get("message") or "GST registration details do not match.")
                for fnd in gst_report.get("findings", []):
                    if fnd.get("severity") in ("critical", "warning"):
                        msg = fnd.get("message")
                        if msg and msg not in reasons:
                            reasons.append(msg)
                status = "action_required" if reasons else "verified"
            elif ocr_st == "done":
                status = "verified"
        elif cat == "authorization":
            status = "action_required" if reasons else ("verified" if ocr_st == "done" else "pending")
        else:
            meta = doc_meta.get(cat)
            if meta:
                for note in meta.get("notes", []):
                    if note and note not in reasons:
                        reasons.append(note)
                if meta.get("ocr_status") != "done" and meta.get("error") and meta["error"] not in reasons:
                    reasons.append(meta["error"])
            for row in fields:
                if row.get("document") != cat:
                    continue
                fst = row.get("status")
                if fst in ("mismatch", "missing", "unreadable", "expired", "review_required"):
                    lbl = row.get("label") or row.get("field")
                    if fst == "mismatch":
                        ext = row.get("extracted") or "not found"
                        ent = row.get("entered") or "—"
                        msg = f"{lbl} mismatch: entered '{ent}', document shows '{ext}'."
                    elif fst == "expired":
                        msg = row.get("explanation") or f"{lbl} has expired."
                    elif fst == "review_required":
                        ext = row.get("extracted") or "—"
                        ent = row.get("entered") or "—"
                        msg = f"{lbl} needs verification: entered '{ent}', document shows '{ext}'."
                    else:
                        msg = f"{lbl}: {row.get('explanation') or 'missing or unreadable.'}"
                    if msg not in reasons:
                        reasons.append(msg)
            if reasons:
                has_hard = any(
                    r.get("document") == cat and r.get("status") in ("mismatch", "expired", "unreadable", "missing")
                    for r in fields
                ) or ocr_st != "done"
                status = "action_required" if (has_hard or is_action_required(profile)) else "review"
            elif report and ocr_st == "done":
                status = "verified"

        if is_action_required(profile) and not reasons and profile["verification_status"] == "corrections_requested":
            # Admin requested corrections without per-field failure (e.g. manual review remark)
            status = "verified"

        issues[cat] = {"category": cat, "label": label, "status": status, "reasons": reasons, "doc": doc}
    return issues


def _row(doc, field, entered, extracted, status, sim, conf, why, required, scope):
    return {"document": doc, "scope": scope, "field": field, "label": FIELD_LABEL.get(field, field),
            "entered": entered, "extracted": extracted, "status": status, "similarity": sim,
            "confidence": conf, "explanation": why, "required": required}


def match_percent(results):
    """Overall match score (0-100): the average over every required value of how well it agrees with the form.
    Match = 100%, near-miss = its similarity (names and addresses), wrong registration number = 0%,
    missing or unreadable = 0%."""
    scores = []
    for cat, names in REQUIRED.items():
        for name in names:
            row = next((r for r in results if r["document"] == cat and r["field"] == name), None)
            if row is None or row["status"] in ("missing", "unreadable"):
                scores.append(0.0)
            elif row["status"] == "match":
                scores.append(1.0)
            elif name == "registration_number":
                scores.append(0.0)          # an identifier is either right or wrong; no partial credit
            else:
                scores.append(row["similarity"] or 0.0)
    return round(100 * sum(scores) / len(scores), 1)


def decide(report, approve_min=75.0, reject_max=60.0):
    """Automatic decision from the match percentage.
        >= approve_min          -> auto_approved (only if no safeguard applies)
        > reject_max, < approve_min, or a safeguard applies -> manual_review
        <= reject_max           -> auto_rejected
    Safeguards keep a high score from hiding a serious problem: an inexact registration number, a different name
    on the identity document, an expired document, a missing or unreadable required value, a document that failed processing, or any warning (duplicate file, low OCR confidence, wrong document type)."""
    pct = report["match_percent"]
    if pct <= reject_max:
        return {"action": "auto_rejected", "blockers": [],
                "reason": (f"Automatic check: your documents match your registration details at only {pct:.0f}% "
                           f"(at least {approve_min:.0f}% is needed). Correct your details or upload clearer, matching "
                           "documents, then resubmit.")}
    blockers = []
    if pct >= approve_min:
        reg = next((r for r in report["fields"] if r["document"] == "business_registration"
                    and r["field"] == "registration_number"), None)
        if not reg or reg["status"] != "match":
            blockers.append("the registration number does not match exactly")
        owner = next((r for r in report["fields"] if r["document"] == "identity" and r["field"] == "owner_name"), None)
        if owner is not None and owner["status"] != "match":
            if owner["status"] == "review_required":
                blockers.append("the name on the identity document needs administrator review")
            elif owner["status"] == "mismatch":
                blockers.append("the name on the identity document does not match the owner")
        if report["counts"]["expired"]:
            blockers.append("a document is expired")
        if any(r["required"] and r["status"] in ("missing", "unreadable") for r in report["fields"]):
            blockers.append("a required value is missing or could not be read")
        if report.get("outcome") == "processing_failed":
            blockers.append("a document could not be processed")
        if report["warnings"]:
            blockers.append("there are warnings (for example a duplicate file or low OCR confidence)")
        if not blockers:
            return {"action": "auto_approved", "blockers": [],
                    "reason": f"Approved automatically: your documents match your registration details at {pct:.0f}%."}
    why = (f"match of {pct:.0f}% is below {approve_min:.0f}%" if pct < approve_min
           else "match is high but " + "; ".join(blockers))
    return {"action": "manual_review", "blockers": blockers,
            "reason": f"Needs an administrator's review: {why}."}


def analyze(form, ocr_results, today=None, min_conf=0.80, duplicate_warnings=(), approve_min=75.0, reject_max=60.0):
    """Pure function: compare the registration form with what OCR read. No database access."""
    today = today or date.today()
    results, docs, warnings = [], [], list(duplicate_warnings)
    parsed = {}

    for cat in REQUIRED:
        res = ocr_results.get(cat)
        info = {"category": cat, "label": CATEGORY_LABEL[cat], "ocr_status": res.status if res else "missing",
                "engine": res.engine if res else "", "confidence": res.confidence if res else None,
                "doc_types": [], "notes": [], "error": res.error if res else "No file was submitted."}
        docs.append(info)
        if res is None or res.status != "done":
            parsed[cat] = None
            for f in REQUIRED[cat]:
                results.append(_row(cat, f, form.get(f), None, "unreadable", None, None,
                                    info["error"] or "Document could not be processed.", True, CATEGORY_LABEL[cat]))
            continue
        parsed[cat] = df.parse_fields(res.rows)
        info["doc_types"] = df.detect_doc_types(res.text)
        if "synthetic sample" in res.text.lower():
            info["notes"].append("This file is labelled as a synthetic demo sample, not an official document.")
        exp = df.EXPECTED_TYPE[cat]
        if exp not in info["doc_types"]:
            msg = f"{CATEGORY_LABEL[cat]} does not look like the expected document type."
            info["notes"].append(msg); warnings.append(msg)
        if res.confidence is not None and res.confidence < min_conf:
            msg = f"{CATEGORY_LABEL[cat]}: OCR confidence is low ({res.confidence:.0%}). Review by eye."
            info["notes"].append(msg); warnings.append(msg)

    def compare(cat, field, form_key, required, scope=None):
        p = parsed.get(cat)
        if p is None:
            return
        ext = p.get(field)
        entered = form.get(form_key)
        if ext is None:
            why = "Not found in the document." if required else "Not shown on this document (optional)."
            results.append(_row(cat, field, entered, None, "missing", None, None, why, required, scope or CATEGORY_LABEL[cat]))
            return
        status, sim, why = df.compare_values(field, entered, ext["value"])
        results.append(_row(cat, field, entered, ext["value"], status, sim, ext["confidence"], why, required,
                            scope or CATEGORY_LABEL[cat]))

    compare("business_registration", "business_name", "business_name", True)
    compare("business_registration", "registration_number", "registration_number", True)
    compare("business_registration", "address", "address", True)
    compare("business_registration", "business_type", "business_type", False)
    compare("identity", "owner_name", "owner_name", True)
    compare("identity", "id_number", "id_number_none", True)   # presence only
    compare("identity", "address", "address", False)
    compare("supporting", "business_name", "business_name", True)
    compare("supporting", "registration_number", "registration_number", False)
    compare("supporting", "address", "address", False)

    # presence-only rows have nothing entered to compare with
    for r in results:
        if r["field"] == "id_number" and r["status"] in ("match", "mismatch"):
            r.update(status="match", similarity=None, explanation="An ID number is present (it is not compared with anything entered).")

    # cross-document consistency
    a, b = parsed.get("business_registration"), parsed.get("supporting")
    if a and b:
        for f in ("business_name", "registration_number", "address"):
            if f in a and f in b:
                status, sim, why = df.compare_values(f, a[f]["value"], b[f]["value"])
                results.append(_row("cross", f, a[f]["value"], b[f]["value"], status, sim, None,
                                    "Registration document vs supporting document: " + why, False,
                                    "Across documents"))

    # expiry checks on every document that shows a date
    for cat in REQUIRED:
        p = parsed.get(cat)
        if not p or "expiry_date" not in p:
            if p and cat == "business_registration":
                results.append(_row(cat, "expiry_date", None, None, "missing", None, None,
                                    "No expiry date found. Confirm validity manually.", False, CATEGORY_LABEL[cat]))
            continue
        d = df.parse_date(p["expiry_date"]["value"])
        if d is None:
            results.append(_row(cat, "expiry_date", None, p["expiry_date"]["value"], "unreadable", None,
                                p["expiry_date"]["confidence"], "The expiry date could not be understood.", False,
                                CATEGORY_LABEL[cat]))
        elif d < today:
            results.append(_row(cat, "expiry_date", None, d.isoformat(), "expired", None, p["expiry_date"]["confidence"],
                                f"This document expired on {d.isoformat()}.", False, CATEGORY_LABEL[cat]))
        else:
            results.append(_row(cat, "expiry_date", None, d.isoformat(), "match", None, p["expiry_date"]["confidence"],
                                f"Valid until {d.isoformat()}.", False, CATEGORY_LABEL[cat]))

    counts = {k: sum(1 for r in results if r["status"] == k)
              for k in ("match", "mismatch", "missing", "unreadable", "expired")}
    any_doc_failed = any(d["ocr_status"] != "done" for d in docs)
    req_missing = any(r["required"] and r["status"] == "missing" for r in results)
    needs_field_review = any(r["status"] == "review_required" for r in results)

    if any_doc_failed:
        outcome = "processing_failed"
    elif req_missing:
        outcome = "incomplete_documents"
    elif counts["mismatch"]:
        outcome = "mismatch_detected"
    elif counts["expired"]:
        outcome = "expired_document"
    elif warnings or needs_field_review:
        outcome = "review_required"
    else:
        outcome = "matched"

    summary = {
        "matched": "All checked fields agree with the registration form. This is a low-risk result, but only an administrator can approve the seller.",
        "review_required": "Fields agree, but warnings need an administrator's attention.",
        "mismatch_detected": f"{counts['mismatch']} field(s) differ between the form and the documents.",
        "expired_document": "At least one document appears to be expired.",
        "incomplete_documents": f"{sum(1 for r in results if r['required'] and r['status']=='missing')} required value(s) could not be found in the documents.",
        "processing_failed": "One or more documents could not be read. Ask the seller for clearer copies.",
    }[outcome]
    report = {"outcome": outcome, "risk_level": OUTCOME_RISK[outcome], "summary": summary, "documents": docs,
              "fields": results, "warnings": warnings, "counts": counts,
              "match_percent": match_percent(results),
              "thresholds": {"approve_min": approve_min, "reject_max": reject_max},
              "generated_at": datetime.now().isoformat(timespec="seconds"),
              "disclaimer": "OCR and rule checks cannot prove a document is genuine or a business is legally registered."}
    report["decision"] = decide(report, approve_min, reject_max)
    return report


# ---------------------------------------------------------------- database side
def _doc_path(stored):
    base = os.path.realpath(os.path.join(current_app.config["UPLOAD_FOLDER"], "seller_documents"))
    path = os.path.realpath(os.path.join(base, stored))
    return path if path.startswith(base + os.sep) else None


def start_verification(app, seller_id, trigger, triggered_by=None):
    """Create a run and process it (in a background thread when VERIFICATION_ASYNC). Returns run id,
    or None when a run is already in progress, so repeated clicks cannot create conflicting results."""
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    try:
        db.execute("""UPDATE verification_runs SET status='failed', error='Timed out', finished_at=datetime('now')
                      WHERE seller_id=? AND status='running'
                        AND started_at < datetime('now', ?)""", (seller_id, f"-{STALE_MINUTES} minutes"))
        if db.execute("SELECT 1 FROM verification_runs WHERE seller_id=? AND status='running'", (seller_id,)).fetchone():
            db.rollback()
            return None
        if not db.execute("SELECT 1 FROM seller_documents WHERE seller_id=? AND is_current=1", (seller_id,)).fetchone():
            db.rollback()
            return None
        n = db.execute("SELECT COUNT(*) FROM verification_runs WHERE seller_id=?", (seller_id,)).fetchone()[0] + 1
        run_id = db.execute(
            "INSERT INTO verification_runs (seller_id, attempt, trigger, triggered_by) VALUES (?,?,?,?)",
            (seller_id, n, trigger, triggered_by)).lastrowid
        db.execute("UPDATE seller_profiles SET verification_status='processing' WHERE id=?", (seller_id,))
        db.commit()
    except Exception:
        db.rollback()
        raise
    if app.config.get("VERIFICATION_ASYNC"):
        threading.Thread(target=_worker, args=(app, run_id), daemon=True).start()
    else:
        execute_run(run_id)
    return run_id


def _worker(app, run_id):
    with app.app_context():
        execute_run(run_id)


def execute_run(run_id):
    db = get_db()
    run = db.execute("SELECT * FROM verification_runs WHERE id=?", (run_id,)).fetchone()
    if run is None or run["status"] != "running":
        return
    sid = run["seller_id"]
    cfg = current_app.config
    try:
        seller = db.execute("""SELECT s.*, u.name AS owner_name, u.id AS uid FROM seller_profiles s
                               JOIN users u ON u.id=s.user_id WHERE s.id=?""", (sid,)).fetchone()
        docs = db.execute("SELECT * FROM seller_documents WHERE seller_id=? AND is_current=1", (sid,)).fetchall()
        ocr = {}
        for d in docs:
            path = _doc_path(d["stored_path"])
            ocr[d["category"]] = ocr_service.extract(path, cfg) if path else \
                ocr_service.OcrResult("failed", error="Invalid file path.")

        dup = []
        for d in docs:
            for o in db.execute("""SELECT DISTINCT s.business_name FROM seller_documents x
                                   JOIN seller_profiles s ON s.id=x.seller_id
                                   WHERE x.file_hash=? AND x.seller_id<>?""", (d["file_hash"], sid)).fetchall():
                dup.append(f"{CATEGORY_LABEL.get(d['category'], d['category'])}: the same file was also submitted by "
                           f"'{o['business_name']}'.")
        hashes = [d["file_hash"] for d in docs]
        if len(set(hashes)) < len(hashes):
            dup.append("The same file was uploaded in more than one document slot.")
        if seller["registration_number"] and db.execute(
                "SELECT 1 FROM seller_profiles WHERE LOWER(registration_number)=LOWER(?) AND id<>?",
                (seller["registration_number"], sid)).fetchone():
            dup.append("This registration number is already used by another seller account.")

        form = {"owner_name": seller["owner_name"], "business_name": seller["business_name"],
                "registration_number": seller["registration_number"], "address": seller["address"],
                "business_type": seller["business_details"]}
        report = analyze(form, ocr, min_conf=cfg["OCR_MIN_CONFIDENCE"], duplicate_warnings=dup,
                         approve_min=cfg["AUTO_APPROVE_MIN_PERCENT"], reject_max=cfg["AUTO_REJECT_MAX_PERCENT"])
        decision = report["decision"]

        from services import gst_ownership
        gst_cert_fields = gst_ownership.parse_certificate_result(ocr.get("gst_certificate"))
        db.execute("BEGIN IMMEDIATE")
        for d in docs:
            r = ocr[d["category"]]
            per_doc = [x for x in report["fields"] if x["document"] == d["category"]]
            notes = next((x["notes"] for x in report["documents"] if x["category"] == d["category"]), [])
            fields = gst_cert_fields if d["category"] == "gst_certificate" else \
                {x["field"]: x["extracted"] for x in per_doc if x["extracted"]}
            db.execute("""UPDATE seller_documents SET extracted_text=?, extracted_fields=?, ocr_status=?, ocr_engine=?,
                          ocr_confidence=?, findings=? WHERE id=?""",
                       (r.text, json.dumps(fields), r.status, r.engine, r.confidence,
                        json.dumps(notes + ([r.error] if r.error else [])), d["id"]))
        # GST ownership check: advisory, and isolated so that a problem here can never undo the document decision
        db.execute("SAVEPOINT gst_check")
        try:
            gst_ownership.run_check(db, sid, run["trigger"], run["triggered_by"], ocr=ocr)
            db.execute("RELEASE gst_check")
        except Exception:
            db.execute("ROLLBACK TO gst_check")
            db.execute("RELEASE gst_check")
            db.execute("UPDATE seller_profiles SET gst_status='processing_failed' WHERE id=? AND gstin IS NOT NULL", (sid,))
        db.execute("""UPDATE verification_runs SET status='completed', outcome=?, risk_level=?, report=?,
                      match_percent=?, decision=?, finished_at=datetime('now') WHERE id=? AND status='running'""",
                   (report["outcome"], report["risk_level"], json.dumps(report), report["match_percent"],
                    decision["action"], run_id))
        action, pct = decision["action"], report["match_percent"]
        if action == "auto_approved":
            new_status, admin_decision, reason = "approved", "auto_approve", decision["reason"]
        elif action == "auto_rejected":
            new_status, admin_decision, reason = "rejected", "auto_reject", decision["reason"]
        else:
            new_status, admin_decision, reason = "review_required", None, None
        db.execute("""UPDATE seller_profiles SET verification_status=?, verification_outcome=?, ai_risk_level=?,
                      match_percent=?, admin_decision=?, decision_reason=?,
                      reviewed_at=CASE WHEN ? IS NULL THEN reviewed_at ELSE datetime('now') END
                      WHERE id=? AND verification_status='processing'""",
                   (new_status, report["outcome"], report["risk_level"], pct, admin_decision, reason,
                    admin_decision, sid))
        name = seller["business_name"]
        if action == "auto_approved":
            notify(db, seller["uid"], f"Your seller account was approved automatically (match {pct:.0f}%). You can now list products.", "/seller/")
            notify_admins(db, f"{name} was approved automatically (match {pct:.0f}%).", f"/admin/sellers/{sid}")
        elif action == "auto_rejected":
            notify(db, seller["uid"], f"Your application was rejected automatically (match {pct:.0f}%). You can correct it and resubmit.", "/seller/")
            notify_admins(db, f"{name} was rejected automatically (match {pct:.0f}%).", f"/admin/sellers/{sid}")
        else:
            msg = ("Your documents were processed. One or more could not be read, so an administrator will review them manually."
                   if report["outcome"] == "processing_failed"
                   else f"Your documents were processed (match {pct:.0f}%). An administrator will review them manually.")
            notify(db, seller["uid"], msg, "/seller/")
            notify_admins(db, f"{name} needs manual verification (match {pct:.0f}%, {report['outcome'].replace('_', ' ')}).",
                          f"/admin/sellers/{sid}")
        db.commit()
    except Exception as exc:
        db.rollback()
        db.execute("""UPDATE verification_runs SET status='failed', error=?, finished_at=datetime('now')
                      WHERE id=? AND status='running'""", (exc.__class__.__name__, run_id))
        back = "review_required" if run["trigger"] == "admin_rerun" else "pending"
        db.execute("UPDATE seller_profiles SET verification_status=? WHERE id=? AND verification_status='processing'",
                   (back, sid))
        db.commit()
