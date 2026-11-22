"""Shared helpers for order, packing and QR tests."""
import re

from tests.conftest import login, q, qone

DELIVERY = {"delivery_name": "Asha Rao", "delivery_phone": "9876543210",
            "delivery_address": "10 Private Lane, Bengaluru, Karnataka 560100"}
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def product_id(app, name):
    return qone(app, "SELECT id FROM products WHERE name=?", (name,))["id"]


def add(c, pid, qty=1, **extra):
    return c.post("/cart/add", data=dict(product_id=pid, quantity=qty, **extra), follow_redirects=False)


def checkout(c, delivery=None):
    html = c.get("/checkout").data.decode()
    m = re.search(r'name="checkout_token" value="([^"]+)"', html)
    assert m, "checkout page did not render a token"
    return c.post("/checkout", data=dict(delivery or DELIVERY, checkout_token=m.group(1)), follow_redirects=False)


def place(c, app, items):
    """items: list of (product name, qty). Returns the new public order ids (oldest first)."""
    before = {r["public_id"] for r in q(app, "SELECT public_id FROM orders")}
    for name, qty in items:
        add(c, product_id(app, name), qty)
    checkout(c)
    return [r["public_id"] for r in q(app, "SELECT public_id FROM orders ORDER BY id") if r["public_id"] not in before]


def seller_pack(c, public_id, tick=True, complete=True):
    c.post(f"/seller/orders/{public_id}/advance")      # placed -> confirmed
    c.post(f"/seller/orders/{public_id}/advance")      # confirmed -> packing
    app_items = c.application.test_request_context()
    from app.db import get_db
    with c.application.app_context():
        ids = [r["id"] for r in get_db().execute(
            "SELECT i.id FROM order_items i JOIN orders o ON o.id=i.order_id WHERE o.public_id=?", (public_id,))]
    if tick:
        for i in ids:
            c.post(f"/seller/orders/{public_id}/tick", data={"item_id": i, "packed": 1})
    if complete:
        return c.post(f"/seller/orders/{public_id}/complete-packing", follow_redirects=False)


def qr_token_for(c, public_id):
    """Read the QR PNG the seller downloads, decode it, return the raw token."""
    from services import qr_service
    png = c.get(f"/seller/orders/{public_id}/qr.png")
    assert png.status_code == 200 and png.mimetype == "image/png"
    text = qr_service.decode_image(png.data)
    token, err = qr_service.parse_payload(text, "http://127.0.0.1:5000")
    assert err is None
    return token, text


def full_packed_order(app, customer="customer@demo.trustcart.local", seller="seller1@demo.trustcart.local",
                      items=(("Wireless Mouse", 1), ("Laptop Stand", 1))):
    """Place and pack an order. Returns (public_id, token)."""
    cc, sc = app.test_client(), app.test_client()
    login(cc, customer)
    pid = place(cc, app, list(items))[0]
    login(sc, seller)
    seller_pack(sc, pid)
    token, _ = qr_token_for(sc, pid)
    return pid, token
