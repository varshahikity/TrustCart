"""GST ownership verification (Phases 1 and 2).

Question answered: is the person registering genuinely associated with the business this GSTIN belongs to?
The result is ADVISORY: it is shown to the administrator and the seller and never changes the verification
status on its own. Matching is entity-aware, because a sole proprietor's legal name is a person, a company's
legal name is the company, and an employee may legitimately register on a company's behalf.
"""
import json

from services import document_fields as df
from services import gst_fields, gstin as gstin_mod

STATUS_LABELS = {
    "not_provided": "No GSTIN given", "invalid_gstin": "Invalid GSTIN", "identity_mismatch": "Identity mismatch",
    "gstin_in_use": "GSTIN used by another seller", "registration_inactive": "GST registration not active",
    "verification_pending": "Official check pending", "authority_needed": "Authority to be confirmed",
    "review_required": "Review required", "matched": "Ownership matched", "processing_failed": "Check failed"}
ROLE_LABELS = {"owner": "Owner, proprietor, partner or director", "authorized_representative": "Authorised representative",
               "employee": "Employee managing the store"}
NAME_OK = 0.88
OWNER_OK = 0.85
ADDRESS_OK = 0.88
ACTIVE = {"active"}


def _c(status, key, label, detail):
    return {"key": key, "label": label, "status": status, "detail": detail}


def _f(sev, code, msg):
    return {"severity": sev, "code": code, "message": msg}


def _row(field, label, form, cert, official, status, why):
    return {"field": field, "label": label, "form": form, "certificate": cert, "official": official,
            "status": status, "explanation": why}


def _val(fields, key):
    v = (fields or {}).get(key)
    return v["value"] if isinstance(v, dict) else v


def evaluate(form, cert=None, official=None, lookup_error=None, authz=None, other_sellers=()):
    """Pure function: no database, no network. See the module docstring for the meaning of the result."""
    info = gstin_mod.validate(form.get("gstin"))
    checks, findings, comps = [], [], []
    report = {"gstin": info["gstin"], "applicable": info["provided"], "checks": checks, "comparisons": comps,
              "findings": findings, "lookup_error": lookup_error, "role": form.get("seller_role"),
              "official": None, "authority": {"state": "not_applicable", "detail": ""},
              "disclaimer": "These checks compare documents and records. They cannot prove that a registration is "
                            "genuine or that a person is who they say they are, and an administrator makes the decision."}
    if not info["provided"]:
        report.update(ownership_status="not_provided", summary="The seller did not give a GSTIN, so no GST checks apply.")
        return report

    # ---------------- Phase 1: the number itself
    checks.append(_c("pass" if info["format_ok"] else "fail", "format", "GSTIN format",
                     "Follows the 15-character GSTIN pattern." if info["format_ok"] else "; ".join(info["errors"][:1])))
    checks.append(_c("pass" if info["state_ok"] else "fail", "state_code", "State code",
                     f"{info['state_code']} = {info['state_name']}" if info["state_ok"] else f"{info['state_code']} is not a GST state code."))
    checks.append(_c("pass" if info["pan_ok"] else "fail", "pan_structure", "Embedded PAN",
                     f"{info['pan']}: taxpayer type {info['entity_label']}." if info["pan_ok"] else "The embedded PAN is not valid."))
    checks.append(_c("pass" if info["checksum_ok"] else "fail", "checksum", "Check character",
                     "The check character is correct." if info["checksum_ok"]
                     else (f"Expected {info['expected_check']}, found {info['gstin'][14:]}." if info["expected_check"] else "Cannot be calculated.")))
    pan_ok = gstin_mod.pan_matches_business_type(info, form.get("business_type"))
    if pan_ok is None:
        checks.append(_c("info", "pan_entity", "PAN type vs business type", "The business type chosen does not imply a PAN type."))
    elif pan_ok:
        checks.append(_c("pass", "pan_entity", "PAN type vs business type", f"A {info['entity_label']} PAN fits a {form['business_type']}."))
    else:
        checks.append(_c("fail", "pan_entity", "PAN type vs business type", f"The GSTIN contains a {info['entity_label']} PAN, which does not fit a {form['business_type']}."))
        findings.append(_f("critical", "pan_entity_mismatch", f"The PAN inside the GSTIN is a {info['entity_label']} PAN, but the seller declared a {form['business_type']}."))
    codes = gstin_mod.states_in_text(form.get("address"))
    if not codes:
        checks.append(_c("info", "address_state", "State in address", "No state name was found in the address to compare."))
    elif info["state_code"] in codes:
        checks.append(_c("pass", "address_state", "State in address", f"The address is in {info['state_name']}, as the GSTIN state says."))
    else:
        names = ", ".join(gstin_mod.STATES[c] for c in codes)
        checks.append(_c("warn", "address_state", "State in address", f"The address mentions {names}, the GSTIN state is {info['state_name']}."))
        findings.append(_f("warning", "state_mismatch", f"The address is in {names} but the GSTIN is registered in {info['state_name']}. A business can be registered in another state, so this needs a look."))
    if other_sellers:
        checks.append(_c("fail", "duplicate_gstin", "GSTIN used elsewhere", "Another TrustCart seller already uses this GSTIN: " + ", ".join(other_sellers)))
        findings.append(_f("critical", "gstin_in_use", "This GSTIN is already registered to another TrustCart seller account."))
    else:
        checks.append(_c("pass", "duplicate_gstin", "GSTIN used elsewhere", "No other TrustCart seller uses this GSTIN."))
    if not info["valid"]:
        findings.append(_f("critical", "invalid_gstin", "The GSTIN is not valid: " + " ".join(info["errors"])))

    # ---------------- the certificate the seller uploaded
    cert_fields = None
    cert_gstin = None
    if cert is None or cert.get("status") in (None, "missing"):
        findings.append(_f("warning", "certificate_missing", "No GST certificate was uploaded to compare."))
    elif cert.get("status") != "done":
        findings.append(_f("warning", "certificate_unreadable", "The GST certificate could not be read: " + (cert.get("error") or cert["status"])))
    else:
        cert_fields = cert.get("fields") or {}
        cg = _val(cert_fields, "gstin")
        cert_gstin = gstin_mod.normalize(cg) if cg else None
        if cert_gstin is None:
            findings.append(_f("warning", "certificate_no_gstin", "No GSTIN could be read from the certificate."))
        elif cert_gstin != info["gstin"]:
            findings.append(_f("critical", "certificate_gstin_differs", f"The GSTIN on the certificate ({cert_gstin}) is not the one entered ({info['gstin']})."))
        checks.append(_c("pass" if cert_gstin == info["gstin"] else ("warn" if cert_gstin is None else "fail"), "certificate_gstin",
                         "GSTIN on certificate", f"Certificate shows {cert_gstin or 'no readable GSTIN'}."))

    # ---------------- the official record (admin entry or API)
    off = official
    if off:
        report["official"] = {k: off.get(k) for k in ("gstin", "legal_name", "trade_name", "constitution", "principal_address",
                                                      "state", "status", "registration_date", "source", "source_name",
                                                      "source_url", "retrieved_at")}
        if gstin_mod.normalize(off.get("gstin")) != info["gstin"]:
            findings.append(_f("critical", "official_gstin_differs", "The official record is for a different GSTIN than the one entered."))
        if (off.get("status") or "").strip().lower() not in ACTIVE:
            findings.append(_f("critical", "registration_inactive", f"The official record shows the registration as '{off.get('status') or 'unknown'}', not Active."))
    elif lookup_error:
        findings.append(_f("info", "lookup_failed", "The official lookup did not succeed: " + lookup_error + " This is not a sign that the seller is fake."))
    else:
        findings.append(_f("info", "official_pending", "No official GST record has been checked yet."))

    # ---------------- who does the GSTIN say the business is?
    truth = off or ({"legal_name": _val(cert_fields, "legal_name"), "trade_name": _val(cert_fields, "trade_name"),
                     "constitution": _val(cert_fields, "constitution"), "principal_address": _val(cert_fields, "principal_address")}
                    if cert_fields else None)
    source = "official record" if off else "uploaded certificate (not independently confirmed)"
    ptype = gst_fields.BUSINESS_TYPE_KEY.get(form.get("business_type"))
    biz, owner, addr = form.get("business_name"), form.get("owner_name"), form.get("address")
    sims = {}
    owner_ok = business_ok = False
    if truth and (truth.get("legal_name") or truth.get("trade_name")):
        sims["legal_biz"] = df.business_name_similarity(truth.get("legal_name"), biz)
        sims["trade_biz"] = df.business_name_similarity(truth.get("trade_name"), biz)
        sims["legal_owner"] = df.name_similarity(truth.get("legal_name"), owner)
        business_ok = max(sims["legal_biz"], sims["trade_biz"]) >= NAME_OK
        owner_ok = sims["legal_owner"] >= OWNER_OK
        person_legal = ptype in (None, "sole_proprietorship")

        def st(ok, near):
            return "match" if ok else ("similar" if near else "mismatch")
        comps.append(_row("trade_name", "Trade name vs business name", biz, _val(cert_fields, "trade_name"),
                          (off or {}).get("trade_name"), st(sims["trade_biz"] >= NAME_OK, sims["trade_biz"] >= .7),
                          f"Compared with the {source}."))
        comps.append(_row("legal_name", "Legal name vs " + ("owner" if person_legal else "business name"),
                          owner if person_legal else biz, _val(cert_fields, "legal_name"), (off or {}).get("legal_name"),
                          st(owner_ok if person_legal else sims["legal_biz"] >= NAME_OK,
                             (sims["legal_owner"] if person_legal else sims["legal_biz"]) >= .7),
                          "A sole proprietor's legal name is a person; a firm's or company's is the entity."))
        if person_legal:
            if not business_ok and not owner_ok:
                findings.append(_f("critical", "identity_mismatch", f"Neither the legal name ('{truth.get('legal_name')}') nor the trade name ('{truth.get('trade_name')}') in the {source} matches the business the seller claims ('{biz}'), and the legal name is not the seller. The GSTIN may be real but belong to someone else."))
            elif not business_ok:
                findings.append(_f("warning", "trade_name_differs", f"The legal name matches the seller, but the trade name ('{truth.get('trade_name')}') differs from the shop name given ('{biz}'). The same owner can run a differently named shop, so check the explanation."))
        else:
            if not business_ok:
                findings.append(_f("critical", "identity_mismatch", f"The registered name in the {source} ('{truth.get('legal_name')}' / '{truth.get('trade_name')}') does not match the business the seller claims ('{biz}')."))
        if cert_fields and off:
            cl = df.business_name_similarity(_val(cert_fields, "legal_name"), off.get("legal_name"))
            ct = df.business_name_similarity(_val(cert_fields, "trade_name"), off.get("trade_name"))
            comps.append(_row("cert_vs_official", "Certificate vs official legal name", None, _val(cert_fields, "legal_name"),
                              off.get("legal_name"), "match" if cl >= NAME_OK else "mismatch", "Does the uploaded certificate agree with the official record?"))
            if cl < NAME_OK:
                findings.append(_f("critical", "certificate_differs_from_official", "The legal name on the uploaded certificate differs from the official record. The certificate may be altered or belong to another business."))
            elif off.get("trade_name") and _val(cert_fields, "trade_name") and ct < NAME_OK:
                findings.append(_f("warning", "certificate_trade_differs", "The trade name on the certificate differs from the official record."))
        taddr = truth.get("principal_address")
        if taddr:
            a_sim = df.similarity(addr, taddr)
            comps.append(_row("address", "Principal place of business vs address", addr, _val(cert_fields, "principal_address"),
                              (off or {}).get("principal_address"), "match" if a_sim >= ADDRESS_OK else "mismatch",
                              f"Similarity {a_sim:.0%}."))
            if a_sim < ADDRESS_OK:
                findings.append(_f("warning", "address_differs", "The registered principal place of business differs from the address the seller gave."))
        ckey = gst_fields.constitution_key(truth.get("constitution"))
        if ckey and ptype:
            same = ckey == ptype
            comps.append(_row("constitution", "Constitution vs business type", form.get("business_type"), _val(cert_fields, "constitution"),
                              (off or {}).get("constitution"), "match" if same else "mismatch", ""))
            if not same:
                findings.append(_f("warning", "constitution_differs", f"GST says the business is a '{truth.get('constitution')}', the seller declared '{form.get('business_type')}'."))
    else:
        findings.append(_f("info", "no_identity_data", "There is no readable certificate and no official record, so the registered name cannot be compared yet."))

    # ---------------- Phase 2: does the seller have authority over this business?
    role = form.get("seller_role")
    auth = report["authority"]
    if truth and role == "owner":
        if ptype in (None, "sole_proprietorship") and owner_ok:
            auth.update(state="verified", detail="The seller's name matches the proprietor named on the GST registration.")
        elif ptype in (None, "sole_proprietorship"):
            auth.update(state="needed", detail="The seller says they are the owner, but the proprietor named on the GST registration has a different name.")
            findings.append(_f("warning", "seller_not_proprietor", "The seller claims to be the owner, but the proprietor named on the GST registration is a different person."))
        else:
            auth.update(state="declared", detail="GST data does not list partners or directors, so the seller's claim to be one cannot be confirmed from it. The administrator should ask for proof.")
            findings.append(_f("info", "role_declared", "The seller declares they are a partner or director. The GST record cannot confirm this."))
    elif role in ("authorized_representative", "employee"):
        text = (authz or {}).get("text") or ""
        low = df.prep(text)
        seller_in = bool(df.prep(owner)) and df.prep(owner) in low
        biz_in = bool(df.prep(biz)) and df.prep(biz) in low
        gst_in = df.prep(info["gstin"]) in low          # tolerant of OCR slips such as 0/o
        if not authz or authz.get("status") not in ("done",):
            auth.update(state="needed", detail="No readable authorisation letter was provided for this representative.")
            findings.append(_f("warning", "authorization_missing", f"The seller registered as {ROLE_LABELS[role].lower()} but no readable authorisation letter was provided."))
        elif seller_in and (biz_in or gst_in):
            auth.update(state="evidence_provided", detail="The authorisation letter names the seller and the business (or its GSTIN). The administrator still has to confirm it is genuine and signed by the owner.")
        else:
            auth.update(state="evidence_weak", detail="The authorisation letter does not clearly name both the seller and the business.")
            findings.append(_f("warning", "authorization_weak", "The authorisation letter does not clearly name both the seller and the business."))
    elif role == "owner":
        auth.update(state="declared", detail="The seller says they are the owner; there is no GST identity data to confirm it yet.")

    # ---------------- overall outcome (most serious first)
    crit = {f["code"] for f in findings if f["severity"] == "critical"}
    if "invalid_gstin" in crit:
        status = "invalid_gstin"
    elif "gstin_in_use" in crit:
        status = "gstin_in_use"
    elif crit - {"registration_inactive"}:
        status = "identity_mismatch"
    elif "registration_inactive" in crit:
        status = "registration_inactive"
    elif not off:
        status = "verification_pending"
    elif auth["state"] in ("needed", "declared", "evidence_provided", "evidence_weak"):
        status = "authority_needed"
    elif any(f["severity"] == "warning" for f in findings):
        status = "review_required"
    else:
        status = "matched"
    report["ownership_status"] = status
    report["summary"] = {
        "invalid_gstin": "The GSTIN fails basic checks, so it cannot be a real registration number as typed.",
        "gstin_in_use": "This GSTIN is already attached to another TrustCart seller.",
        "identity_mismatch": "The GST registration does not support the business the seller claims. It may be genuine but belong to someone else.",
        "registration_inactive": "The official record shows the GST registration is not active.",
        "verification_pending": "The number looks valid, but it has not been checked against an official GST record yet. This is not a negative finding.",
        "authority_needed": "The GST identity is consistent with the business, but the administrator must confirm the seller is entitled to act for it.",
        "review_required": "The GST identity is broadly consistent, with differences an administrator should look at.",
        "matched": "The official record, the certificate and the seller's details agree, and the seller is the named proprietor.",
    }[status]
    return report


# =========================================================== database layer
def official_record(db, seller_id, gstin):
    row = db.execute("""SELECT r.*, u.name AS entered_by_name FROM gst_official_records r LEFT JOIN users u ON u.id=r.entered_by
                        WHERE r.seller_id=? AND r.is_current=1 AND r.gstin=? ORDER BY r.id DESC LIMIT 1""",
                     (seller_id, gstin)).fetchone()
    return dict(row) if row else None


def save_official_record(db, seller_id, data, source, entered_by=None):
    """Store an official record (replacing the current one for this seller). The caller commits."""
    db.execute("UPDATE gst_official_records SET is_current=0 WHERE seller_id=?", (seller_id,))
    return db.execute(
        """INSERT INTO gst_official_records (seller_id,gstin,legal_name,trade_name,constitution,principal_address,state,
           status,registration_date,source,source_name,source_url,note,entered_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (seller_id, data["gstin"], data.get("legal_name"), data.get("trade_name"), data.get("constitution"),
         data.get("principal_address"), data.get("state"), data.get("status"), data.get("registration_date"), source,
         data.get("source_name"), data.get("source_url"), data.get("note"), entered_by)).lastrowid


def parse_certificate_result(res):
    """OCR result of a GST certificate -> {field: {"value","confidence"}} (empty unless it was read)."""
    return gst_fields.parse_certificate(res.rows) if res is not None and res.status == "done" else {}


def _inputs(db, seller_id, ocr=None):
    seller = db.execute("""SELECT s.*, u.name AS owner_name FROM seller_profiles s JOIN users u ON u.id=s.user_id
                           WHERE s.id=?""", (seller_id,)).fetchone()
    docs = {d["category"]: d for d in db.execute(
        "SELECT * FROM seller_documents WHERE seller_id=? AND is_current=1", (seller_id,))}
    form = {"gstin": seller["gstin"], "business_name": seller["business_name"], "owner_name": seller["owner_name"],
            "address": seller["address"], "business_type": seller["business_details"], "seller_role": seller["seller_role"]}
    cert = authz = None
    res = (ocr or {}).get("gst_certificate")
    if res is not None:
        cert = {"status": res.status, "fields": parse_certificate_result(res), "error": res.error}
    elif "gst_certificate" in docs:
        d = docs["gst_certificate"]
        try:
            fields = json.loads(d["extracted_fields"]) if d["extracted_fields"] else {}
        except ValueError:
            fields = {}
        cert = {"status": {"done": "done", "pending": "missing"}.get(d["ocr_status"], d["ocr_status"]), "fields": fields,
                "error": "The certificate could not be read." if d["ocr_status"] != "done" else ""}
    res = (ocr or {}).get("authorization")
    if res is not None:
        authz = {"status": res.status, "text": res.text}
    elif "authorization" in docs:
        d = docs["authorization"]
        authz = {"status": d["ocr_status"], "text": d["extracted_text"] or ""}
    others = []
    if form["gstin"]:
        others = [r["business_name"] for r in db.execute(
            "SELECT business_name FROM seller_profiles WHERE gstin=? AND id<>?", (gstin_mod.normalize(form["gstin"]), seller_id))]
    return form, cert, authz, others


def run_check(db, seller_id, trigger, triggered_by=None, ocr=None, lookup_error=None):
    """Evaluate GST ownership for a seller and store the result. The caller commits.
    Advisory: this never changes the seller's verification status."""
    form, cert, authz, others = _inputs(db, seller_id, ocr)
    form["gstin"] = gstin_mod.normalize(form["gstin"])
    official = official_record(db, seller_id, form["gstin"]) if form["gstin"] else None
    report = evaluate(form, cert, official, lookup_error, authz, others)
    status = report["ownership_status"]
    if report["applicable"]:
        db.execute("""INSERT INTO gst_checks (seller_id,gstin,ownership_status,trigger,official_record_id,report,triggered_by)
                      VALUES (?,?,?,?,?,?,?)""", (seller_id, form["gstin"], status, trigger, official["id"] if official else None,
                                                  json.dumps(report), triggered_by))
    db.execute("UPDATE seller_profiles SET gst_status=? WHERE id=?", (status, seller_id))
    return report


def latest_report(db, seller_id):
    row = db.execute("SELECT * FROM gst_checks WHERE seller_id=? ORDER BY id DESC LIMIT 1", (seller_id,)).fetchone()
    return (json.loads(row["report"]), dict(row)) if row else (None, None)


def history(db, seller_id, limit=10):
    return db.execute("""SELECT g.id, g.ownership_status, g.trigger, g.created_at, u.name FROM gst_checks g
                         LEFT JOIN users u ON u.id=g.triggered_by WHERE g.seller_id=? ORDER BY g.id DESC LIMIT ?""",
                      (seller_id, limit)).fetchall()
