"""Order status rules, packing completion and QR issuing. All writes happen in one transaction."""
import os

from app.db import IntegrityError
from services import qr_service
from services.notifications import notify

STATUS_LABEL = {"placed": "Placed", "confirmed": "Confirmed", "packing": "Packing",
                "packing_completed": "Packing completed", "ready_for_delivery": "Ready for delivery",
                "delivered": "Delivered", "mismatch_reported": "Mismatch reported", "cancelled": "Cancelled"}
SELLER_NEXT = {"placed": "confirmed", "confirmed": "packing", "ready_for_delivery": "delivered"}
SELLER_ACTION_LABEL = {"confirmed": "Confirm order", "packing": "Start packing",
                       "delivered": "Mark as delivered"}
SELLER_CANCEL_FROM = {"placed", "confirmed", "packing"}
CUSTOMER_CANCEL_FROM = {"placed", "confirmed"}


class WorkflowError(ValueError):
    pass


def _history(db, order_id, frm, to, user_id, note=None):
    db.execute("INSERT INTO order_status_history (order_id,from_status,to_status,changed_by,note) VALUES (?,?,?,?,?)",
               (order_id, frm, to, user_id, note))


def _set_status(db, order, to, user_id, note=None, extra_sql="", extra_args=()):
    db.execute(f"UPDATE orders SET status=?, updated_at=datetime('now'){extra_sql} WHERE id=? AND status=?",
               (to, *extra_args, order["id"], order["status"]))
    _history(db, order["id"], order["status"], to, user_id, note)
    notify(db, order["customer_id"], f"Order {order['public_id']} is now: {STATUS_LABEL[to]}.",
           f"/orders/{order['public_id']}")


def advance(db, order_id, seller_profile_id, user_id):
    """Seller moves an order one step: confirm, start packing, or mark delivered."""
    db.execute("BEGIN IMMEDIATE")
    try:
        order = db.execute("SELECT * FROM orders WHERE id=? AND seller_id=?", (order_id, seller_profile_id)).fetchone()
        if order is None:
            raise WorkflowError("Order not found.")
        to = SELLER_NEXT.get(order["status"])
        if to is None:
            raise WorkflowError("This order cannot move forward from its current status.")
        _set_status(db, order, to, user_id)
        if to == "ready_for_delivery":
            pass
        db.commit()
        return to
    except Exception:
        db.rollback()
        raise


def mark_ready(db, order_id, seller_profile_id, user_id):
    db.execute("BEGIN IMMEDIATE")
    try:
        order = db.execute("SELECT * FROM orders WHERE id=? AND seller_id=?", (order_id, seller_profile_id)).fetchone()
        if order is None:
            raise WorkflowError("Order not found.")
        if order["status"] != "packing_completed":
            raise WorkflowError("Only orders with completed packing can be marked ready for delivery.")
        _set_status(db, order, "ready_for_delivery", user_id)
        db.commit()
    except Exception:
        db.rollback()
        raise


def tick_item(db, order_id, item_id, seller_profile_id, packed):
    order = db.execute("SELECT * FROM orders WHERE id=? AND seller_id=?", (order_id, seller_profile_id)).fetchone()
    if order is None:
        raise WorkflowError("Order not found.")
    if order["status"] != "packing":
        raise WorkflowError("Items can only be ticked while the order is in the Packing stage.")
    cur = db.execute("UPDATE order_items SET packed=?, packed_at=CASE WHEN ?=1 THEN datetime('now') END "
                     "WHERE id=? AND order_id=?", (1 if packed else 0, 1 if packed else 0, item_id, order_id))
    if cur.rowcount == 0:
        raise WorkflowError("Item not found on this order.")
    db.commit()


def complete_packing(db, order_id, seller_profile_id, user_id, cfg):
    """Packing must be finished and every item ticked. Issues exactly one QR token per order."""
    db.execute("BEGIN IMMEDIATE")
    try:
        order = db.execute("SELECT * FROM orders WHERE id=? AND seller_id=?", (order_id, seller_profile_id)).fetchone()
        if order is None:
            raise WorkflowError("Order not found.")
        existing = db.execute("SELECT * FROM order_verification_tokens WHERE order_id=?", (order_id,)).fetchone()
        if order["status"] in ("packing_completed", "ready_for_delivery", "delivered") and existing:
            db.rollback()
            return False  # repeated click: nothing changes
        if order["status"] != "packing":
            raise WorkflowError("Start packing first. A QR code can only be created after packing is completed.")
        if db.execute("SELECT 1 FROM order_items WHERE order_id=? AND packed=0", (order_id,)).fetchone():
            raise WorkflowError("Tick every item on the packing checklist before completing packing.")
        _set_status(db, order, "packing_completed", user_id, "Packing completed",
                    ", packed_at=datetime('now')")
        token = qr_service.new_token()
        qr_rel = f"{order['public_id']}.png"
        qr_service.make_qr_png(qr_service.verify_url(cfg["APP_BASE_URL"], token),
                               os.path.join(cfg["UPLOAD_FOLDER"], "qr_codes", qr_rel))
        db.execute("INSERT INTO order_verification_tokens (order_id, token_hash, qr_path) VALUES (?,?,?)",
                   (order_id, qr_service.hash_token(token), qr_rel))
        db.execute("INSERT INTO verification_events (order_id, actor_user_id, event_type, detail) VALUES (?,?,?,?)",
                   (order_id, user_id, "qr_generated", "Package QR created after packing completed"))
        db.commit()
        return True
    except IntegrityError:
        db.rollback()
        return False
    except Exception:
        db.rollback()
        raise


def cancel_order(db, order_id, user_id, allowed_from, owner_clause, owner_arg, note=None):
    """Cancel, restore stock and revoke any QR. owner_clause limits who may cancel (customer or seller)."""
    db.execute("BEGIN IMMEDIATE")
    try:
        order = db.execute(f"SELECT * FROM orders WHERE id=? AND {owner_clause}", (order_id, owner_arg)).fetchone()
        if order is None:
            raise WorkflowError("Order not found.")
        if order["status"] not in allowed_from:
            raise WorkflowError("This order can no longer be cancelled.")
        for it in db.execute("SELECT product_id, quantity FROM order_items WHERE order_id=?", (order_id,)).fetchall():
            if it["product_id"]:
                db.execute("UPDATE products SET stock=stock+? WHERE id=?", (it["quantity"], it["product_id"]))
        _set_status(db, order, "cancelled", user_id, note, ", cancelled_at=datetime('now')")
        db.execute("""UPDATE order_verification_tokens SET active=0, revoked_at=datetime('now'),
                      revoked_reason='Order cancelled' WHERE order_id=? AND active=1""", (order_id,))
        db.commit()
    except Exception:
        db.rollback()
        raise


def revoke_token(db, order_id, user_id, reason):
    cur = db.execute("""UPDATE order_verification_tokens SET active=0, revoked_at=datetime('now'), revoked_reason=?
                        WHERE order_id=? AND active=1""", (reason, order_id))
    if cur.rowcount:
        db.execute("INSERT INTO verification_events (order_id, actor_user_id, event_type, detail) VALUES (?,?,?,?)",
                   (order_id, user_id, "qr_revoked", reason))
    db.commit()
    return bool(cur.rowcount)
