"""Camera-first scan page (no paste option) and reports about wrong, missing or misleading QR codes."""
import io
import re

import pytest

from tests.conftest import DOCS, QRS, admin_login, login, new_client, q, qone
from tests.flow import PNG, full_packed_order


@pytest.fixture()
def cc(app):
    c = app.test_client(); login(c, "customer@demo.trustcart.local"); return c


def upload(c, path_or_bytes, name="x.png"):
    data = path_or_bytes if isinstance(path_or_bytes, bytes) else path_or_bytes.read_bytes()
    return c.post("/verify/upload", data={"image": (io.BytesIO(data), name)}, content_type="multipart/form-data", follow_redirects=True)


def issue_form(**over):
    d = {"issue_type": "no_qr_found", "description": "The package arrived with no QR label at all.", "order_ref": "", "scan_detail": ""}
    d.update(over)
    return d


# ---------------------------------------------------------------- scan page
def test_scan_page_is_camera_first_with_upload_and_no_paste_option(client):
    html = client.get("/verify").data.decode()
    assert "Scan with your camera" in html and 'id="start-scan"' in html and 'id="video"' in html
    assert "Upload a QR photo" in html and 'name="image"' in html
    # the paste-a-link-or-code section is gone
    for gone in ("Paste a link", "Verification link or code", 'id="payload"', 'type="text"'):
        assert gone not in html, gone
    # the only 'payload' field is the hidden one the camera scanner fills in
    assert len(re.findall(r'name="payload"', html)) == 1 and 'type="hidden" name="payload"' in html


def test_scanner_library_is_served_locally_not_from_a_cdn(client):
    html = client.get("/verify").data.decode()
    assert "cdnjs" not in html and "unpkg" not in html and "jsdelivr" not in html
    assert "/static/js/jsQR.js" in html and "/static/js/scan.js" in html
    lib = client.get("/static/js/jsQR.js")
    assert lib.status_code == 200 and b"jsQR" in lib.data and len(lib.data) > 100_000
    js = client.get("/static/js/scan.js").data.decode()
    for needle in ("getUserMedia", "BarcodeDetector", "isSecureContext", "NotAllowedError", "NotFoundError", "NotReadableError",
                   "facingMode", "enumerateDevices"):
        assert needle in js, needle
    assert client.get("/static/js/jsQR.LICENSE.txt").status_code == 200


def test_camera_is_allowed_for_this_site_by_the_permissions_policy(client):
    policy = client.get("/verify").headers["Permissions-Policy"]
    assert "camera=(self)" in policy


def test_camera_scanner_result_is_posted_to_the_server_and_verified(app, cc):
    """What the browser submits after the camera reads a QR code."""
    from services import qr_service
    text = qr_service.decode_image((QRS / "1_valid_order_token.png").read_bytes())
    r = cc.post("/verify/lookup", data={"payload": text}, follow_redirects=True)
    assert b"Code verified" in r.data and b"TC-DEMO-0001" in r.data


# ------------------------------------------- failures offer a report button
@pytest.mark.parametrize("img,kind,text", [
    ("5_wrong_website.png", "wrong_website", b"different website"),
    ("6_plain_text_not_a_url.png", "code_not_recognised", b"not a TrustCart verification code")])
def test_wrong_codes_offer_a_prefilled_report(cc, img, kind, text):
    r = upload(cc, QRS / img)
    assert text in r.data and b"Report this issue" in r.data
    assert f"issue={kind}".encode() in r.data
    assert b"That scan didn" not in cc.get("/verify").data                    # shown once, then cleared


def test_camera_does_not_restart_by_itself_after_a_failed_scan(client, cc):
    """Regression: auto-starting the camera after a rejected code made it re-scan the same wrong QR in a loop."""
    assert 'data-autostart="1"' in client.get("/verify").data.decode()            # normal visit: starts straight away
    page = upload(cc, QRS / "5_wrong_website.png").data.decode()                  # lands on the scanner page after a rejection
    assert 'data-autostart="0"' in page and "Press Start camera to try again." in page
    assert 'data-autostart="1"' in cc.get("/verify").data.decode()                # the notice is shown once


def test_missed_qr_offers_report_with_no_qr_found(cc):
    r = upload(cc, DOCS / "A_approval_match/1_business_registration.png")
    assert b"No QR code could be found" in r.data and b"Report this issue" in r.data and b"issue=no_qr_found" in r.data


def test_bad_file_upload_is_offered_a_report_too(cc):
    r = upload(cc, b"not an image", "x.txt")
    assert b"Report this issue" in r.data and b"issue=qr_unreadable" in r.data


def test_unknown_token_page_offers_a_report(cc):
    r = cc.get("/verify/this-token-does-not-exist-zzzzzzzzzzzzzzzz")
    assert r.status_code == 404 and b"Report this wrong or misleading code" in r.data and b"issue=code_not_recognised" in r.data


def test_other_customers_code_and_revoked_code_offer_reports(app, cc):
    r = upload(cc, QRS / "2_second_valid_order_token.png")
    assert b"different account" in r.data and b"issue=belongs_to_other" in r.data
    r = upload(cc, QRS / "3_cancelled_order_token.png")
    assert b"no longer valid" in r.data and b"issue=misleading_label" in r.data


# ------------------------------------------------------------ the report form
def test_report_form_requires_login_and_customer(client, app):
    assert client.get("/verify/report-issue").status_code == 302
    login(client, "seller1@demo.trustcart.local")
    assert client.get("/verify/report-issue").status_code == 403


def test_form_is_prefilled_from_the_failed_scan(cc):
    page = cc.get("/verify/report-issue?issue=wrong_website&detail=scanned+text+starts").data.decode()
    assert re.search(r'value="wrong_website"\s+selected', page) and "scanned text starts" in page
    for label in ("I could not find a QR code", "opens a different website", "looks fake or misleading"):
        assert label in page


def test_submit_report_without_an_order_and_follow_it(app, cc):
    r = cc.post("/verify/report-issue", data=issue_form(issue_type="wrong_website", scan_detail="scanned text starts: 'https://example.com/x'"))
    assert r.status_code == 302
    rep = qone(app, "SELECT * FROM qr_issue_reports")
    ref = f"QI-{rep['id']:05d}"
    assert rep["issue_type"] == "wrong_website" and rep["status"] == "submitted" and rep["order_id"] is None
    assert ref.encode() in cc.get(r.headers["Location"]).data and ref.encode() in cc.get("/reports").data
    assert b"QR code problems" in cc.get("/reports").data
    assert qone(app, "SELECT COUNT(*) AS n FROM verification_events WHERE event_type='qr_issue_reported'")["n"] == 1
    admin_msgs = [n["message"] for n in q(app, "SELECT n.message FROM notifications n JOIN users u ON u.id=n.user_id WHERE u.role='admin'")]
    assert any(ref in m for m in admin_msgs)


def test_report_can_link_to_the_customers_own_order_and_include_a_photo(app, cc):
    pid, _ = full_packed_order(app)
    r = cc.post("/verify/report-issue", data=dict(issue_form(issue_type="misleading_label", order_ref=pid,
                description="The label on the box shows a different order number than my email."),
                photo=(io.BytesIO(PNG), "label.png")), content_type="multipart/form-data")
    rep = qone(app, "SELECT * FROM qr_issue_reports")
    assert rep["order_id"] and rep["evidence_path"]
    assert cc.get(f"/reports/qr-evidence/{rep['id']}").status_code == 200
    assert b"Photo you attached" in cc.get(f"/qr-issues/{rep['id']}").data


def test_report_validation(app, cc):
    r = cc.post("/verify/report-issue", data=issue_form(issue_type="bogus", description="short"))
    assert b"Choose what went wrong" in r.data and b"at least 10 characters" in r.data
    other = new_client(app); login(other, "customer2@demo.trustcart.local")
    pid, _ = full_packed_order(app)                                           # belongs to customer@, not customer2
    assert b"could not find that order" in other.post("/verify/report-issue", data=issue_form(order_ref=pid)).data
    assert b"JPG or PNG" in cc.post("/verify/report-issue", data=dict(issue_form(), photo=(io.BytesIO(b"MZ"), "bad.exe")),
                                     content_type="multipart/form-data").data
    assert b"does not match its extension" in cc.post("/verify/report-issue", data=dict(issue_form(), photo=(io.BytesIO(b"text"), "fake.png")),
                                                       content_type="multipart/form-data").data
    assert qone(app, "SELECT COUNT(*) AS n FROM qr_issue_reports")["n"] == 0


def test_report_and_photo_privacy(app, cc):
    cc.post("/verify/report-issue", data=dict(issue_form(), photo=(io.BytesIO(PNG), "p.png")), content_type="multipart/form-data")
    rid = qone(app, "SELECT id FROM qr_issue_reports")["id"]
    other = new_client(app); login(other, "customer2@demo.trustcart.local")
    assert other.get(f"/qr-issues/{rid}").status_code == 404 and other.get(f"/reports/qr-evidence/{rid}").status_code == 404
    seller = new_client(app); login(seller, "seller1@demo.trustcart.local")
    assert seller.get(f"/reports/qr-evidence/{rid}").status_code == 404 and seller.get(f"/admin/qr-issues/{rid}").status_code == 403
    assert new_client(app).get(f"/reports/qr-evidence/{rid}").status_code == 302
    a = new_client(app); admin_login(a)
    assert a.get(f"/reports/qr-evidence/{rid}").status_code == 200


def test_admin_reviews_and_resolves_qr_problem_reports(app, cc):
    cc.post("/verify/report-issue", data=issue_form(description="The QR on my parcel opens a strange website."))
    rid = qone(app, "SELECT id FROM qr_issue_reports")["id"]
    a = new_client(app); admin_login(a)
    assert f"QI-{rid:05d}".encode() in a.get("/admin/qr-issues").data and f"QI-{rid:05d}".encode() in a.get("/admin/qr-issues?status=submitted").data
    assert b"strange website" in a.get(f"/admin/qr-issues/{rid}").data
    dash = a.get("/admin/").data
    assert b"QR problem reports" in dash and b"Open QR problems" in dash
    a.post(f"/admin/qr-issues/{rid}/update", data={"status": "under_review"})
    assert qone(app, "SELECT status FROM qr_issue_reports")["status"] == "under_review"
    assert b"record what you found" in a.post(f"/admin/qr-issues/{rid}/update", data={"status": "resolved"}, follow_redirects=True).data
    a.post(f"/admin/qr-issues/{rid}/update", data={"status": "resolved", "resolution_notes": "Label reprinted and the seller was warned."})
    done = qone(app, "SELECT * FROM qr_issue_reports")
    assert done["status"] == "resolved" and done["reviewed_by"]
    assert b"Label reprinted" in cc.get(f"/qr-issues/{rid}").data and f"QI-{rid:05d}".encode() in cc.get("/notifications").data
    assert qone(app, "SELECT COUNT(*) AS n FROM admin_audit_logs WHERE action LIKE 'qr_issue_%'")["n"] == 2
    assert qone(app, "SELECT COUNT(*) AS n FROM verification_events WHERE event_type='qr_issue_reported'")["n"] == 1


def test_only_admins_manage_qr_issue_reports(app, cc):
    cc.post("/verify/report-issue", data=issue_form())
    rid = qone(app, "SELECT id FROM qr_issue_reports")["id"]
    assert cc.get("/admin/qr-issues").status_code == 403
    assert cc.post(f"/admin/qr-issues/{rid}/update", data={"status": "dismissed", "resolution_notes": "nope nope"}).status_code == 403
    assert new_client(app).get("/admin/qr-issues").status_code == 302


def test_decoder_reads_every_freshly_generated_code(tmp_path):
    """Regression: OpenCV's default detector missed about 1 in 200 clean codes (it made some tests flaky)."""
    from services import qr_service
    png = tmp_path / "q.png"
    for _ in range(300):
        url = qr_service.verify_url("http://127.0.0.1:5000", qr_service.new_token())
        qr_service.make_qr_png(url, str(png))
        assert qr_service.decode_image(png.read_bytes()) == url, url
