"""GST ownership verification (phases 1 and 2): GSTIN checks, entity-aware matching, official record
(admin entry or API), advisory only. Sample certificates are in demo_samples/documents/I_gst_ownership."""
import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from services import document_fields as df
from services import gst_provider
from services import gstin as g
from services.gst_ownership import evaluate
from tests.conftest import (A_FILES, DOCS, FORM_A, admin_login, login, new_client, profile_for, q, qone, seller_data)

OWN = g.make_gstin("29", "ZZZPZ0000Z")          # synthetic proprietor GSTIN used by the pure unit tests
OTHER = g.make_gstin("29", "YYYPY0000Y")
CO = g.make_gstin("29", "ZZZCZ0000Z")
BAD = OWN[:-1] + "Q"
ADDR = "21 Demo Market Road, Bengaluru, Karnataka 560002"
I = "I_gst_ownership/"
# one synthetic GSTIN per sample scenario (same values as on the sample certificates)
GSTIN_OF = {"1_genuine_own_gst": g.make_gstin("29", "ZZZPZ0001Z"), "2_valid_gst_other_business": g.make_gstin("29", "YYYPY0002Y"),
            "3_invalid_gstin": g.make_gstin("29", "ZZZPZ0003Z")[:-1] + "Q", "4_same_owner_different_trade_name": g.make_gstin("29", "ZZZPZ0004Z"),
            "5_wrong_address": g.make_gstin("29", "ZZZPZ0005Z"), "7_certificate_differs_from_official": g.make_gstin("29", "ZZZPZ0007Z"),
            "10_employee_for_company": g.make_gstin("29", "ZZZCZ0010Z")}


# =================================================================== GSTIN (phase 1)
def test_published_sample_gstins_validate_and_generated_ones_too():
    for x in ("27AAPFU0939F1ZV", "07AAGFF2194N1Z1"):                 # widely cited sample numbers
        assert g.validate(x)["valid"], x
    for pan in ("ZZZPZ0000Z", "ZZZCZ0000Z", "ZZZFZ0000Z"):
        assert g.validate(g.make_gstin("29", pan))["valid"]


def test_gstin_problems_are_named():
    assert "15 characters" in g.validate("29ZZZPZ0000Z1")["errors"][0]
    v = g.validate(BAD)
    assert not v["valid"] and v["checksum_ok"] is False and v["expected_check"] == OWN[-1]
    assert not g.validate(g.make_gstin("28", "ZZZPZ0000Z"))["state_ok"]              # 28 is not a current GST state code
    assert not g.validate("29ZZZXZ0000Z1Z" + "A")["valid"]                           # X is not a taxpayer type
    assert g.validate("  29zzzpz0000z1z6 ")["gstin"] == OWN                           # spaces and case are tolerated
    assert g.validate("")["provided"] is False


def test_state_pan_and_business_type_consistency():
    v = g.validate(OWN)
    assert v["state_name"] == "Karnataka" and v["entity_code"] == "P" and v["entity_label"] == "Individual"
    assert g.pan_matches_business_type(v, "Sole proprietorship") is True
    assert g.pan_matches_business_type(v, "Private limited company") is False
    assert g.pan_matches_business_type(g.validate(CO), "Private limited company") is True
    assert g.pan_matches_business_type(v, "Registered retailer") is None             # no expectation
    assert g.states_in_text("12 MG Road, Bengaluru, Karnataka 560001") == ["29"]


def test_name_matching_is_entity_aware():
    assert df.name_similarity("Rahul Kumar", "KUMAR RAHUL") == 1.0
    assert df.name_similarity("R Kumar", "Rahul Kumar") >= 0.9
    assert df.name_similarity("Rahul Kumar", "Suresh Enterprises") < 0.4
    assert df.business_name_similarity("Moonlight Store Pvt Ltd", "Moonlight Store") == 1.0
    assert df.business_name_similarity("Sunrise Traders Private Limited (Synthetic)", "Sunrise Traders (Synthetic)") >= 0.99


# ============================================================ ownership matching (phase 2)
FORM = {"gstin": OWN, "business_name": "Sunrise Traders (Synthetic)", "owner_name": "Rohit Sharma (Demo)", "address": ADDR,
        "business_type": "Sole proprietorship", "seller_role": "owner"}


def fields(**kw):
    base = {"gstin": OWN, "legal_name": "Rohit Sharma (Demo)", "trade_name": "Sunrise Traders (Synthetic)",
            "constitution": "Proprietorship", "principal_address": ADDR}
    base.update(kw)
    return {k: {"value": v, "confidence": .95} for k, v in base.items() if v}


def cert(**kw):
    return {"status": "done", "fields": fields(**kw)}


def official(**kw):
    base = {"gstin": OWN, "legal_name": "Rohit Sharma (Demo)", "trade_name": "Sunrise Traders (Synthetic)",
            "constitution": "Proprietorship", "principal_address": ADDR, "status": "Active", "source": "admin_entry"}
    base.update(kw)
    return base


def codes(rep):
    return {f["code"] for f in rep["findings"]}


def test_not_provided():
    assert evaluate(dict(FORM, gstin=""))["ownership_status"] == "not_provided"


def test_t1_genuine_seller_with_own_gst_is_matched():
    rep = evaluate(FORM, cert(), official())
    assert rep["ownership_status"] == "matched" and rep["authority"]["state"] == "verified"
    assert not [f for f in rep["findings"] if f["severity"] in ("critical", "warning")]


def test_official_check_missing_or_failed_is_pending_never_negative():
    assert evaluate(FORM, cert())["ownership_status"] == "verification_pending"
    rep = evaluate(FORM, cert(), lookup_error="The GST service could not be reached (offline or timed out).")
    assert rep["ownership_status"] == "verification_pending" and "not a sign that the seller is fake" in " ".join(f["message"] for f in rep["findings"])


def test_t2_valid_gst_belonging_to_another_business_is_an_identity_mismatch():
    other = dict(gstin=OTHER, legal_name="Suresh Enterprises (Synthetic)", trade_name="Eastern Electronics (Synthetic)",
                 principal_address="90 Other Road, Bengaluru, Karnataka 560001")
    rep = evaluate(dict(FORM, gstin=OTHER), cert(**other), official(**other))
    assert rep["ownership_status"] == "identity_mismatch" and "identity_mismatch" in codes(rep)
    # even before any official check, the certificate alone already shows it is someone else's
    assert evaluate(dict(FORM, gstin=OTHER), cert(**other))["ownership_status"] == "identity_mismatch"


def test_t3_invalid_gstin():
    rep = evaluate(dict(FORM, gstin=BAD), cert(gstin=BAD), official(gstin=BAD))
    assert rep["ownership_status"] == "invalid_gstin"
    assert next(c for c in rep["checks"] if c["key"] == "checksum")["status"] == "fail"


def test_t4_same_owner_different_trade_name_is_contextual_not_a_rejection():
    rep = evaluate(FORM, cert(trade_name="Moonlight Mobiles (Synthetic)"), official(trade_name="Moonlight Mobiles (Synthetic)"))
    assert rep["ownership_status"] == "review_required" and "trade_name_differs" in codes(rep)
    assert not [f for f in rep["findings"] if f["severity"] == "critical"]
    assert rep["authority"]["state"] == "verified"


def test_t5_correct_gst_wrong_address_needs_review():
    other = "7 Lake View Road, Mysuru, Karnataka 570001"
    rep = evaluate(FORM, cert(principal_address=other), official(principal_address=other))
    assert rep["ownership_status"] == "review_required" and "address_differs" in codes(rep)


def test_t7_certificate_that_disagrees_with_the_official_record():
    rep = evaluate(FORM, cert(), official(legal_name="Priya Nair (Demo)", trade_name="Eastern Traders (Synthetic)"))
    assert rep["ownership_status"] == "identity_mismatch" and "certificate_differs_from_official" in codes(rep)
    # an altered certificate naming a different GSTIN than the one entered
    rep = evaluate(FORM, cert(gstin=OTHER))
    assert "certificate_gstin_differs" in codes(rep) and rep["ownership_status"] == "identity_mismatch"


def test_t10_employee_registering_for_a_company_needs_authority_confirmed():
    co = dict(gstin=CO, legal_name="Sunrise Traders Private Limited (Synthetic)", constitution="Private Limited Company")
    form = dict(FORM, gstin=CO, business_name="Sunrise Traders Private Limited (Synthetic)", owner_name="Punith Gowda (Demo)",
                business_type="Private limited company", seller_role="employee")
    letter = {"status": "done", "text": "I, Sunita Rao, director of Sunrise Traders Private Limited (Synthetic), GSTIN " + CO +
              ", authorise Punith Gowda (Demo) to register and manage the TrustCart seller account."}
    rep = evaluate(form, cert(**co), official(**co), authz=letter)
    assert rep["ownership_status"] == "authority_needed" and rep["authority"]["state"] == "evidence_provided"
    weak = evaluate(form, cert(**co), official(**co), authz={"status": "done", "text": "To whom it may concern."})
    assert weak["authority"]["state"] == "evidence_weak" and "authorization_weak" in codes(weak)
    none = evaluate(form, cert(**co), official(**co))
    assert none["authority"]["state"] == "needed" and "authorization_missing" in codes(none)
    # a legitimate company is not rejected just because the shop name omits "Private Limited"
    assert "identity_mismatch" not in codes(rep)


def test_owner_claim_for_partnership_or_company_cannot_be_confirmed_from_gst():
    co = dict(gstin=CO, legal_name="Sunrise Traders Private Limited (Synthetic)", constitution="Private Limited Company")
    rep = evaluate(dict(FORM, gstin=CO, business_name="Sunrise Traders Private Limited (Synthetic)", business_type="Private limited company"),
                   cert(**co), official(**co))
    assert rep["authority"]["state"] == "declared" and rep["ownership_status"] == "authority_needed"


def test_proprietor_name_must_match_when_the_seller_says_they_are_the_owner():
    rep = evaluate(dict(FORM, owner_name="Somebody Else"), cert(), official())
    assert rep["authority"]["state"] == "needed" and "seller_not_proprietor" in codes(rep)
    assert rep["ownership_status"] == "authority_needed"


def test_inactive_registration_pan_type_state_and_duplicate_use():
    assert evaluate(FORM, cert(), official(status="Cancelled"))["ownership_status"] == "registration_inactive"
    co_form = dict(FORM, gstin=CO)                                                  # company PAN, but "sole proprietorship"
    rep = evaluate(co_form, cert(gstin=CO), official(gstin=CO))
    assert "pan_entity_mismatch" in codes(rep) and rep["ownership_status"] == "identity_mismatch"
    rep = evaluate(dict(FORM, address="5 Marine Drive, Mumbai, Maharashtra 400001"), cert(), official())
    assert "state_mismatch" in codes(rep) and next(c for c in rep["checks"] if c["key"] == "address_state")["status"] == "warn"
    rep = evaluate(FORM, cert(), official(), other_sellers=["Another Shop"])
    assert rep["ownership_status"] == "gstin_in_use"
    assert evaluate(FORM, cert(), official(gstin=OTHER))["ownership_status"] == "identity_mismatch"   # record is for another GSTIN


def test_unreadable_certificate_is_a_warning_not_a_verdict():
    rep = evaluate(FORM, {"status": "unreadable", "fields": {}, "error": "too blurry"})
    assert rep["ownership_status"] == "verification_pending" and "certificate_unreadable" in codes(rep)


# ====================================================================== provider adapter
class _Handler(BaseHTTPRequestHandler):
    behaviour = {}

    def log_message(self, *a):
        pass

    def do_GET(self):
        b = self.behaviour
        b.setdefault("seen", []).append((self.path, self.headers.get("Authorization")))
        if b.get("mode") == "error":
            self.send_response(503); self.end_headers(); return
        if b.get("mode") == "garbage":
            self.send_response(200); self.end_headers(); self.wfile.write(b"<html>no</html>"); return
        body = json.dumps(b.get("payload", {})).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(body)


@pytest.fixture()
def gst_server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    _Handler.behaviour = {"payload": {"data": {"lgnm": "Rohit Sharma (Demo)", "tradeNam": "Sunrise Traders (Synthetic)", "sts": "Active",
                                               "ctb": "Proprietorship", "pradr": {"adr": ADDR}, "rgdt": "01/04/2024"}}}
    t = threading.Thread(target=srv.serve_forever, daemon=True); t.start()
    yield srv, _Handler.behaviour
    srv.shutdown()


def api_cfg(srv, **over):
    cfg = {"GST_PROVIDER": "api", "GST_API_URL": f"http://127.0.0.1:{srv.server_port}/gst/{{gstin}}", "GST_API_KEY": "test-key",
           "GST_API_KEY_HEADER": "Authorization", "GST_API_KEY_PREFIX": "Bearer ", "GST_API_TIMEOUT": 3.0,
           "GST_API_FIELD_MAP": json.dumps({"legal_name": "data.lgnm", "trade_name": "data.tradeNam", "status": "data.sts",
                                            "constitution": "data.ctb", "principal_address": "data.pradr.adr", "registration_date": "data.rgdt"})}
    cfg.update(over)
    return cfg


def test_provider_not_configured_by_default():
    assert not gst_provider.configured({"GST_PROVIDER": "manual"})
    rec, err = gst_provider.lookup({"GST_PROVIDER": "manual"}, OWN)
    assert rec is None and "enter the official record by hand" in err.lower()
    assert not gst_provider.configured({"GST_PROVIDER": "api", "GST_API_URL": "http://x/{gstin}", "GST_API_KEY": "", "GST_API_FIELD_MAP": "{}"})


def test_provider_reads_a_response_through_the_field_map(gst_server):
    srv, seen = gst_server
    cfg = api_cfg(srv)
    assert gst_provider.configured(cfg)
    rec, err = gst_provider.lookup(cfg, OWN)
    assert err is None and rec["legal_name"] == "Rohit Sharma (Demo)" and rec["status"] == "Active"
    assert rec["principal_address"] == ADDR and rec["gstin"] == OWN and rec["source"] == "api"
    assert seen["seen"][0] == (f"/gst/{OWN}", "Bearer test-key")                 # key sent in the header, not the URL


@pytest.mark.parametrize("mode,expected", [("error", "HTTP 503"), ("garbage", "not JSON")])
def test_provider_failures_become_short_messages(gst_server, mode, expected):
    srv, seen = gst_server; seen["mode"] = mode
    rec, err = gst_provider.lookup(api_cfg(srv), OWN)
    assert rec is None and expected in err and "test-key" not in err


def test_provider_unreachable_wrong_fields_and_bad_input(gst_server):
    srv, seen = gst_server
    assert "could not be reached" in gst_provider.lookup(api_cfg(srv, GST_API_URL="http://127.0.0.1:9/{gstin}"), OWN)[1]
    seen["payload"] = {"other": 1}
    assert "expected fields" in gst_provider.lookup(api_cfg(srv), OWN)[1]
    assert "cannot be looked up" in gst_provider.lookup(api_cfg(srv), "bad gstin!")[1] or "not in a form" in gst_provider.lookup(api_cfg(srv), "bad gstin!")[1]


# ============================================================ integration (Flask app)
def cert_file(folder):
    return (io.BytesIO((DOCS / I / folder / "4_gst_certificate.png").read_bytes()), "gst.png")


def register_gst(c, email, folder, gstin=None, **over):
    data = seller_data(email, A_FILES, gstin=gstin or GSTIN_OF[folder], gst_certificate=cert_file(folder), **over)
    return c.post("/seller/register", data=data, content_type="multipart/form-data", follow_redirects=True)


def enter_official(a, pid, **kw):
    d = {"legal_name": "Rohit Sharma (Demo)", "trade_name": "Sunrise Traders (Synthetic)", "constitution": "Proprietorship",
         "principal_address": ADDR, "state": "Karnataka", "status": "Active", "registration_date": "01/04/2024"}
    d.update(kw)
    return a.post(f"/admin/sellers/{pid}/gst/official", data=d, follow_redirects=True)


def gst_of(app, email):
    p = profile_for(app, email)
    return p, (json.loads(qone(app, "SELECT report FROM gst_checks WHERE seller_id=? ORDER BY id DESC LIMIT 1", (p["id"],))["report"])
               if qone(app, "SELECT 1 AS x FROM gst_checks WHERE seller_id=?", (p["id"],)) else None)


def test_registration_form_validates_gstin_role_and_conditional_uploads(client, app):
    def post(**over):
        return client.post("/seller/register", data=seller_data("v@seller.test", A_FILES, **over), content_type="multipart/form-data")
    assert b"Choose your role" in post(seller_role="").data
    assert b"exactly 15 letters and digits" in post(gstin="29ABC").data
    assert b"GST certificate is required" in post(gstin=OWN).data
    assert b"Authorisation letter is required" in post(seller_role="employee").data
    assert b"GST certificate" in client.get("/seller/register").data and b"Your role in the business" in client.get("/seller/register").data
    assert qone(app, "SELECT COUNT(*) AS n FROM users WHERE email='v@seller.test'")["n"] == 0


def test_sellers_without_gstin_are_unaffected(client, app):
    client.post("/seller/register", data=seller_data("nogst@seller.test", A_FILES), content_type="multipart/form-data")
    p = profile_for(app, "nogst@seller.test")
    assert p["verification_status"] == "approved" and p["gst_status"] == "not_provided" and p["gstin"] is None
    assert b"GST registration check" not in client.get("/seller/").data


def test_scenario_1_genuine_seller_end_to_end(client, app):
    register_gst(client, "s1@seller.test", "1_genuine_own_gst")
    p, rep = gst_of(app, "s1@seller.test")
    assert p["gstin"] == GSTIN_OF["1_genuine_own_gst"] and p["seller_role"] == "owner" and p["gst_status"] == "verification_pending"
    assert next(c for c in rep["checks"] if c["key"] == "checksum")["status"] == "pass"
    assert next(c for c in rep["checks"] if c["key"] == "certificate_gstin")["status"] == "pass"
    page = client.get("/seller/").data
    assert b"GST registration check" in page and b"Official check pending" in page
    client.post("/logout"); a = new_client(app); admin_login(a)
    review = a.get(f"/admin/sellers/{p['id']}").data
    for needle in (b"GST ownership verification", b"Official GST record", b"GST taxpayer search", GSTIN_OF["1_genuine_own_gst"].encode(), b"Official check pending"):
        assert needle in review
    r = enter_official(a, p["id"])
    assert b"Official record saved" in r.data and b"Ownership matched" in r.data
    p, rep = gst_of(app, "s1@seller.test")
    assert p["gst_status"] == "matched" and rep["authority"]["state"] == "verified"
    rec = qone(app, "SELECT * FROM gst_official_records WHERE seller_id=?", (p["id"],))
    assert rec["source"] == "admin_entry" and rec["entered_by"] and rec["source_url"].startswith("https://") and rec["retrieved_at"]
    assert qone(app, "SELECT COUNT(*) AS n FROM admin_audit_logs WHERE action='gst_official_record_entered'")["n"] == 1
    assert qone(app, "SELECT COUNT(*) AS n FROM gst_checks WHERE seller_id=?", (p["id"],))["n"] == 2          # history kept
    assert b"Records on file" in a.get(f"/admin/sellers/{p['id']}").data


def test_gst_findings_are_advisory_and_never_change_the_seller_decision(client, app):
    register_gst(client, "adv@seller.test", "2_valid_gst_other_business")
    p, rep = gst_of(app, "adv@seller.test")
    assert p["gst_status"] == "identity_mismatch"                      # certificate alone already shows another business
    assert p["verification_status"] == "approved" and p["admin_decision"] == "auto_approve"      # document match is unchanged
    client.post("/logout"); a = new_client(app); admin_login(a)
    enter_official(a, p["id"], legal_name="Suresh Enterprises (Synthetic)", trade_name="Eastern Electronics (Synthetic)",
                   principal_address="90 Other Road, Bengaluru, Karnataka 560001")
    p2, rep2 = gst_of(app, "adv@seller.test")
    assert p2["gst_status"] == "identity_mismatch" and p2["verification_status"] == "approved"
    assert any(f["code"] == "identity_mismatch" for f in rep2["findings"])
    assert b"Identity mismatch" in a.get(f"/admin/sellers/{p['id']}").data and b"GST issues found" in a.get("/admin/").data
    assert qone(app, "SELECT COUNT(*) AS n FROM seller_profiles WHERE gst_status='identity_mismatch'")["n"] >= 1


def test_scenario_3_invalid_gstin_is_flagged_straight_away(client, app):
    register_gst(client, "s3@seller.test", "3_invalid_gstin")
    p, rep = gst_of(app, "s3@seller.test")
    assert p["gst_status"] == "invalid_gstin" and "check character" in json.dumps(rep).lower()


@pytest.mark.parametrize("folder,official_kw,expected", [
    ("4_same_owner_different_trade_name", dict(trade_name="Moonlight Mobiles (Synthetic)"), "review_required"),
    ("5_wrong_address", dict(principal_address="7 Lake View Road, Mysuru, Karnataka 570001"), "review_required"),
    ("7_certificate_differs_from_official", dict(legal_name="Priya Nair (Demo)", trade_name="Eastern Traders (Synthetic)"), "identity_mismatch")])
def test_scenarios_4_5_7_with_real_ocr_of_the_certificates(client, app, folder, official_kw, expected):
    email = f"{folder[:2].strip('_')}@scenario.test"
    register_gst(client, email, folder)
    p, _ = gst_of(app, email)
    client.post("/logout"); a = new_client(app); admin_login(a)
    enter_official(a, p["id"], **official_kw)
    assert gst_of(app, email)[0]["gst_status"] == expected


def test_scenario_9_lookup_service_unavailable_is_pending_not_fake(app):
    app.config.update(GST_PROVIDER="api", GST_API_URL="http://127.0.0.1:9/gst/{gstin}", GST_API_KEY="k",
                      GST_API_FIELD_MAP=json.dumps({"legal_name": "a", "status": "b"}), GST_API_TIMEOUT=2.0)
    c = new_client(app); register_gst(c, "s9@seller.test", "1_genuine_own_gst")
    p, _ = gst_of(app, "s9@seller.test")
    a = new_client(app); admin_login(a)
    assert b"Look up through the GST API" in a.get(f"/admin/sellers/{p['id']}").data
    r = a.post(f"/admin/sellers/{p['id']}/gst/lookup", follow_redirects=True)
    assert b"not marked as fake" in r.data and b"could not be reached" in r.data
    p2, rep = gst_of(app, "s9@seller.test")
    assert p2["gst_status"] == "verification_pending" and p2["verification_status"] == "approved"
    assert rep["lookup_error"] and qone(app, "SELECT COUNT(*) AS n FROM admin_audit_logs WHERE action='gst_api_lookup_failed'")["n"] == 1


def test_api_lookup_success_saves_a_record_and_rechecks(app, gst_server):
    srv, _ = gst_server
    app.config.update(api_cfg(srv))
    c = new_client(app); register_gst(c, "api@seller.test", "1_genuine_own_gst")
    p, _ = gst_of(app, "api@seller.test")
    a = new_client(app); admin_login(a)
    r = a.post(f"/admin/sellers/{p['id']}/gst/lookup", follow_redirects=True)
    assert b"Official record fetched" in r.data
    p, rep = gst_of(app, "api@seller.test")
    assert p["gst_status"] == "matched"
    assert qone(app, "SELECT source FROM gst_official_records WHERE seller_id=?", (p["id"],))["source"] == "api"
    assert qone(app, "SELECT COUNT(*) AS n FROM admin_audit_logs WHERE action='gst_api_lookup'")["n"] == 1


def test_scenario_10_employee_registers_a_company_with_authorisation_letter(client, app):
    base = DOCS / I / "10_employee_for_company"
    f = lambda n, name: (io.BytesIO((base / n).read_bytes()), name)
    data = dict(FORM_A, email="emp@company.test", name="Punith Gowda (Demo)", business_name="Sunrise Traders Private Limited (Synthetic)",
                registration_number="DEMO-REG-3010", business_type="Private limited company", seller_role="employee",
                gstin=GSTIN_OF["10_employee_for_company"],
                business_registration=f("1_business_registration.png", "r.png"), identity=f("2_identity.png", "i.png"),
                supporting=f("3_supporting_tax.png", "t.png"), gst_certificate=f("4_gst_certificate.png", "g.png"),
                authorization=f("5_authorization_letter.png", "a.png"))
    client.post("/seller/register", data=data, content_type="multipart/form-data")
    p, rep = gst_of(app, "emp@company.test")
    assert p["seller_role"] == "employee" and p["gst_status"] == "verification_pending"
    assert qone(app, "SELECT COUNT(*) AS n FROM seller_documents WHERE seller_id=? AND category='authorization' AND ocr_status='done'", (p["id"],))["n"] == 1
    a = new_client(app); admin_login(a)
    enter_official(a, p["id"], legal_name="Sunrise Traders Private Limited (Synthetic)", trade_name="Sunrise Traders (Synthetic)",
                   constitution="Private Limited Company")
    p, rep = gst_of(app, "emp@company.test")
    assert p["gst_status"] == "authority_needed" and rep["authority"]["state"] == "evidence_provided"
    assert "identity_mismatch" not in {f["code"] for f in rep["findings"]}
    page = a.get(f"/admin/sellers/{p['id']}").data
    assert b"Authority to be confirmed" in page and b"Authorisation letter provided" in page


def test_same_gstin_on_two_seller_accounts_is_flagged(client, app):
    register_gst(client, "dup1@seller.test", "1_genuine_own_gst", business_name="First GST Shop", registration_number="DEMO-REG-6001")
    client.post("/logout")
    c2 = new_client(app); register_gst(c2, "dup2@seller.test", "1_genuine_own_gst", business_name="Second GST Shop", registration_number="DEMO-REG-6002")
    assert gst_of(app, "dup2@seller.test")[0]["gst_status"] == "gstin_in_use"


def test_gst_failure_cannot_undo_the_document_decision(client, app, monkeypatch):
    from services import gst_ownership
    monkeypatch.setattr(gst_ownership, "run_check", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    register_gst(client, "iso@seller.test", "1_genuine_own_gst")
    p = profile_for(app, "iso@seller.test")
    assert p["verification_status"] == "approved" and p["gst_status"] == "processing_failed"


def test_official_record_form_validation_and_access(client, app):
    register_gst(client, "val@seller.test", "1_genuine_own_gst")
    p = profile_for(app, "val@seller.test")
    a = new_client(app); admin_login(a)
    assert b"legal name or the trade name" in enter_official(a, p["id"], legal_name="", trade_name="").data
    assert b"registration status" in enter_official(a, p["id"], status="").data
    assert b"must start with https" in enter_official(a, p["id"], source_url="http://evil.test/x").data
    assert qone(app, "SELECT COUNT(*) AS n FROM gst_official_records")["n"] == 0
    assert b"No GST API is configured" in a.post(f"/admin/sellers/{p['id']}/gst/lookup", follow_redirects=True).data
    for who in ("customer@demo.trustcart.local", "seller1@demo.trustcart.local"):
        c = new_client(app); login(c, who)
        for path in ("official", "lookup", "recheck"):
            assert c.post(f"/admin/sellers/{p['id']}/gst/{path}", data={"status": "Active", "legal_name": "x"}).status_code == 403
    assert new_client(app).post(f"/admin/sellers/{p['id']}/gst/recheck").status_code == 302
    nogst = profile_for(app, "seller1@demo.trustcart.local")
    assert b"did not give a GSTIN" in enter_official(a, nogst["id"]).data


def test_resubmission_can_add_a_gstin_and_certificate(client, app):
    client.post("/seller/register", data=seller_data("late@seller.test", ("B_mismatch/1_business_registration.png", "B_mismatch/2_identity.png", "B_mismatch/3_supporting_tax.png")),
                content_type="multipart/form-data")                             # auto-rejected, so it may resubmit
    assert profile_for(app, "late@seller.test")["verification_status"] == "rejected"

    def base():                      # fresh file objects for every request
        return {"business_name": FORM_A["business_name"], "address": FORM_A["address"], "business_type": "Sole proprietorship",
                "registration_number": "DEMO-REG-1001", "seller_role": "owner", "gstin": GSTIN_OF["1_genuine_own_gst"],
                "business_registration": (io.BytesIO((DOCS / A_FILES[0]).read_bytes()), "r.png"),
                "identity": (io.BytesIO((DOCS / A_FILES[1]).read_bytes()), "i.png"),
                "supporting": (io.BytesIO((DOCS / A_FILES[2]).read_bytes()), "t.pdf")}
    assert b"GST certificate is required" in client.post("/seller/resubmit", data=base(), content_type="multipart/form-data").data
    client.post("/seller/resubmit", data=dict(base(), gst_certificate=cert_file("1_genuine_own_gst")), content_type="multipart/form-data")
    p, rep = gst_of(app, "late@seller.test")
    assert p["gstin"] == GSTIN_OF["1_genuine_own_gst"] and p["gst_status"] == "verification_pending" and p["verification_status"] == "approved"
