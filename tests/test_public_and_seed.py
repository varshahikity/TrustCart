import pytest

from tests.conftest import QRS, q, qone


def test_seed_has_six_products_one_per_category_all_from_approved_sellers(app):
    rows = q(app, """SELECT p.name, p.category, s.verification_status, p.image_path FROM products p
                     JOIN seller_profiles s ON s.id=p.seller_id""")
    assert len(rows) == 6 and len({r["name"] for r in rows}) == 6
    assert len({r["category"] for r in rows}) == 6
    assert all(r["verification_status"] == "approved" and r["image_path"] for r in rows)
    removed = ("USB-C Charging Cable", "Bluetooth Speaker", "Denim Jacket", "Woven Canvas Backpack", "Travel Pouch Set")
    assert not any(r["name"] in removed for r in rows)


def test_seed_is_idempotent(app):
    from app.db import get_db
    from database.seed_demo_data import seed, seed_qr_orders, verify_seeded_sellers
    tables = ("users", "seller_profiles", "seller_documents", "verification_runs", "products", "orders")
    with app.app_context():
        before = [get_db().execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables]
        seed(get_db()); verify_seeded_sellers(app); seed_qr_orders(get_db(), app.config)
        after = [get_db().execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables]
    assert before == after


@pytest.mark.parametrize("url", ["/", "/about", "/how-it-works", "/contact", "/products/", "/categories", "/verify",
                                 "/login", "/register", "/seller/register", "/admin/login", "/sellers/1"])
def test_public_pages_load(client, url):
    assert client.get(url).status_code == 200


def test_every_seeded_product_page_and_image_loads(client, app):
    for r in q(app, "SELECT id, image_path FROM products"):
        assert client.get(f"/products/{r['id']}").status_code == 200
        assert client.get("/static/" + r["image_path"][7:]).status_code == 200


def test_catalogue_search_filter_and_categories(client):
    assert b"Wireless Mouse" in client.get("/products/?q=mouse").data
    html = client.get("/products/?category=Fashion").data
    assert b"Cotton T-Shirt" in html and b"Wireless Mouse" not in html
    assert b"Leather Wallet" in client.get("/products/?min_price=800&max_price=900").data
    assert b"Wireless Mouse" not in client.get("/products/?min_price=800&max_price=900").data
    assert b"No products match" in client.get("/products/?q=zzzz").data
    cats = client.get("/categories").data
    for c in (b"Electronics", b"Computer Accessories", b"Home &amp; Kitchen", b"Fashion", b"Books &amp; Stationery"):
        assert c in cats
    for slug in ("bags-accessories", "books-stationery", "computer-accessories", "electronics", "fashion", "home-kitchen"):
        assert client.get(f"/static/images/categories/{slug}.jpg").status_code == 200
    home = client.get("/").data
    assert b"From seller review to a" in home and b"QR</span>-checked delivery" in home
    assert b"Shop by <span>Category</span>" in home
    assert b"Shop Now" in home


def test_unapproved_or_inactive_products_hidden(client, app):
    from app.db import get_db
    with app.app_context():
        get_db().execute("UPDATE seller_profiles SET verification_status='suspended' WHERE id=1")
        get_db().execute("UPDATE products SET status='inactive' WHERE name='Cotton T-Shirt'")
        get_db().commit()
    assert client.get("/products/1").status_code == 404
    assert b"Wireless Mouse" not in client.get("/products/").data
    assert b"Cotton T-Shirt" not in client.get("/products/").data


def test_sample_qr_tokens_match_seeded_orders(app):
    from services import qr_service
    for name, order in (("1_valid_order_token.png", "TC-DEMO-0001"), ("2_second_valid_order_token.png", "TC-DEMO-0002"),
                        ("3_cancelled_order_token.png", "TC-DEMO-0003")):
        text = qr_service.decode_image((QRS / name).read_bytes())
        token, err = qr_service.parse_payload(text, "http://127.0.0.1:5000")
        assert err is None
        row = qone(app, "SELECT o.public_id FROM order_verification_tokens t JOIN orders o ON o.id=t.order_id WHERE t.token_hash=?",
                   (qr_service.hash_token(token),))
        assert row["public_id"] == order


def test_prune_removes_only_the_old_sample_products(app):
    from database.seed_demo_data import REMOVED_PRODUCTS, prune_removed_products
    from app.db import get_db
    with app.app_context():
        db = get_db()
        sid = db.execute("SELECT id FROM seller_profiles WHERE business_name LIKE 'Demo Electronics%'").fetchone()[0]
        for name in REMOVED_PRODUCTS:                       # simulate a database created by the earlier version
            db.execute("INSERT INTO products (seller_id,name,category,price,stock) VALUES (?,?,?,?,?)", (sid, name, "Electronics", 10, 5))
        # a real seller's product with the same name must be left alone
        real = db.execute("INSERT INTO users (name,email,password_hash,role) VALUES ('Real','real@shop.test','x','seller')").lastrowid
        rp = db.execute("INSERT INTO seller_profiles (user_id,business_name,address,verification_status) VALUES (?,?,?,'approved')",
                        (real, "Real Shop", "1 Real Street, Town 560001")).lastrowid
        db.execute("INSERT INTO products (seller_id,name,category,price,stock) VALUES (?,?,?,?,?)", (rp, "Denim Jacket", "Fashion", 5, 1))
        db.commit()
        assert db.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 6 + 14 + 1
        msg = prune_removed_products(db, app.static_folder)
        assert "Removed 14" in msg
        assert db.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 7
        assert db.execute("SELECT COUNT(*) FROM products WHERE name='Denim Jacket'").fetchone()[0] == 1
        assert "Removed 0" in prune_removed_products(db, app.static_folder)       # safe to repeat


def test_schema_migrates_from_version_3_without_losing_data(tmp_path):
    from app import create_app
    from app.db import get_db, init_db
    app = create_app({"TESTING": True, "DATABASE": str(tmp_path / "old.db"), "UPLOAD_FOLDER": str(tmp_path / "u")})
    with app.app_context():
        init_db()
        db = get_db()
        db.execute("INSERT INTO users (name,email,password_hash,role) VALUES ('Keep Me','keep@me.test','x','seller')")
        db.execute("INSERT INTO seller_profiles (user_id,business_name,address) VALUES (1,'Old Biz','1 Old Road, Town 560001')")
        db.commit()
        # make it look like a version 3 database
        db.execute("ALTER TABLE seller_profiles DROP COLUMN match_percent")
        db.execute("ALTER TABLE verification_runs DROP COLUMN match_percent")
        db.execute("ALTER TABLE verification_runs DROP COLUMN decision")
        db.execute("DROP TABLE qr_issue_reports")
        for col in ("gstin", "seller_role", "gst_status"):
            db.execute(f"ALTER TABLE seller_profiles DROP COLUMN {col}")
        db.execute("DROP TABLE gst_checks"); db.execute("DROP TABLE gst_official_records")
        db.execute("UPDATE schema_meta SET value='3' WHERE key='schema_version'")
        db.commit()
        init_db()                                            # upgrades in place
        assert db.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0] == "5"
        assert db.execute("SELECT business_name, match_percent FROM seller_profiles").fetchone()[0] == "Old Biz"
        db.execute("INSERT INTO qr_issue_reports (customer_id,issue_type,description) VALUES (1,'other','hello there')")
        cols = {r[1] for r in db.execute("PRAGMA table_info(verification_runs)")}
        assert {"match_percent", "decision"} <= cols
        assert {"gstin", "seller_role", "gst_status"} <= {r[1] for r in db.execute("PRAGMA table_info(seller_profiles)")}
        db.execute("INSERT INTO gst_checks (seller_id,ownership_status,trigger,report) VALUES (1,'matched','recheck','{}')")


def test_schema_migrates_from_version_4_too(tmp_path):
    from app import create_app
    from app.db import get_db, init_db
    app = create_app({"TESTING": True, "DATABASE": str(tmp_path / "v4.db"), "UPLOAD_FOLDER": str(tmp_path / "u")})
    with app.app_context():
        init_db()
        db = get_db()
        db.execute("INSERT INTO users (name,email,password_hash,role) VALUES ('K','k@k.test','x','seller')")
        db.execute("INSERT INTO seller_profiles (user_id,business_name,address) VALUES (1,'B','1 Road, Town 560001')")
        db.commit()
        for col in ("gstin", "seller_role", "gst_status"):
            db.execute(f"ALTER TABLE seller_profiles DROP COLUMN {col}")
        db.execute("DROP TABLE gst_checks"); db.execute("DROP TABLE gst_official_records")
        db.execute("UPDATE schema_meta SET value='4' WHERE key='schema_version'")
        db.commit()
        init_db()
        assert db.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0] == "5"
        assert db.execute("SELECT business_name, gstin FROM seller_profiles").fetchone()[0] == "B"
