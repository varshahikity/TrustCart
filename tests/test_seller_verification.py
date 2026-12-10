"""Real OCR on the supplied sample documents (demo_samples/documents), with the automatic decision:
   75%+ approved automatically, above 60% and below 75% manual review, 60% or less rejected automatically."""
import io
import json

import pytest

from services import ocr_service
from services.seller_verification import analyze, decide, match_percent
from tests.conftest import (A_FILES, B_FILES, C_FILES, DOCS, H_FILES, admin_login, login, new_client, profile_for,
                            q, qone, register_seller)


def report_for(app, email):
    p = profile_for(app, email)
    run = qone(app, "SELECT * FROM verification_runs WHERE seller_id=? ORDER BY id DESC LIMIT 1", (p["id"],))
    return p, run, (json.loads(run["report"]) if run and run["report"] else None)


def field(report, doc, name):
    return next(f for f in report["fields"] if f["document"] == doc and f["field"] == name)


def file(rel):
    return (io.BytesIO((DOCS / rel).read_bytes()), rel.rsplit("/", 1)[-1])


# ------------------------------------------------------------------ OCR itself
def test_ocr_reads_real_text_from_image_and_scanned_pdf():
    cfg = {"OCR_ENGINE": "auto"}
    png = ocr_service.extract(str(DOCS / A_FILES[0]), cfg)
    assert png.status == "done" and "Sunrise" in png.text and "DEMO-REG-1001" in png.text
    pdf = ocr_service.extract(str(DOCS / A_FILES[2]), cfg)           # image-only PDF => rasterised + OCR
    assert pdf.status == "done" and "Tax" in pdf.text and "scanned PDF" in pdf.engine


# ------------------------------------------------------- the three decision bands
def test_band_75_to_100_is_approved_automatically(client, app):
    register_seller(client, "a@seller.test", A_FILES)
    p, run, rep = report_for(app, "a@seller.test")
    assert rep["match_percent"] == 100.0 and rep["outcome"] == "matched" and rep["risk_level"] == "low"
    assert run["decision"] == "auto_approved" and run["match_percent"] == 100.0
    assert p["verification_status"] == "approved" and p["admin_decision"] == "auto_approve" and p["match_percent"] == 100.0
    page = client.get("/seller/").data
    assert b"approved automatically" in page and b"100%" in page
    assert client.get("/seller/products").status_code == 200              # may sell straight away
    msgs = " ".join(n["message"] for n in q(app, "SELECT message FROM notifications ORDER BY id"))
    assert "approved automatically (match 100%)" in msgs
    a = new_client(app); admin_login(a)
    assert b"Made automatically" in a.get(f"/admin/sellers/{p['id']}").data
    assert b"Auto-approved sellers" in a.get("/admin/").data


def test_band_61_to_74_goes_to_the_admin_for_manual_verification(client, app):
    register_seller(client, "h@seller.test", H_FILES)
    p, run, rep = report_for(app, "h@seller.test")
    assert 60 < rep["match_percent"] < 75, rep["match_percent"]
    assert run["decision"] == "manual_review" and p["verification_status"] == "review_required"
    assert p["admin_decision"] is None
    assert client.get("/seller/products").status_code == 302              # cannot sell yet
    assert b"verify your details manually" in client.get("/seller/").data
    admin_msgs = [n["message"] for n in q(app, "SELECT n.message FROM notifications n JOIN users u ON u.id=n.user_id WHERE u.role='admin'")]
    assert any("needs manual verification" in m and "H" not in "" for m in admin_msgs)
    a = new_client(app); admin_login(a)
    page = a.get(f"/admin/sellers/{p['id']}").data
    assert b"manual review" in page and b"Approve seller" in page and b"Reject application" in page


def test_band_60_and_below_is_rejected_automatically(client, app):
    register_seller(client, "b@seller.test", B_FILES)
    p, run, rep = report_for(app, "b@seller.test")
    assert rep["match_percent"] <= 60 and rep["outcome"] == "mismatch_detected" and rep["risk_level"] == "high"
    assert run["decision"] == "auto_rejected"
    assert p["verification_status"] == "rejected" and p["admin_decision"] == "auto_reject"
    for f in ("business_name", "registration_number", "address"):
        assert field(rep, "business_registration", f)["status"] == "mismatch"
    page = client.get("/seller/").data
    assert b"rejected by the automatic check" in page and b"Update details and resubmit" in page
    assert client.get("/seller/products").status_code == 302
    assert qone(app, "SELECT COUNT(*) AS n FROM notifications WHERE message LIKE 'Your application was rejected automatically%'")["n"] == 1


def test_automatically_rejected_seller_can_fix_and_resubmit(client, app):
    register_seller(client, "fixb@seller.test", B_FILES)                     # documents of another business
    assert client.get("/seller/resubmit").status_code == 200
    r = client.post("/seller/resubmit", data={
        "business_name": "Sunrise Traders (Synthetic)", "address": "21 Demo Market Road, Bengaluru, Karnataka 560002",
        "business_type": "Sole proprietorship", "registration_number": "DEMO-REG-1001", "seller_role": "owner",
        "business_registration": file(A_FILES[0]), "supporting": file(A_FILES[2])},
        content_type="multipart/form-data", follow_redirects=True)
    assert r.status_code == 200
    p, run, rep = report_for(app, "fixb@seller.test")
    assert p["verification_status"] == "approved" and run["trigger"] == "resubmission" and rep["match_percent"] == 100.0
    assert qone(app, "SELECT COUNT(*) AS n FROM verification_runs WHERE seller_id=?", (p["id"],))["n"] == 2
    assert qone(app, "SELECT COUNT(*) AS n FROM seller_documents WHERE seller_id=? AND is_current=0", (p["id"],))["n"] == 2


def test_administrator_rejection_cannot_be_resubmitted_by_the_seller(client, app):
    register_seller(client, "adm@seller.test", C_FILES)                      # manual review (expired)
    p = profile_for(app, "adm@seller.test")
    client.post("/logout"); a = new_client(app); admin_login(a)
    a.post(f"/admin/sellers/{p['id']}/decision", data={"action": "reject", "reason": "Not a genuine business"})
    login(client, "adm@seller.test")
    assert client.get("/seller/resubmit").status_code == 302
    assert b"Update details and resubmit" not in client.get("/seller/").data


# ------------------------------------------- safeguards: high score is not always enough
def test_expired_document_is_never_auto_approved_even_at_100_percent(client, app):
    register_seller(client, "c@seller.test", C_FILES)
    p, run, rep = report_for(app, "c@seller.test")
    assert rep["match_percent"] == 100.0 and rep["outcome"] == "expired_document"
    assert field(rep, "business_registration", "expiry_date")["status"] == "expired"
    assert run["decision"] == "manual_review" and p["verification_status"] == "review_required"
    assert "expired" in rep["decision"]["blockers"][0]


def test_missing_required_value_is_not_auto_approved(client, app):
    files = ("E_missing_field/1_registration_no_number.png",) + A_FILES[1:]
    register_seller(client, "e@seller.test", files)
    p, run, rep = report_for(app, "e@seller.test")
    assert rep["match_percent"] > 75 and rep["outcome"] == "incomplete_documents"
    assert field(rep, "business_registration", "registration_number")["status"] == "missing"
    assert run["decision"] == "manual_review" and p["verification_status"] == "review_required"


def test_unreadable_document_scores_low_and_is_rejected_but_recoverable(client, app):
    files = ("D_unreadable/1_business_registration_blurry.png",) + A_FILES[1:]
    register_seller(client, "d@seller.test", files)
    p, run, rep = report_for(app, "d@seller.test")
    assert rep["outcome"] == "processing_failed" and rep["match_percent"] <= 60
    assert field(rep, "business_registration", "registration_number")["status"] == "unreadable"
    assert qone(app, "SELECT ocr_status FROM seller_documents WHERE seller_id=? AND category='business_registration'", (p["id"],))["ocr_status"] == "unreadable"
    assert p["verification_status"] == "rejected" and p["admin_decision"] == "auto_reject"
    assert client.get("/seller/resubmit").status_code == 200                # a clearer copy can be uploaded


def test_duplicate_file_blocks_auto_approval(client, app):
    register_seller(client, "one@seller.test", A_FILES, business_name="First Store", registration_number="DEMO-REG-7001")
    client.post("/logout")
    register_seller(client, "two@seller.test", A_FILES, business_name="Second Store", registration_number="DEMO-REG-7002")
    p, _, rep = report_for(app, "two@seller.test")
    assert any("also submitted by 'First Store'" in w for w in rep["warnings"])
    assert p["verification_status"] in ("review_required", "rejected") and p["verification_status"] != "approved"


def test_scenario_f_invalid_files_rejected_safely(client, app):
    from tests.conftest import seller_data
    for name in ("notes.txt", "fake_image.png", "program.exe"):
        files = (A_FILES[0], (io.BytesIO((DOCS / "F_invalid_files" / name).read_bytes()), name), A_FILES[2])
        r = client.post("/seller/register", data=seller_data("f@seller.test", files), content_type="multipart/form-data")
        assert r.status_code == 200 and b"Please fix" in r.data, name
    assert qone(app, "SELECT COUNT(*) AS n FROM users WHERE email='f@seller.test'")["n"] == 0


def test_corrupted_pdf_passes_upload_but_fails_processing(client, app):
    bad = (io.BytesIO(b"%PDF-1.4\nthis is not a real pdf"), "broken.pdf")
    register_seller(client, "g@seller.test", (A_FILES[0], A_FILES[1], bad))
    p, _, rep = report_for(app, "g@seller.test")
    assert rep["outcome"] == "processing_failed"
    doc = qone(app, "SELECT ocr_status, findings FROM seller_documents WHERE seller_id=? AND category='supporting'", (p["id"],))
    assert doc["ocr_status"] == "failed" and "corrupted" in doc["findings"]
    assert rep["match_percent"] > 75                                         # high score, yet it must not auto-approve
    assert rep["decision"]["action"] == "manual_review" and p["verification_status"] == "review_required"


# -------------------------------------------------- thresholds and scoring (unit)
def _report(pct, **over):
    rep = {"match_percent": pct, "warnings": [], "counts": {"expired": 0},
           "fields": [{"document": "business_registration", "field": "registration_number", "status": "match", "required": True}]}
    rep.update(over)
    return rep


@pytest.mark.parametrize("pct,expected", [(100, "auto_approved"), (75.0, "auto_approved"), (74.9, "manual_review"),
                                          (68, "manual_review"), (60.1, "manual_review"), (60.0, "auto_rejected"),
                                          (35, "auto_rejected"), (0, "auto_rejected")])
def test_threshold_boundaries(pct, expected):
    assert decide(_report(pct))["action"] == expected


def test_thresholds_are_configurable():
    assert decide(_report(85), approve_min=90)["action"] == "manual_review"
    assert decide(_report(70), approve_min=65, reject_max=50)["action"] == "auto_approved"
    assert decide(_report(55), approve_min=75, reject_max=55)["action"] == "auto_rejected"


@pytest.mark.parametrize("over", [{"warnings": ["duplicate"]}, {"counts": {"expired": 1}}, {"outcome": "processing_failed"},
                                  {"fields": [{"document": "business_registration", "field": "registration_number", "status": "match", "required": True},
                                              {"document": "supporting", "field": "business_name", "status": "unreadable", "required": True}]}])
def test_safeguards_block_auto_approval_but_not_auto_rejection(over):
    assert decide(_report(95, **over))["action"] == "manual_review"
    assert decide(_report(40, **over))["action"] == "auto_rejected"


def test_owner_name_mismatch_blocks_auto_approval_unit():
    rep = _report(92, fields=[{"document": "business_registration", "field": "registration_number", "status": "match", "required": True},
                              {"document": "identity", "field": "owner_name", "status": "mismatch", "required": True}])
    assert decide(rep)["action"] == "manual_review"


def test_inexact_registration_number_blocks_auto_approval():
    rep = _report(95, fields=[{"document": "business_registration", "field": "registration_number", "status": "mismatch", "required": True}])
    d = decide(rep)
    assert d["action"] == "manual_review" and "registration number" in d["blockers"][0]


def test_match_percent_scoring_rules():
    def row(doc, name, status, sim=None):
        return {"document": doc, "field": name, "status": status, "similarity": sim}
    base = [row("business_registration", "business_name", "match"), row("business_registration", "registration_number", "match"),
            row("business_registration", "address", "match"), row("identity", "owner_name", "match"),
            row("identity", "id_number", "match"), row("supporting", "business_name", "match")]
    assert match_percent(base) == 100.0
    near = [dict(r) for r in base]; near[0].update(status="mismatch", similarity=0.7)
    assert match_percent(near) == round(100 * (5 + 0.7) / 6, 1)
    wrong_reg = [dict(r) for r in base]; wrong_reg[1].update(status="mismatch", similarity=0.9)
    assert match_percent(wrong_reg) == round(100 * 5 / 6, 1)                 # identifiers get no partial credit
    gone = [dict(r) for r in base]; gone[3].update(status="unreadable"); gone[4].update(status="missing")
    assert match_percent(gone) == round(100 * 4 / 6, 1)


def test_server_uses_configured_thresholds(app, client):
    app.config["AUTO_APPROVE_MIN_PERCENT"] = 101                              # nothing can reach it
    register_seller(client, "strict@seller.test", A_FILES)
    p = profile_for(app, "strict@seller.test")
    assert p["verification_status"] == "review_required"


# ----------------------------------------------- the three seeded, approved sellers
def test_three_seeded_sellers_were_approved_by_real_verification(app):
    rows = q(app, """SELECT s.business_name, s.verification_status, s.match_percent, s.admin_decision, s.id
                     FROM seller_profiles s WHERE s.business_name NOT LIKE '%Pending%'""")
    assert len(rows) == 3
    for r in rows:
        assert r["verification_status"] == "approved" and r["admin_decision"] == "auto_approve" and r["match_percent"] == 100.0
        docs = q(app, "SELECT ocr_status, ocr_engine, extracted_text FROM seller_documents WHERE seller_id=?", (r["id"],))
        assert len(docs) == 3 and all(d["ocr_status"] == "done" and d["extracted_text"] for d in docs)
        run = qone(app, "SELECT * FROM verification_runs WHERE seller_id=?", (r["id"],))
        assert run["decision"] == "auto_approved" and json.loads(run["report"])["outcome"] == "matched"
    assert qone(app, "SELECT verification_status FROM seller_profiles WHERE business_name LIKE '%Pending%'")["verification_status"] == "pending"


@pytest.mark.parametrize("folder,owner,biz,addr,reg,ext", [
    ("seller1_demo_electronics", "Demo Seller One", "Demo Electronics (Synthetic)", "12 Sample Street, Bengaluru, Karnataka 560001", "DEMO-REG-0001", "pdf"),
    ("seller2_demo_home_books", "Demo Seller Two", "Demo Home & Books (Synthetic)", "34 Example Road, Mysuru, Karnataka 570001", "DEMO-REG-0002", "png"),
    ("seller3_demo_fashion_bags", "Demo Seller Three", "Demo Fashion & Bags (Synthetic)", "56 Test Avenue, Hubballi, Karnataka 580001", "DEMO-REG-0003", "pdf")])
def test_approved_sample_sets_verify_at_100_percent(folder, owner, biz, addr, reg, ext):
    cfg = {"OCR_ENGINE": "auto"}
    names = ("1_business_registration.png", "2_identity.png", f"3_supporting_tax.{ext}")
    res = {k: ocr_service.extract(str(DOCS / "G_approved_sellers" / folder / n), cfg)
           for k, n in zip(("business_registration", "identity", "supporting"), names)}
    rep = analyze({"owner_name": owner, "business_name": biz, "registration_number": reg, "address": addr,
                   "business_type": "Registered retailer"}, res)
    assert rep["outcome"] == "matched" and rep["match_percent"] == 100.0 and rep["decision"]["action"] == "auto_approved"


# --------------------------------------------- administrator work on manual cases
def test_lifecycle_notifications_and_admin_decisions(client, app):
    register_seller(client, "life@seller.test", C_FILES)                      # expired => manual review
    p = profile_for(app, "life@seller.test")
    msgs = [n["message"] for n in q(app, "SELECT message FROM notifications n JOIN users u ON u.id=n.user_id WHERE u.email='life@seller.test'")]
    assert any("received your documents" in m for m in msgs) and any("review them manually" in m for m in msgs)
    client.post("/logout")
    a = new_client(app); admin_login(a)
    page = a.get(f"/admin/sellers/{p['id']}").data
    for needle in (b"Verification report", b"Extracted text", b"Re-run verification", b"Approve seller", b"DEMO-REG-1001", b"Match score"):
        assert needle in page
    assert b"give a reason" in a.post(f"/admin/sellers/{p['id']}/decision", data={"action": "reject"}, follow_redirects=True).data
    a.post(f"/admin/sellers/{p['id']}/rerun")
    assert qone(app, "SELECT COUNT(*) AS n FROM verification_runs WHERE seller_id=?", (p["id"],))["n"] == 2
    assert b"needs a justification" in a.post(f"/admin/sellers/{p['id']}/decision", data={"action": "approve"}, follow_redirects=True).data
    a.post(f"/admin/sellers/{p['id']}/decision", data={"action": "approve", "reason": "Renewal certificate seen in person"})
    assert profile_for(app, "life@seller.test")["verification_status"] == "approved"
    audit = qone(app, "SELECT metadata FROM admin_audit_logs WHERE action='seller_approve' AND target_id=?", (p["id"],))
    assert audit and "automated_outcome" in audit["metadata"] and "Renewal certificate" in audit["metadata"]
    assert b"not available" in a.post(f"/admin/sellers/{p['id']}/decision", data={"action": "reject", "reason": "changed my mind"}, follow_redirects=True).data
    a.post(f"/admin/sellers/{p['id']}/decision", data={"action": "suspend"})
    assert profile_for(app, "life@seller.test")["verification_status"] == "approved"
    a.post(f"/admin/sellers/{p['id']}/decision", data={"action": "suspend", "reason": "Policy breach found"})
    assert profile_for(app, "life@seller.test")["verification_status"] == "suspended"
    a.post(f"/admin/sellers/{p['id']}/decision", data={"action": "reactivate"})
    assert profile_for(app, "life@seller.test")["verification_status"] == "approved"


def test_admin_can_override_an_automatic_rejection(client, app):
    register_seller(client, "ovr@seller.test", B_FILES)                      # auto-rejected
    p = profile_for(app, "ovr@seller.test")
    assert p["verification_status"] == "rejected"
    a = new_client(app); admin_login(a)
    assert b"needs a justification" in a.post(f"/admin/sellers/{p['id']}/decision", data={"action": "approve"}, follow_redirects=True).data
    a.post(f"/admin/sellers/{p['id']}/decision", data={"action": "approve", "reason": "Checked originals in person"})
    assert profile_for(app, "ovr@seller.test")["verification_status"] == "approved"


def test_corrections_and_resubmission_keep_history(client, app):
    register_seller(client, "fix@seller.test", H_FILES)                      # manual review
    p = profile_for(app, "fix@seller.test")
    client.post("/logout"); a = new_client(app); admin_login(a)
    a.post(f"/admin/sellers/{p['id']}/decision", data={"action": "corrections", "reason": "Documents belong to a differently named business"})
    client.post("/logout"); login(client, "fix@seller.test")
    assert b"Update details and resubmit" in client.get("/seller/").data
    r = client.post("/seller/resubmit", data={
        "business_name": "Sunrise Traders (Synthetic)", "address": "21 Demo Market Road, Bengaluru, Karnataka 560002",
        "business_type": "Sole proprietorship", "registration_number": "DEMO-REG-1001", "seller_role": "owner",
        "business_registration": file(A_FILES[0]), "identity": file(A_FILES[1]), "supporting": file(A_FILES[2])},
        content_type="multipart/form-data", follow_redirects=True)
    assert r.status_code == 200
    assert profile_for(app, "fix@seller.test")["verification_status"] == "approved"
    assert qone(app, "SELECT COUNT(*) AS n FROM verification_runs WHERE seller_id=?", (p["id"],))["n"] == 2
    assert qone(app, "SELECT COUNT(*) AS n FROM seller_documents WHERE seller_id=? AND is_current=0", (p["id"],))["n"] == 3
    _, run, rep = report_for(app, "fix@seller.test")
    assert run["trigger"] == "resubmission" and rep["outcome"] == "matched"
    assert b"Verification attempts" in client.get("/seller/").data


def test_owner_name_mismatch_blocks_auto_approval_even_at_high_score(client, app):
    register_seller(client, "own@seller.test", B_FILES)                      # auto-rejected first
    r = client.post("/seller/resubmit", data={
        "business_name": "Sunrise Traders (Synthetic)", "address": "21 Demo Market Road, Bengaluru, Karnataka 560002",
        "business_type": "Sole proprietorship", "registration_number": "DEMO-REG-1001", "seller_role": "owner",
        "business_registration": file(A_FILES[0]), "supporting": file(A_FILES[2]),
        "identity": file(H_FILES[1])},                                       # ID shows a different person
        content_type="multipart/form-data", follow_redirects=True)
    p, run, rep = report_for(app, "own@seller.test")
    assert rep["match_percent"] > 75 and field(rep, "identity", "owner_name")["status"] == "mismatch"
    assert run["decision"] == "manual_review" and p["verification_status"] == "review_required"
    assert "identity document" in rep["decision"]["blockers"][0]


def test_resubmit_blocked_unless_allowed(client):
    login(client, "seller1@demo.trustcart.local")
    assert client.get("/seller/resubmit").status_code == 302


def test_processing_failure_is_retryable_and_runs_never_overlap(client, app, monkeypatch):
    from services import seller_verification as sv
    real = ocr_service.extract

    def boom(path, cfg):
        raise RuntimeError("engine crashed")
    monkeypatch.setattr(ocr_service, "extract", boom)
    register_seller(client, "retry@seller.test", A_FILES)
    p = profile_for(app, "retry@seller.test")
    assert p["verification_status"] == "pending"                              # not stuck in 'processing', no decision made
    run = qone(app, "SELECT * FROM verification_runs WHERE seller_id=?", (p["id"],))
    assert run["status"] == "failed" and run["error"] == "RuntimeError"
    monkeypatch.setattr(ocr_service, "extract", real)
    client.post("/logout"); a = new_client(app); admin_login(a)
    a.post(f"/admin/sellers/{p['id']}/rerun")
    assert profile_for(app, "retry@seller.test")["verification_status"] == "approved"      # the retry reached the decision
    with app.app_context():
        from app.db import get_db
        get_db().execute("INSERT INTO verification_runs (seller_id,attempt,trigger) VALUES (?,9,'admin_rerun')", (p["id"],))
        get_db().commit()
        assert sv.start_verification(app, p["id"], "admin_rerun") is None


# ------------------------------------------- OCR-tolerant owner name matching
@pytest.mark.parametrize("entered,extracted,expected_status", [
    ("Ananya Rao", "ANANYA RAO", "match"),
    ("Ananya Rao", "Ananya  Rao", "match"),
    ("Ananya Rao", "  Ananya   Rao  ", "match"),
    ("Ananya Rao", "Ananya Rao", "match"),
    ("Ananya Rao", "RAO ANANYA", "match"),
    ("Ananya Rao", "Ms. Ananya, Rao.", "match"),
    ("Ananya Rao", "Ananaya Rao", "match"),
    ("Ananya Rao", "Ananya R0", "review_required"),
    ("Ananya Rao", "Ananya R", "review_required"),
    ("Ananya Rao", "Rahul Sharma", "mismatch"),
])
def test_owner_name_normalization_and_fuzzy_bands(entered, extracted, expected_status):
    from services.document_fields import compare_values
    status, _sim, _why = compare_values("owner_name", entered, extracted)
    assert status == expected_status


def test_ananya_rao_uppercase_ocr_matches_and_uncertain_sends_to_admin_review():
    from services.ocr_service import OcrResult

    def make_docs(id_name):
        reg_rows = [
            {"cells": [{"t": "Certificate of Business Registration", "x": 10, "conf": 0.99}], "y": 10},
            {"cells": [{"t": "Business Name:", "x": 10, "conf": 0.99}, {"t": "Lakeview Textiles", "x": 160, "conf": 0.99}], "y": 30},
            {"cells": [{"t": "Registration Number:", "x": 10, "conf": 0.99}, {"t": "DEMO-REG-2002", "x": 160, "conf": 0.99}], "y": 50},
            {"cells": [{"t": "Address:", "x": 10, "conf": 0.99}, {"t": "48 Sample Lake View Lane, Mysuru, Karnataka 570001", "x": 160, "conf": 0.99}], "y": 70},
        ]
        id_rows = [
            {"cells": [{"t": "Identity Card", "x": 10, "conf": 0.99}], "y": 10},
            {"cells": [{"t": "Name:", "x": 10, "conf": 0.99}, {"t": id_name, "x": 160, "conf": 0.99}], "y": 30},
            {"cells": [{"t": "ID Number:", "x": 10, "conf": 0.99}, {"t": "TEST-ID-2002", "x": 160, "conf": 0.99}], "y": 50},
        ]
        sup_rows = [
            {"cells": [{"t": "Tax Registration Certificate", "x": 10, "conf": 0.99}], "y": 10},
            {"cells": [{"t": "Business Name:", "x": 10, "conf": 0.99}, {"t": "Lakeview Textiles", "x": 160, "conf": 0.99}], "y": 30},
        ]
        return {
            "business_registration": OcrResult("done", reg_rows, "Certificate of Business Registration", 0.99, "rapidocr", 1),
            "identity": OcrResult("done", id_rows, f"Identity Card\nName: {id_name}", 0.99, "rapidocr", 1),
            "supporting": OcrResult("done", sup_rows, "Tax Registration Certificate", 0.99, "rapidocr", 1),
        }

    form = {
        "owner_name": "Ananya Rao",
        "business_name": "Lakeview Textiles",
        "registration_number": "DEMO-REG-2002",
        "address": "48 Sample Lake View Lane, Mysuru, Karnataka 570001",
        "business_type": "Partnership",
    }

    rep_upper = analyze(form, make_docs("ANANYA RAO"))
    assert field(rep_upper, "identity", "owner_name")["status"] == "match"
    assert rep_upper["outcome"] == "matched"
    assert rep_upper["match_percent"] == 100.0
    assert rep_upper["decision"]["action"] == "auto_approved"

    rep_uncertain = analyze(form, make_docs("Ananya R0"))
    assert field(rep_uncertain, "identity", "owner_name")["status"] == "review_required"
    assert rep_uncertain["outcome"] == "review_required"
    assert rep_uncertain["decision"]["action"] == "manual_review"
    assert "administrator review" in rep_uncertain["decision"]["blockers"][0]

    rep_diff = analyze(form, make_docs("Rahul Sharma"))
    assert field(rep_diff, "identity", "owner_name")["status"] == "mismatch"
    assert rep_diff["outcome"] == "mismatch_detected"
    assert rep_diff["decision"]["action"] == "manual_review"


def test_mismatch_action_required_edit_single_doc_reupload_and_admin_approval(client, app):
    from tests.conftest import seller_data
    from tests.test_gst import GSTIN_OF, cert_file
    gstin = GSTIN_OF["1_genuine_own_gst"]
    # 1. Seller uploads 4 documents (3 core + GST certificate), with mismatched identity doc (H_FILES[1])
    data = seller_data("action@seller.test", (A_FILES[0], H_FILES[1], A_FILES[2]),
                       gstin=gstin, seller_role="owner")
    data["gst_certificate"] = cert_file("1_genuine_own_gst")
    r = client.post("/seller/register", data=data, content_type="multipart/form-data", follow_redirects=True)
    assert r.status_code == 200

    p, run, rep = report_for(app, "action@seller.test")
    assert rep["outcome"] == "mismatch_detected"
    assert p["verification_status"] == "review_required"

    # 2. Seller cannot list products while Action Required / review_required
    assert client.get("/seller/products/new").status_code == 302

    # 3. Seller Dashboard displays Action Required with mismatched doc reason + Edit Details + Re-upload Document
    dash = client.get("/seller/").data
    assert b"Document Verification Failed" in dash
    assert b"Action Required" in dash
    assert b"Edit Details" in dash and b"Re-upload Document" in dash
    assert b"Owner Identity Document" in dash

    # 4. Seller preview route enforces strict owner RBAC
    docs = q(app, "SELECT id, category FROM seller_documents WHERE seller_id=? AND is_current=1", (p["id"],))
    assert len(docs) == 4
    own_doc_id = docs[0]["id"]
    assert client.get(f"/seller/documents/{own_doc_id}").status_code == 200
    other_seller = new_client(app); login(other_seller, "seller1@demo.trustcart.local")
    assert other_seller.get(f"/seller/documents/{own_doc_id}").status_code == 404
    cust = new_client(app); login(cust, "customer@demo.trustcart.local")
    assert cust.get(f"/seller/documents/{own_doc_id}").status_code == 403
    assert cust.get("/seller/resubmit").status_code == 403

    # 5. Admin sees seller in Action Required queue, adds remarks requesting corrections
    adm = new_client(app); admin_login(adm)
    assert b"Sunrise Traders" in adm.get("/admin/sellers?status=action_required").data
    assert b"Action Required" in adm.get(f"/admin/sellers/{p['id']}").data
    adm.post(f"/admin/sellers/{p['id']}/decision",
             data={"action": "corrections", "reason": "Identity document name does not match owner name."})
    assert b"Identity document name does not match owner name." in client.get("/seller/").data

    # 6. Seller uses Edit Details (save_only) without wiping existing documents
    resub_page = client.get("/seller/resubmit?doc=identity").data
    assert b"Edit business" in resub_page and b"Re-upload mismatched document" in resub_page
    client.post("/seller/resubmit", data={
        "submit_action": "save_only",
        "name": "Rohit Sharma",
        "phone": "9876543210",
        "business_name": "Sunrise Traders (Synthetic)",
        "address": "21 Demo Market Road, Bengaluru, Karnataka 560002",
        "business_type": "Sole proprietorship",
        "registration_number": "DEMO-REG-1001",
        "gstin": gstin,
        "seller_role": "owner",
    }, content_type="multipart/form-data", follow_redirects=True)
    assert qone(app, "SELECT COUNT(*) AS n FROM seller_documents WHERE seller_id=? AND is_current=1", (p["id"],))["n"] == 4

    # 7. Seller replaces ONLY the mismatched identity document & clicks Resubmit for Verification
    r2 = client.post("/seller/resubmit", data={
        "submit_action": "resubmit",
        "name": "Rohit Sharma",
        "phone": "9876543210",
        "business_name": "Sunrise Traders (Synthetic)",
        "address": "21 Demo Market Road, Bengaluru, Karnataka 560002",
        "business_type": "Sole proprietorship",
        "registration_number": "DEMO-REG-1001",
        "gstin": gstin,
        "seller_role": "owner",
        "identity": file(A_FILES[1]),
    }, content_type="multipart/form-data", follow_redirects=True)
    assert r2.status_code == 200

    # History & version check: 1 replaced row, 4 current rows (3 untouched + 1 updated at attempt 2)
    assert qone(app, "SELECT COUNT(*) AS n FROM seller_documents WHERE seller_id=? AND is_current=0", (p["id"],))["n"] == 1
    assert qone(app, "SELECT COUNT(*) AS n FROM seller_documents WHERE seller_id=? AND is_current=1", (p["id"],))["n"] == 4
    updated_id = qone(app, "SELECT attempt FROM seller_documents WHERE seller_id=? AND category='identity' AND is_current=1", (p["id"],))
    assert updated_id["attempt"] == 2

    # 8. AI verification succeeds -> Verified/Approved & product listing unlocked (no duplicate account)
    assert qone(app, "SELECT COUNT(*) AS n FROM users WHERE email='action@seller.test'")["n"] == 1
    p2, run2, rep2 = report_for(app, "action@seller.test")
    assert rep2["outcome"] == "matched" and p2["verification_status"] == "approved"
    assert client.get("/seller/products/new").status_code == 200
    assert b"Resubmitted" in adm.get(f"/admin/sellers/{p['id']}").data
