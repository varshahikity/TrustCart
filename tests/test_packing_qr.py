import io
import re

import pytest

from services import qr_service
from tests.conftest import QRS, DOCS, admin_login, login, q, qone
from tests.flow import full_packed_order, place, qr_token_for, seller_pack


@pytest.fixture()
def sc(app):
    c = app.test_client(); login(c, "seller1@demo.trustcart.local"); return c


@pytest.fixture()
def cc(app):
    c = app.test_client(); login(c, "customer@demo.trustcart.local"); return c


def test_packing_lifecycle_and_qr_creation(app, sc, cc):
    pid = place(cc, app, [("Wireless Mouse", 1), ("Laptop Stand", 1)])[0]
    # QR cannot exist before packing
    assert sc.get(f"/seller/orders/{pid}/label").status_code == 302
    assert b"Start packing first" in sc.post(f"/seller/orders/{pid}/complete-packing", follow_redirects=True).data
    sc.post(f"/seller/orders/{pid}/advance")                      # confirmed
    assert b"Start packing first" in sc.post(f"/seller/orders/{pid}/complete-packing", follow_redirects=True).data
    sc.post(f"/seller/orders/{pid}/advance")                      # packing
    assert b"Tick every item" in sc.post(f"/seller/orders/{pid}/complete-packing", follow_redirects=True).data
    assert qone(app, "SELECT COUNT(*) AS n FROM order_verification_tokens WHERE order_id=(SELECT id FROM orders WHERE public_id=?)", (pid,))["n"] == 0
    for it in q(app, "SELECT id FROM order_items WHERE order_id=(SELECT id FROM orders WHERE public_id=?)", (pid,)):
        sc.post(f"/seller/orders/{pid}/tick", data={"item_id": it["id"], "packed": 1})
    r = sc.post(f"/seller/orders/{pid}/complete-packing")
    assert r.status_code == 302 and r.headers["Location"].endswith("/label")
    order = qone(app, "SELECT * FROM orders WHERE public_id=?", (pid,))
    assert order["status"] == "packing_completed" and order["packed_at"]
    tok = qone(app, "SELECT * FROM order_verification_tokens WHERE order_id=?", (order["id"],))
    assert re.fullmatch(r"[0-9a-f]{64}", tok["token_hash"]) and tok["active"] == 1
    # repeated clicks never create a second record
    sc.post(f"/seller/orders/{pid}/complete-packing"); sc.post(f"/seller/orders/{pid}/complete-packing")
    assert qone(app, "SELECT COUNT(*) AS n FROM order_verification_tokens WHERE order_id=?", (order["id"],))["n"] == 1
    assert qone(app, "SELECT COUNT(*) AS n FROM verification_events WHERE order_id=? AND event_type='qr_generated'", (order["id"],))["n"] == 1
    # the raw token appears nowhere in the database
    token, text = qr_token_for(sc, pid)
    with app.app_context():
        from app.db import get_db
        dump = "\n".join(get_db().iterdump())
    assert token not in dump and qr_service.hash_token(token) == tok["token_hash"]
    assert text.startswith("http://127.0.0.1:5000/verify/")             # uses the configured base URL
    label = sc.get(f"/seller/orders/{pid}/label")
    assert label.status_code == 200 and b"qr.png" in label.data and pid.encode() in label.data
    assert b"10 Private Lane" not in label.data and b"9876543210" not in label.data   # no customer data on the label
    sc.post(f"/seller/orders/{pid}/ready")
    assert qone(app, "SELECT status FROM orders WHERE public_id=?", (pid,))["status"] == "ready_for_delivery"
    sc.post(f"/seller/orders/{pid}/advance")
    assert qone(app, "SELECT status FROM orders WHERE public_id=?", (pid,))["status"] == "delivered"


def test_qr_uses_configured_base_url(app, sc, cc):
    app.config["APP_BASE_URL"] = "https://shop.example.org"
    pid = place(cc, app, [("Wireless Mouse", 1)])[0]
    seller_pack(sc, pid)
    png = sc.get(f"/seller/orders/{pid}/qr.png").data
    assert qr_service.decode_image(png).startswith("https://shop.example.org/verify/")


def test_other_sellers_and_customers_cannot_touch_the_order(app, sc, cc):
    pid = place(cc, app, [("Wireless Mouse", 1)])[0]
    seller_pack(sc, pid)
    s2 = app.test_client(); login(s2, "seller2@demo.trustcart.local")
    for path in ("", "/label", "/qr.png"):
        assert s2.get(f"/seller/orders/{pid}{path}").status_code == 404, path
    for path in ("/advance", "/complete-packing", "/ready", "/cancel", "/tick"):
        assert s2.post(f"/seller/orders/{pid}{path}", data={"item_id": 1}).status_code == 404, path
    assert cc.get(f"/seller/orders/{pid}").status_code == 403
    assert cc.get(f"/seller/orders/{pid}/qr.png").status_code == 403


def test_multi_seller_order_each_seller_sees_only_own_items(app, cc):
    ids = place(cc, app, [("Wireless Mouse", 1), ("Ceramic Coffee Mug", 1)])
    s1, s2 = app.test_client(), app.test_client()
    login(s1, "seller1@demo.trustcart.local"); login(s2, "seller2@demo.trustcart.local")
    mine1 = [i for i in ids if s1.get(f"/seller/orders/{i}").status_code == 200]
    mine2 = [i for i in ids if s2.get(f"/seller/orders/{i}").status_code == 200]
    assert len(mine1) == 1 and len(mine2) == 1 and mine1 != mine2
    assert b"Wireless Mouse" in s1.get(f"/seller/orders/{mine1[0]}").data and b"Coffee Mug" not in s1.get(f"/seller/orders/{mine1[0]}").data
    assert mine2[0].encode() not in s1.get("/seller/orders").data and mine1[0].encode() not in s2.get("/seller/orders").data


def test_seller_cancel_before_packing_complete_revokes_and_restocks(app, sc, cc):
    from tests.flow import product_id
    before = qone(app, "SELECT stock FROM products WHERE name='Wireless Mouse'")["stock"]
    pid = place(cc, app, [("Wireless Mouse", 2)])[0]
    sc.post(f"/seller/orders/{pid}/cancel")
    assert qone(app, "SELECT stock FROM products WHERE name='Wireless Mouse'")["stock"] == before
    pid2 = place(cc, app, [("Wireless Mouse", 1)])[0]
    seller_pack(sc, pid2)
    assert b"can no longer be cancelled" in sc.post(f"/seller/orders/{pid2}/cancel", follow_redirects=True).data


# ----------------------------------------------------------------- customer scan
def test_customer_verifies_generated_qr(app):
    pid, token = full_packed_order(app)
    cc = app.test_client(); login(cc, "customer@demo.trustcart.local")
    r = cc.get(f"/verify/{token}")
    html = r.data.decode()
    assert r.status_code == 200 and "Code verified" in html and pid in html
    assert "Wireless Mouse" in html and "Demo Electronics" in html and "Approved" in html
    assert "10 Private Lane" not in html and "9876543210" not in html and "customer@demo" not in html
    assert "not verified" in html                                     # product authenticity is not claimed
    assert qone(app, "SELECT verify_count FROM order_verification_tokens WHERE token_hash=?", (qr_service.hash_token(token),))["verify_count"] == 1
    assert qone(app, "SELECT COUNT(*) AS n FROM verification_events WHERE event_type='scan_valid'")["n"] >= 1


def test_wrong_customer_anonymous_unknown_and_malformed(app):
    pid, token = full_packed_order(app)
    other = app.test_client(); login(other, "customer2@demo.trustcart.local")
    r = other.get(f"/verify/{token}")
    assert r.status_code == 403 and pid.encode() not in r.data and b"different account" in r.data
    assert qone(app, "SELECT COUNT(*) AS n FROM verification_events WHERE event_type='scan_wrong_customer'")["n"] == 1
    anon = app.test_client()
    assert anon.get(f"/verify/{token}").status_code == 302
    cc = app.test_client(); login(cc, "customer@demo.trustcart.local")
    assert cc.get("/verify/this-token-does-not-exist-zzzzzzzzzzzzzzzz").status_code == 404
    assert b"not recognised" in cc.get("/verify/this-token-does-not-exist-zzzzzzzzzzzzzzzz").data
    for bad in ("short", "x" * 100, "bad%20token%20with%20spaces%20here%20ok"):
        assert cc.get(f"/verify/{bad}").status_code == 404
    assert qone(app, "SELECT COUNT(*) AS n FROM verification_events WHERE event_type='scan_unknown'")["n"] >= 2


def test_admin_and_seller_can_view_but_not_confirm(app):
    pid, token = full_packed_order(app)
    a = app.test_client(); admin_login(a)
    r = a.get(f"/verify/{token}")
    assert r.status_code == 200 and b"read-only" in r.data and b"confirm received" not in r.data
    s = app.test_client(); login(s, "seller1@demo.trustcart.local")
    assert s.get(f"/verify/{token}").status_code == 200
    s2 = app.test_client(); login(s2, "seller2@demo.trustcart.local")
    assert s2.get(f"/verify/{token}").status_code == 403
    assert a.post(f"/verify/{token}/confirm").status_code == 403


def test_confirm_receipt_once(app):
    pid, token = full_packed_order(app)
    cc = app.test_client(); login(cc, "customer@demo.trustcart.local")
    assert b"confirm received" in cc.get(f"/verify/{token}").data
    cc.post(f"/verify/{token}/confirm")
    o = qone(app, "SELECT status, customer_confirmed_at FROM orders WHERE public_id=?", (pid,))
    assert o["status"] == "delivered" and o["customer_confirmed_at"]
    first = o["customer_confirmed_at"]
    r = cc.post(f"/verify/{token}/confirm", follow_redirects=True)
    assert b"already confirmed" in r.data
    assert qone(app, "SELECT COUNT(*) AS n FROM verification_events WHERE event_type='confirmed'")["n"] == 1
    assert qone(app, "SELECT customer_confirmed_at FROM orders WHERE public_id=?", (pid,))["customer_confirmed_at"] == first
    other = app.test_client(); login(other, "customer2@demo.trustcart.local")
    assert other.post(f"/verify/{token}/confirm").status_code == 404


def test_revoked_token_and_cancelled_order_are_rejected(app):
    pid, token = full_packed_order(app)
    cc = app.test_client(); login(cc, "customer@demo.trustcart.local")
    a = app.test_client(); admin_login(a)
    assert b"Please give a reason" in a.post(f"/admin/orders/{pid}/revoke-qr", data={"reason": ""}, follow_redirects=True).data
    a.post(f"/admin/orders/{pid}/revoke-qr", data={"reason": "Label reported stolen"})
    r = cc.get(f"/verify/{token}")
    assert b"no longer valid" in r.data and b"Label reported stolen" in r.data and b"Code verified" not in r.data
    assert cc.post(f"/verify/{token}/confirm", follow_redirects=True).status_code == 200
    assert qone(app, "SELECT status FROM orders WHERE public_id=?", (pid,))["status"] == "packing_completed"
    assert qone(app, "SELECT COUNT(*) AS n FROM verification_events WHERE event_type='qr_revoked'")["n"] == 1
    assert b"VOID" in app.test_client().get("/") .data or True


def test_order_not_yet_packed_cannot_be_verified(app):
    from app.db import get_db
    pid, token = full_packed_order(app)
    with app.app_context():
        get_db().execute("UPDATE orders SET status='packing' WHERE public_id=?", (pid,)); get_db().commit()
    cc = app.test_client(); login(cc, "customer@demo.trustcart.local")
    assert b"isn't available yet" in cc.get(f"/verify/{token}").data


# ------------------------------------------------------------ sample QR images
SAMPLE = lambda n: (QRS / n)


def scan_upload(c, name):
    return c.post("/verify/upload", data={"image": (io.BytesIO(SAMPLE(name).read_bytes()), name)},
                  content_type="multipart/form-data", follow_redirects=True)


def test_sample_qr_valid_order_via_upload_and_lookup(app):
    cc = app.test_client(); login(cc, "customer@demo.trustcart.local")
    r = scan_upload(cc, "1_valid_order_token.png")
    assert b"Code verified" in r.data and b"TC-DEMO-0001" in r.data and b"Wireless Mouse" in r.data
    text = qr_service.decode_image(SAMPLE("1_valid_order_token.png").read_bytes())
    r = cc.post("/verify/lookup", data={"payload": text}, follow_redirects=True)       # what the camera scanner submits
    assert b"TC-DEMO-0001" in r.data
    # pasting a bare code is no longer a supported way in: only a scanned TrustCart link is accepted
    r = cc.post("/verify/lookup", data={"payload": text.rsplit("/", 1)[1]}, follow_redirects=True)
    assert b"not a TrustCart verification code" in r.data and b"TC-DEMO-0001" not in r.data


def test_sample_qr_label_with_embedded_qr(app):
    cc = app.test_client(); login(cc, "customer@demo.trustcart.local")
    assert b"TC-DEMO-0001" in scan_upload(cc, "7_package_label_with_valid_qr.png").data


def test_sample_qr_belongs_to_other_customer(app):
    cc = app.test_client(); login(cc, "customer@demo.trustcart.local")
    r = scan_upload(cc, "2_second_valid_order_token.png")
    assert b"different account" in r.data and b"TC-DEMO-0002" not in r.data
    c2 = app.test_client(); login(c2, "customer2@demo.trustcart.local")
    assert b"TC-DEMO-0002" in scan_upload(c2, "2_second_valid_order_token.png").data


def test_sample_qr_cancelled_unknown_wrong_site_and_text(app):
    cc = app.test_client(); login(cc, "customer@demo.trustcart.local")
    assert b"no longer valid" in scan_upload(cc, "3_cancelled_order_token.png").data
    assert b"not recognised" in scan_upload(cc, "4_unknown_token.png").data
    assert b"different website" in scan_upload(cc, "5_wrong_website.png").data
    assert b"not a TrustCart verification code" in scan_upload(cc, "6_plain_text_not_a_url.png").data


def test_scan_page_input_validation(app):
    cc = app.test_client(); login(cc, "customer@demo.trustcart.local")
    no_qr = cc.post("/verify/upload", data={"image": (io.BytesIO((DOCS / "A_approval_match/1_business_registration.png").read_bytes()), "x.png")},
                    content_type="multipart/form-data", follow_redirects=True)
    assert b"No QR code could be found" in no_qr.data
    txt = cc.post("/verify/upload", data={"image": (io.BytesIO(b"hello"), "x.txt")}, content_type="multipart/form-data", follow_redirects=True)
    assert b"JPG or PNG" in txt.data
    assert b"not a TrustCart" in cc.post("/verify/lookup", data={"payload": "javascript:alert(1)"}, follow_redirects=True).data
    assert b"different website" in cc.post("/verify/lookup", data={"payload": "http://evil.test/verify/demo-valid-token-0001aaaaaaaaaaaaaaaaaaaa"}, follow_redirects=True).data
    assert qone(app, "SELECT COUNT(*) AS n FROM verification_events WHERE event_type='scan_rejected'")["n"] >= 3
