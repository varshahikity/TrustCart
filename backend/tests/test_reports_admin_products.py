import io

import pytest

from tests.conftest import admin_login, login, q, qone, register_seller, profile_for
from tests.flow import PNG, full_packed_order, place


def report_form(**over):
    d = {"category": "wrong_product", "description": "The box contains a different mouse model than ordered.",
         "evidence": [(io.BytesIO(PNG), "box.png"), (io.BytesIO(PNG), "label.png")]}
    d.update(over)
    return d


def submit_report(c, pid, **over):
    return c.post(f"/reports/new/{pid}", data=report_form(**over), content_type="multipart/form-data", follow_redirects=False)


# ------------------------------------------------------------------ reports
def test_report_requires_packed_order(app):
    cc = app.test_client(); login(cc, "customer@demo.trustcart.local")
    pid = place(cc, app, [("Wireless Mouse", 1)])[0]
    r = cc.get(f"/reports/new/{pid}", follow_redirects=True)
    assert b"once the seller has finished packing" in r.data


def test_report_lifecycle_with_evidence_and_resolution(app):
    pid, token = full_packed_order(app)
    cc = app.test_client(); login(cc, "customer@demo.trustcart.local")
    assert b"Report a mismatch" in cc.get(f"/verify/{token}").data
    r = submit_report(cc, pid)
    assert r.status_code == 302
    rep = qone(app, "SELECT * FROM mismatch_reports")
    ref = f"MR-{rep['id']:05d}"
    assert rep["status"] == "submitted" and rep["category"] == "wrong_product"
    assert qone(app, "SELECT COUNT(*) AS n FROM report_evidence")["n"] == 2
    assert qone(app, "SELECT status FROM orders WHERE public_id=?", (pid,))["status"] == "mismatch_reported"
    assert ref.encode() in cc.get(r.headers["Location"]).data and ref.encode() in cc.get("/reports").data
    # a second report for the same order opens the existing one instead
    again = submit_report(cc, pid)
    assert again.headers["Location"].endswith(f"/reports/{rep['id']}")
    assert qone(app, "SELECT COUNT(*) AS n FROM mismatch_reports")["n"] == 1
    # the verification page offers the open report rather than a new one
    assert b"View your open report" in cc.get(f"/verify/{token}").data

    ev = qone(app, "SELECT id FROM report_evidence LIMIT 1")["id"]
    assert cc.get(f"/reports/evidence/{ev}").status_code == 200
    other = app.test_client(); login(other, "customer2@demo.trustcart.local")
    assert other.get(f"/reports/evidence/{ev}").status_code == 404 and other.get(f"/reports/{rep['id']}").status_code == 404
    s = app.test_client(); login(s, "seller1@demo.trustcart.local")
    assert s.get(f"/reports/evidence/{ev}").status_code == 200                 # seller of that order
    s2 = app.test_client(); login(s2, "seller2@demo.trustcart.local")
    assert s2.get(f"/reports/evidence/{ev}").status_code == 404
    assert app.test_client().get(f"/reports/evidence/{ev}").status_code == 302

    a = app.test_client(); admin_login(a)
    page = a.get(f"/admin/reports/{rep['id']}").data
    assert b"different mouse model" in page and b"Evidence photo" in page and a.get(f"/reports/evidence/{ev}").status_code == 200
    assert ref.encode() in a.get("/admin/reports?status=submitted").data
    a.post(f"/admin/reports/{rep['id']}/update", data={"status": "under_review"})
    assert qone(app, "SELECT status FROM mismatch_reports")["status"] == "under_review"
    assert b"investigation result" in a.post(f"/admin/reports/{rep['id']}/update", data={"status": "resolved"}, follow_redirects=True).data
    assert qone(app, "SELECT status FROM mismatch_reports")["status"] == "under_review"
    a.post(f"/admin/reports/{rep['id']}/update", data={"status": "resolved", "resolution_notes": "Seller shipped the wrong model; replacement sent."})
    done = qone(app, "SELECT * FROM mismatch_reports")
    assert done["status"] == "resolved" and done["reviewed_by"]
    assert b"replacement sent" in cc.get(f"/reports/{rep['id']}").data
    assert ref.encode() in cc.get("/notifications").data
    assert qone(app, "SELECT COUNT(*) AS n FROM admin_audit_logs WHERE action LIKE 'report_%'")["n"] == 2
    # seller sees it on their order, admin sees the QR/mismatch events
    assert ref.encode() in s.get(f"/seller/orders/{pid}").data
    assert b"mismatch reported" in a.get(f"/admin/orders/{pid}").data


def test_report_validation(app):
    pid, _ = full_packed_order(app)
    cc = app.test_client(); login(cc, "customer@demo.trustcart.local")
    r = cc.post(f"/reports/new/{pid}", data={"category": "bogus", "description": "short"}, content_type="multipart/form-data")
    assert b"Choose what does not match" in r.data and b"at least 20 characters" in r.data
    bad = submit_report(cc, pid, evidence=[(io.BytesIO(b"MZ"), "bad.exe")])
    assert b"JPG or PNG" in bad.data
    fake = submit_report(cc, pid, evidence=[(io.BytesIO(b"text"), "fake.png")])
    assert b"does not match its extension" in fake.data
    many = submit_report(cc, pid, evidence=[(io.BytesIO(PNG), f"{i}.png") for i in range(4)])
    assert b"at most 3" in many.data
    assert qone(app, "SELECT COUNT(*) AS n FROM mismatch_reports")["n"] == 0
    other = app.test_client(); login(other, "customer2@demo.trustcart.local")
    assert other.get(f"/reports/new/{pid}").status_code == 404


def test_report_access_controls(app):
    pid, _ = full_packed_order(app)
    cc = app.test_client(); login(cc, "customer@demo.trustcart.local")
    submit_report(cc, pid)
    rid = qone(app, "SELECT id FROM mismatch_reports")["id"]
    for who in ("seller1@demo.trustcart.local", "seller2@demo.trustcart.local"):
        c = app.test_client(); login(c, who)
        assert c.get(f"/admin/reports/{rid}").status_code == 403
        assert c.post(f"/admin/reports/{rid}/update", data={"status": "dismissed", "resolution_notes": "nope nope"}).status_code == 403
    assert cc.get(f"/admin/reports/{rid}").status_code == 403
    assert app.test_client().get(f"/admin/reports/{rid}").status_code == 302


# -------------------------------------------------------------------- admin
def test_admin_dashboard_numbers_come_from_the_database(app):
    pid, _ = full_packed_order(app)
    c0 = app.test_client(); register_seller(c0, "dash@seller.test", ("B_mismatch/1_business_registration.png", "B_mismatch/2_identity.png", "B_mismatch/3_supporting_tax.png"))
    a = app.test_client(); admin_login(a)
    html = a.get("/admin/").data.decode()
    c = lambda sql: qone(app, sql)["n"]
    expect = {"Registered sellers": c("SELECT COUNT(*) AS n FROM seller_profiles"),
              "Total products": c("SELECT COUNT(*) AS n FROM products"),
              "Total orders": c("SELECT COUNT(*) AS n FROM orders"),
              "Approved sellers": c("SELECT COUNT(*) AS n FROM seller_profiles WHERE verification_status='approved'"),
              "Pending applications": c("SELECT COUNT(*) AS n FROM seller_profiles WHERE verification_status IN ('pending','processing','review_required')"),
              "Completed packing": c("SELECT COUNT(*) AS n FROM orders WHERE status IN ('packing_completed','ready_for_delivery','delivered')"),
              "Auto-approved sellers": c("SELECT COUNT(*) AS n FROM seller_profiles WHERE admin_decision='auto_approve'"),
              "Auto-rejected sellers": c("SELECT COUNT(*) AS n FROM seller_profiles WHERE admin_decision='auto_reject'"),
              "Rejected applications": c("SELECT COUNT(*) AS n FROM seller_profiles WHERE verification_status='rejected'")}
    import re
    for label, n in expect.items():
        m = re.search(rf"{label}</span><div class=\"stat-num\">(\d+)</div>", html)
        assert m and int(m.group(1)) == n, (label, m and m.group(1), n)
    assert expect["Auto-approved sellers"] == 3 and expect["Auto-rejected sellers"] == 1
    for label in ("Corrections requested", "Verification failures", "Orders awaiting packing", "Mismatch reports"):
        assert label in html


def test_admin_orders_events_and_product_management(app):
    pid, token = full_packed_order(app)
    cc = app.test_client(); login(cc, "customer@demo.trustcart.local"); cc.get(f"/verify/{token}")
    a = app.test_client(); admin_login(a)
    assert pid.encode() in a.get("/admin/orders").data
    assert pid.encode() not in a.get("/admin/orders?status=placed").data
    assert pid.encode() in a.get(f"/admin/orders?q={pid[-6:]}").data
    detail = a.get(f"/admin/orders/{pid}").data
    assert b"qr generated" in detail and b"scan valid" in detail and b"Revoke QR code" in detail
    assert b"scan valid" in a.get("/admin/events?type=scan_valid").data
    assert b"TC-DEMO" in a.get("/admin/orders").data
    # products: search, filter and toggle with audit
    assert b"Wireless Mouse" in a.get("/admin/products?q=mouse").data and b"Cotton T-Shirt" not in a.get("/admin/products?q=mouse").data
    assert b"Cotton T-Shirt" in a.get("/admin/products?category=Fashion").data
    assert b"Leather Wallet" not in a.get("/admin/products?category=Fashion").data
    pidn = qone(app, "SELECT id FROM products WHERE name='Wireless Mouse'")["id"]
    a.post(f"/admin/products/{pidn}/toggle")
    assert cc.get(f"/products/{pidn}").status_code == 404
    assert b"Wireless Mouse" in a.get("/admin/products?status=inactive").data
    a.post(f"/admin/products/{pidn}/toggle")
    assert cc.get(f"/products/{pidn}").status_code == 200
    assert b"product inactive" in a.get("/admin/audit").data


# ---------------------------------------------------------- seller products
def approve(app, email):
    a = app.test_client(); admin_login(a)
    p = profile_for(app, email)
    a.post(f"/admin/sellers/{p['id']}/decision", data={"action": "approve", "reason": "Reviewed in person"})


def test_only_approved_sellers_manage_products_and_orders(app):
    pending = app.test_client(); login(pending, "seller4@demo.trustcart.local")
    for url in ("/seller/products", "/seller/products/new", "/seller/orders"):
        r = pending.get(url)
        assert r.status_code == 302 and r.headers["Location"].endswith("/seller/"), url
    data = {"name": "Sneaky", "category": "Fashion", "price": "10", "stock": "1"}
    assert pending.post("/seller/products/new", data=data).status_code == 302
    assert qone(app, "SELECT COUNT(*) AS n FROM products WHERE name='Sneaky'")["n"] == 0
    from app.db import get_db
    with app.app_context():
        get_db().execute("UPDATE seller_profiles SET verification_status='suspended' WHERE id=1"); get_db().commit()
    s = app.test_client(); login(s, "seller1@demo.trustcart.local")
    assert s.get("/seller/products").status_code == 302


def test_new_seller_end_to_end_register_auto_approve_list_sell(app):
    c = app.test_client()
    register_seller(c, "new@seller.test")                                    # 100% match: approved automatically
    assert profile_for(app, "new@seller.test")["verification_status"] == "approved"
    assert c.get("/seller/products").status_code == 200
    r = c.post("/seller/products/new", data={"name": "Test Lamp", "description": "Desk lamp", "category": "Home & Kitchen",
                                             "price": "799.50", "stock": "12", "image": (io.BytesIO(PNG), "lamp.png")},
               content_type="multipart/form-data", follow_redirects=True)
    assert b"Product added" in r.data
    prod = qone(app, "SELECT * FROM products WHERE name='Test Lamp'")
    assert prod["stock"] == 12 and prod["image_path"] and not prod["image_path"].startswith("static:")
    cust = app.test_client(); login(cust, "customer@demo.trustcart.local")
    assert b"Test Lamp" in cust.get("/products/").data
    assert cust.get(f"/products/{prod['id']}/image").status_code == 200
    pid = place(cust, app, [("Test Lamp", 2)])[0]
    assert qone(app, "SELECT stock FROM products WHERE name='Test Lamp'")["stock"] == 10
    assert b"Test Lamp" in c.get(f"/seller/orders/{pid}").data


def test_product_ownership_and_validation(app):
    s1 = app.test_client(); login(s1, "seller1@demo.trustcart.local")
    s2 = app.test_client(); login(s2, "seller2@demo.trustcart.local")
    mouse = qone(app, "SELECT id FROM products WHERE name='Wireless Mouse'")["id"]
    assert s1.get(f"/seller/products/{mouse}/edit").status_code == 200
    assert s2.get(f"/seller/products/{mouse}/edit").status_code == 404
    assert s2.post(f"/seller/products/{mouse}/edit", data={"name": "Hacked", "category": "Fashion", "price": "1", "stock": "1"}).status_code == 404
    assert s2.post(f"/seller/products/{mouse}/toggle").status_code == 404
    assert qone(app, "SELECT name FROM products WHERE id=?", (mouse,))["name"] == "Wireless Mouse"
    r = s1.post("/seller/products/new", data={"name": "X", "category": "Nope", "price": "-5", "stock": "abc"})
    for msg in (b"product name", b"Choose a category", b"greater than 0", b"between 0 and 100000"):
        assert msg in r.data
    s1.post(f"/seller/products/{mouse}/edit", data={"name": "Wireless Mouse", "category": "Electronics", "price": "649", "stock": "40", "description": "x"})
    assert qone(app, "SELECT price FROM products WHERE id=?", (mouse,))["price"] == 649
    s1.post(f"/seller/products/{mouse}/toggle")
    assert app.test_client().get(f"/products/{mouse}").status_code == 404
    bad = s1.post("/seller/products/new", data={"name": "Pic", "category": "Fashion", "price": "5", "stock": "1", "image": (io.BytesIO(b"GIF89a"), "a.gif")},
                  content_type="multipart/form-data")
    assert b"PNG or JPG" in bad.data
