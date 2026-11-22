import pytest

from tests.conftest import login, q, qone, new_client
from tests.flow import DELIVERY, add, checkout, place, product_id


def stock(app, name):
    return qone(app, "SELECT stock FROM products WHERE name=?", (name,))["stock"]


@pytest.fixture()
def cust(app):
    c = app.test_client(); login(c, "customer@demo.trustcart.local"); return c


def test_only_customers_can_use_the_cart(client, app):
    pid = product_id(app, "Wireless Mouse")
    assert add(client, pid).status_code == 302 and "/login" in add(client, pid).headers["Location"]
    login(client, "seller1@demo.trustcart.local")
    assert add(client, pid).status_code == 403


def test_cart_add_update_remove_and_limits(cust, app):
    pid = product_id(app, "Wireless Mouse")
    add(cust, pid, 2); add(cust, pid, 2)
    assert qone(app, "SELECT quantity FROM cart_items")["quantity"] == 4
    add(cust, pid, 50)
    assert qone(app, "SELECT quantity FROM cart_items")["quantity"] == 10        # per-line cap
    cart_id = qone(app, "SELECT id FROM cart_items")["id"]
    cust.post("/cart/update", data={"cart_id": cart_id, "quantity": 3})
    assert qone(app, "SELECT quantity FROM cart_items")["quantity"] == 3
    assert b"Wireless Mouse" in cust.get("/cart").data
    cust.post("/cart/remove", data={"cart_id": cart_id})
    assert q(app, "SELECT * FROM cart_items") == []
    assert b"cart is empty" in cust.get("/cart").data


def test_cannot_add_unavailable_products(cust, app):
    from app.db import get_db
    pid = product_id(app, "Wireless Mouse")
    with app.app_context():
        get_db().execute("UPDATE products SET status='inactive' WHERE id=?", (pid,)); get_db().commit()
    r = add(cust, pid)
    assert q(app, "SELECT * FROM cart_items") == []
    assert b"not available" in cust.get("/cart", follow_redirects=True).data or r.status_code == 302


def test_checkout_splits_orders_per_seller_and_reduces_stock(cust, app):
    mouse0, mug0 = stock(app, "Wireless Mouse"), stock(app, "Ceramic Coffee Mug")
    ids = place(cust, app, [("Wireless Mouse", 2), ("Ceramic Coffee Mug", 1)])
    assert len(ids) == 2
    assert stock(app, "Wireless Mouse") == mouse0 - 2 and stock(app, "Ceramic Coffee Mug") == mug0 - 1
    orders = q(app, "SELECT o.*, s.business_name FROM orders o JOIN seller_profiles s ON s.id=o.seller_id WHERE public_id IN (?,?)", ids)
    assert len({o["seller_id"] for o in orders}) == 2 and len({o["checkout_group"] for o in orders}) == 1
    assert all(o["status"] == "placed" and o["payment_method"] == "cod" for o in orders)
    mouse_order = next(o for o in orders if "Electronics" in o["business_name"])
    assert abs(mouse_order["total_amount"] - 1198.0) < 0.01
    assert q(app, "SELECT * FROM cart_items") == []
    assert qone(app, "SELECT COUNT(*) AS n FROM notifications WHERE message LIKE 'New order%'")["n"] == 2
    assert qone(app, "SELECT COUNT(*) AS n FROM order_status_history WHERE to_status='placed'")["n"] >= 2


def test_double_submit_creates_one_order(cust, app):
    import re
    add(cust, product_id(app, "Wireless Mouse"), 1)
    html = cust.get("/checkout").data.decode()
    token = re.search(r'name="checkout_token" value="([^"]+)"', html).group(1)
    before = stock(app, "Wireless Mouse")
    r1 = cust.post("/checkout", data=dict(DELIVERY, checkout_token=token))
    r2 = cust.post("/checkout", data=dict(DELIVERY, checkout_token=token))
    assert r1.status_code == 302 and r2.status_code == 302
    assert qone(app, "SELECT COUNT(*) AS n FROM orders WHERE customer_id=(SELECT id FROM users WHERE email='customer@demo.trustcart.local') AND public_id NOT LIKE 'TC-DEMO%'")["n"] == 1
    assert stock(app, "Wireless Mouse") == before - 1
    assert b"already submitted" in cust.get(r2.headers["Location"]).data


def test_stock_change_between_cart_and_payment_rolls_back(cust, app):
    from app.db import get_db
    import re
    add(cust, product_id(app, "Wireless Mouse"), 3)
    add(cust, product_id(app, "Ceramic Coffee Mug"), 1)
    token = re.search(r'name="checkout_token" value="([^"]+)"', cust.get("/checkout").data.decode()).group(1)
    with app.app_context():
        get_db().execute("UPDATE products SET stock=1 WHERE name='Wireless Mouse'"); get_db().commit()
    mug0 = stock(app, "Ceramic Coffee Mug")
    r = cust.post("/checkout", data=dict(DELIVERY, checkout_token=token), follow_redirects=True)
    assert b"Only 1 left" in r.data
    assert stock(app, "Wireless Mouse") == 1 and stock(app, "Ceramic Coffee Mug") == mug0   # nothing half-applied
    assert qone(app, "SELECT COUNT(*) AS n FROM orders WHERE public_id NOT LIKE 'TC-DEMO%'")["n"] == 0


def test_cannot_order_from_suspended_seller(cust, app):
    from app.db import get_db
    add(cust, product_id(app, "Wireless Mouse"), 1)
    with app.app_context():
        get_db().execute("UPDATE seller_profiles SET verification_status='suspended' WHERE id=1"); get_db().commit()
    assert b"no longer available" in cust.get("/cart").data.lower() or b"No longer available" in cust.get("/cart").data
    assert cust.get("/checkout").status_code == 302


def test_checkout_validation(cust, app):
    add(cust, product_id(app, "Wireless Mouse"), 1)
    import re
    token = re.search(r'name="checkout_token" value="([^"]+)"', cust.get("/checkout").data.decode()).group(1)
    r = cust.post("/checkout", data={"delivery_name": "A", "delivery_phone": "x", "delivery_address": "short", "checkout_token": token})
    assert b"valid phone" in r.data and b"full delivery address" in r.data
    assert qone(app, "SELECT COUNT(*) AS n FROM orders WHERE public_id NOT LIKE 'TC-DEMO%'")["n"] == 0


def test_order_privacy_between_customers(app, cust):
    pid = place(cust, app, [("Wireless Mouse", 1)])[0]
    assert cust.get(f"/orders/{pid}").status_code == 200
    other = app.test_client(); login(other, "customer2@demo.trustcart.local")
    assert other.get(f"/orders/{pid}").status_code == 404
    assert pid.encode() not in other.get("/orders").data
    assert other.post(f"/orders/{pid}/cancel").status_code == 404


def test_customer_cancel_restores_stock_and_blocks_after_packing(cust, app):
    before = stock(app, "Wireless Mouse")
    pid = place(cust, app, [("Wireless Mouse", 2)])[0]
    assert stock(app, "Wireless Mouse") == before - 2
    cust.post(f"/orders/{pid}/cancel")
    assert stock(app, "Wireless Mouse") == before
    assert qone(app, "SELECT status FROM orders WHERE public_id=?", (pid,))["status"] == "cancelled"
    cust.post(f"/orders/{pid}/cancel")                                    # second cancel: no extra restock
    assert stock(app, "Wireless Mouse") == before
    from tests.flow import seller_pack
    pid2 = place(cust, app, [("Wireless Mouse", 1)])[0]
    s = app.test_client(); login(s, "seller1@demo.trustcart.local"); seller_pack(s, pid2)
    assert b"can no longer be cancelled" in cust.post(f"/orders/{pid2}/cancel", follow_redirects=True).data


def test_order_history_and_notifications(cust, app):
    pid = place(cust, app, [("Wireless Mouse", 1)])[0]
    page = cust.get("/orders").data
    assert pid.encode() in page
    s = app.test_client(); login(s, "seller1@demo.trustcart.local")
    s.post(f"/seller/orders/{pid}/advance")
    assert b"Order " + pid.encode() + b" is now: Confirmed" in cust.get("/notifications").data
