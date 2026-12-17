"""Synthetic demo data. Safe to run repeatedly: nothing is duplicated.

All sellers, customers, registration numbers and products are made up for testing.
Demo accounts share DEMO_PASSWORD, which must never be used outside a local demo.
"""
import os

from werkzeug.security import generate_password_hash

from database.generate_placeholders import slug

DEMO_PASSWORD = "Demo@12345"

# name, email, phone, business, address, reg no, document folder (None = no documents)
SELLERS = [
    ("Demo Seller One", "seller1@demo.trustcart.local", "9000000001", "Demo Electronics (Synthetic)",
     "12 Sample Street, Bengaluru, Karnataka 560001", "DEMO-REG-0001", "seller1_demo_electronics"),
    ("Demo Seller Two", "seller2@demo.trustcart.local", "9000000002", "Demo Home & Books (Synthetic)",
     "34 Example Road, Mysuru, Karnataka 570001", "DEMO-REG-0002", "seller2_demo_home_books"),
    ("Demo Seller Three", "seller3@demo.trustcart.local", "9000000004", "Demo Fashion & Bags (Synthetic)",
     "56 Test Avenue, Hubballi, Karnataka 580001", "DEMO-REG-0003", "seller3_demo_fashion_bags"),
    ("Demo Seller Four", "seller4@demo.trustcart.local", "9000000005", "Demo Pending Store (Synthetic)",
     "8 Test Lane, Mangaluru, Karnataka 575001", "DEMO-REG-0004", None),
]
CUSTOMERS = [("Demo Customer", "customer@demo.trustcart.local", "9000000003"),
             ("Demo Customer Two", "customer2@demo.trustcart.local", "9000000006")]

# seller index, name, description, category, price (INR), stock  -- one product per category
PRODUCTS = [
    (0, "Wireless Mouse", "Compact 2.4 GHz wireless mouse with USB receiver.", "Electronics", 599.0, 40),
    (0, "Laptop Stand", "Foldable aluminium stand with adjustable height.", "Computer Accessories", 1299.0, 25),
    (1, "Ceramic Coffee Mug", "350 ml dishwasher-safe ceramic mug.", "Home & Kitchen", 249.0, 80),
    (1, "Ruled Notebook Set", "Pack of three A5 ruled notebooks, 160 pages each.", "Books & Stationery", 199.0, 150),
    (2, "Cotton T-Shirt", "Regular-fit 180 GSM cotton T-shirt.", "Fashion", 499.0, 70),
    (2, "Leather Wallet", "Slim bifold wallet with six card slots.", "Bags & Accessories", 899.0, 40),
]

# Sample products that earlier versions created. `prune_removed_products` deletes them from an existing database.
REMOVED_PRODUCTS = [
    "USB-C Charging Cable", "Bluetooth Speaker", "Power Bank 10000 mAh", "Mechanical Keyboard", "USB Hub 4-Port",
    "Stainless Water Bottle", "Cotton Bath Towel", "Non-stick Frying Pan", "Gel Pen Pack of 10", "Desk Planner 2026",
    "Denim Jacket", "Running Socks 3-Pack", "Woven Canvas Backpack", "Travel Pouch Set",
]

# Tokens that match the QR images in demo_samples/qr (synthetic, for the demo only).
QR_DEMO = {
    "valid1": "demo-valid-token-0001aaaaaaaaaaaaaaaaaaaa",
    "valid2": "demo-valid-token-0002bbbbbbbbbbbbbbbbbbbb",
    "cancelled": "demo-cancelled-token-0003ccccccccccccccc",
}


def seed(conn):
    """Create demo users, sellers (still pending: `verify_seeded_sellers` approves them through the real
    verification) and the sample products. Safe to repeat."""
    pw = generate_password_hash(DEMO_PASSWORD)
    added = {"users": 0, "sellers": 0, "products": 0}

    def user(name, email, phone, role):
        row = conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
        if row:
            return row["id"]
        added["users"] += 1
        return conn.execute("INSERT INTO users (name,email,phone,password_hash,role) VALUES (?,?,?,?,?)",
                            (name, email, phone, pw, role)).lastrowid

    profile_ids = []
    for name, email, phone, biz, addr, reg, _folder in SELLERS:
        uid = user(name, email, phone, "seller")
        row = conn.execute("SELECT id FROM seller_profiles WHERE user_id=?", (uid,)).fetchone()
        if row:
            profile_ids.append(row["id"]); continue
        added["sellers"] += 1
        profile_ids.append(conn.execute(
            """INSERT INTO seller_profiles (user_id,business_name,address,registration_number,business_details)
               VALUES (?,?,?,?,'Registered retailer')""", (uid, biz, addr, reg)).lastrowid)
    for name, email, phone in CUSTOMERS:
        user(name, email, phone, "customer")

    for idx, name, desc, cat, price, stock in PRODUCTS:
        sid = profile_ids[idx]
        img = f"static:images/products/{slug(name)}.jpg"
        existing = conn.execute("SELECT id, image_path FROM products WHERE seller_id=? AND name=?", (sid, name)).fetchone()
        if existing:
            if existing["image_path"] and existing["image_path"].endswith(".svg"):
                conn.execute("UPDATE products SET image_path=? WHERE id=?", (img, existing["id"]))
            continue
        conn.execute("""INSERT INTO products (seller_id,name,description,category,price,stock,image_path)
                        VALUES (?,?,?,?,?,?,?)""",
                     (sid, name, desc, cat, price, stock, img))
        added["products"] += 1
    conn.commit()
    total = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    return (f"Seed complete. Added {added['users']} users, {added['sellers']} sellers, {added['products']} products "
            f"({total} products in total).")


def verify_seeded_sellers(app):
    """Give the three demo sellers their sample documents and run the REAL verification on them.
    They are approved by the automatic decision (match 75% or more), not by a shortcut.
    If the sample files or an OCR engine are missing, they are approved directly and the message says so."""
    import os
    from app.db import get_db
    from services.file_utils import store_file
    from services.seller_verification import start_verification

    root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "demo_samples", "documents", "G_approved_sellers")
    db = get_db()
    done, fallback = [], []
    saved_async = app.config.get("VERIFICATION_ASYNC")
    app.config["VERIFICATION_ASYNC"] = False
    try:
        for name, email, _phone, biz, _addr, _reg, folder in SELLERS:
            if not folder:
                continue
            prof = db.execute("""SELECT s.id, s.verification_status FROM seller_profiles s JOIN users u ON u.id=s.user_id
                                 WHERE u.email=?""", (email,)).fetchone()
            if prof is None or prof["verification_status"] != "pending":
                continue
            if db.execute("SELECT 1 FROM seller_documents WHERE seller_id=?", (prof["id"],)).fetchone():
                continue
            src = os.path.join(root, folder)
            files = sorted(os.listdir(src)) if os.path.isdir(src) else []
            if len(files) != 3:
                fallback.append(biz)
                continue
            dest = os.path.join(app.config["UPLOAD_FOLDER"], "seller_documents", str(prof["id"]))
            for category, fname in zip(("business_registration", "identity", "supporting"), files):
                data = open(os.path.join(src, fname), "rb").read()
                stored, digest = store_file(data, fname.rsplit(".", 1)[-1].lower(), dest)
                db.execute("""INSERT INTO seller_documents (seller_id,category,stored_path,original_name,file_hash,attempt)
                              VALUES (?,?,?,?,?,1)""", (prof["id"], category, os.path.join(str(prof["id"]), stored), fname, digest))
            db.commit()
            start_verification(app, prof["id"], "submission")
            status = db.execute("SELECT verification_status FROM seller_profiles WHERE id=?", (prof["id"],)).fetchone()[0]
            (done if status == "approved" else fallback).append(biz)
    finally:
        app.config["VERIFICATION_ASYNC"] = saved_async
    for biz in fallback:   # keep the catalogue usable even without OCR
        db.execute("""UPDATE seller_profiles SET verification_status='approved', admin_decision='demo_seed',
                      decision_reason='Approved by the demo seed without document verification (OCR unavailable).',
                      reviewed_at=datetime('now') WHERE business_name=? AND verification_status IN ('pending','review_required')""", (biz,))
    db.commit()
    msg = f"Verified and approved automatically: {len(done)} demo seller(s)."
    if fallback:
        msg += f" Approved WITHOUT verification (sample files or OCR unavailable): {', '.join(fallback)}."
    return msg


def prune_removed_products(conn, static_folder):
    """Delete the sample products that are no longer part of the demo set (demo sellers only)."""
    import os
    removed = 0
    for name in REMOVED_PRODUCTS:
        cur = conn.execute("""DELETE FROM products WHERE name=? AND seller_id IN (
                                SELECT s.id FROM seller_profiles s JOIN users u ON u.id=s.user_id
                                WHERE u.email LIKE '%@demo.trustcart.local')""", (name,))
        removed += cur.rowcount
        svg = os.path.join(static_folder, "images", "products", slug(name) + ".svg")
        if os.path.isfile(svg):
            os.remove(svg)
    conn.commit()
    left = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    return f"Removed {removed} sample product(s). {left} product(s) remain."


def seed_qr_orders(conn, cfg):
    """Orders whose QR tokens match demo_samples/qr. Safe to repeat."""
    from services import qr_service
    made = 0

    def pid_for(email):
        return conn.execute("SELECT s.id FROM seller_profiles s JOIN users u ON u.id=s.user_id WHERE u.email=?",
                            (email,)).fetchone()["id"]

    def uid_for(email):
        return conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()["id"]

    specs = [
        ("TC-DEMO-0001", "customer@demo.trustcart.local", "seller1@demo.trustcart.local", "packing_completed",
         [("Wireless Mouse", 1), ("Laptop Stand", 1)], QR_DEMO["valid1"]),
        ("TC-DEMO-0002", "customer2@demo.trustcart.local", "seller2@demo.trustcart.local", "packing_completed",
         [("Ceramic Coffee Mug", 2)], QR_DEMO["valid2"]),
        ("TC-DEMO-0003", "customer@demo.trustcart.local", "seller3@demo.trustcart.local", "cancelled",
         [("Leather Wallet", 1)], QR_DEMO["cancelled"]),
    ]
    for public_id, cust, sell, status, items, token in specs:
        qr_rel = f"{public_id}.png"
        qr_file = os.path.join(cfg["UPLOAD_FOLDER"], "qr_codes", qr_rel)
        if not os.path.isfile(qr_file):
            qr_service.make_qr_png(qr_service.verify_url(cfg["APP_BASE_URL"], token), qr_file)
        if conn.execute("SELECT 1 FROM orders WHERE public_id=?", (public_id,)).fetchone():
            continue
        sid = pid_for(sell)
        lines, total = [], 0.0
        for name, qty in items:
            p = conn.execute("SELECT * FROM products WHERE seller_id=? AND name=?", (sid, name)).fetchone()
            lines.append((p, qty)); total += p["price"] * qty
        cur = conn.execute(
            """INSERT INTO orders (public_id,customer_id,seller_id,total_amount,delivery_name,delivery_phone,delivery_address,
               status,packed_at,cancelled_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (public_id, uid_for(cust), sid, total, "Demo Customer", "9000000003",
             "100 Demo Colony, Bengaluru, Karnataka 560100", status,
             None if status == "cancelled" else "2026-01-01 10:00:00",
             "2026-01-01 11:00:00" if status == "cancelled" else None))
        oid = cur.lastrowid
        for p, qty in lines:
            conn.execute("""INSERT INTO order_items (order_id,product_id,product_name,unit_price,quantity,subtotal,packed,packed_at)
                            VALUES (?,?,?,?,?,?,?,?)""",
                         (oid, p["id"], p["name"], p["price"], qty, p["price"] * qty,
                          0 if status == "cancelled" else 1, None))
            if status != "cancelled":
                conn.execute("UPDATE products SET stock=CASE WHEN stock-? > 0 THEN stock-? ELSE 0 END WHERE id=?", (qty, qty, p["id"]))
        conn.execute("""INSERT INTO order_verification_tokens (order_id,token_hash,qr_path,active,revoked_at,revoked_reason)
                        VALUES (?,?,?,?,?,?)""",
                     (oid, qr_service.hash_token(token), qr_rel, 0 if status == "cancelled" else 1,
                      "2026-01-01 11:00:00" if status == "cancelled" else None,
                      "Order cancelled" if status == "cancelled" else None))
        conn.execute("INSERT INTO order_status_history (order_id,from_status,to_status,note) VALUES (?,?,?,?)",
                     (oid, "placed", status, "Seeded demo order"))
        conn.execute("INSERT INTO verification_events (order_id,event_type,detail) VALUES (?,?,?)",
                     (oid, "qr_generated", "Seeded demo QR"))
        made += 1
    conn.commit()
    return f"QR demo orders ready ({made} created, {len(specs) - made} already existed). Sample QR images in demo_samples/qr now match."
