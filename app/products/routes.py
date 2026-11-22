import os

from flask import Blueprint, abort, current_app, render_template, request, send_file

from app.db import get_db

bp = Blueprint("products", __name__, url_prefix="/products")

VISIBLE = ("p.status='active' AND p.stock > 0 AND s.verification_status='approved' "
           "AND s.user_id IN (SELECT id FROM users WHERE status='active')")


@bp.route("/")
def catalogue():
    db = get_db()
    q = request.args.get("q", "").strip()
    category = request.args.get("category", "").strip()
    seller = request.args.get("seller", type=int)
    min_price = request.args.get("min_price", type=float)
    max_price = request.args.get("max_price", type=float)
    page = max(request.args.get("page", 1, type=int), 1)
    per_page = current_app.config["PRODUCTS_PER_PAGE"]

    where, params = [VISIBLE], []
    if q:
        where.append("p.name LIKE ?")
        params.append(f"%{q}%")
    if category:
        where.append("p.category = ?")
        params.append(category)
    if seller:
        where.append("p.seller_id = ?")
        params.append(seller)
    if min_price is not None:
        where.append("p.price >= ?")
        params.append(min_price)
    if max_price is not None:
        where.append("p.price <= ?")
        params.append(max_price)
    clause = " AND ".join(where)

    base = "FROM products p JOIN seller_profiles s ON s.id = p.seller_id WHERE " + clause
    total = db.execute("SELECT COUNT(*) " + base, params).fetchone()[0]
    items = db.execute(
        "SELECT p.*, s.business_name " + base + " ORDER BY p.id DESC LIMIT ? OFFSET ?",
        params + [per_page, (page - 1) * per_page]).fetchall()

    categories = [r[0] for r in db.execute("SELECT name FROM categories ORDER BY name")]
    sellers = db.execute(
        "SELECT DISTINCT s.id, s.business_name FROM products p JOIN seller_profiles s ON s.id=p.seller_id "
        "WHERE " + VISIBLE + " ORDER BY s.business_name").fetchall()

    pages = max((total + per_page - 1) // per_page, 1)
    return render_template(
        "products/catalogue.html", items=items, total=total, categories=categories,
        sellers=sellers, page=page, pages=pages,
        filters={"q": q, "category": category, "seller": seller,
                 "min_price": min_price, "max_price": max_price})


@bp.route("/<int:product_id>")
def detail(product_id):
    db = get_db()
    product = db.execute(
        "SELECT p.*, s.business_name, s.verification_status, s.reviewed_at, s.id AS sid "
        "FROM products p JOIN seller_profiles s ON s.id = p.seller_id "
        "WHERE p.id = ? AND " + VISIBLE, (product_id,)).fetchone()
    if product is None:
        abort(404)
    return render_template("products/detail.html", p=product)


@bp.route("/<int:product_id>/image")
def image(product_id):
    """Serve an uploaded product image (only paths recorded in the database, only inside the upload folder)."""
    row = get_db().execute("SELECT image_path FROM products WHERE id=?", (product_id,)).fetchone()
    if row is None or not row["image_path"] or row["image_path"].startswith("static:"):
        abort(404)
    base = os.path.realpath(os.path.join(current_app.config["UPLOAD_FOLDER"], "product_images"))
    path = os.path.realpath(os.path.join(base, row["image_path"]))
    if not path.startswith(base + os.sep) or not os.path.isfile(path):
        abort(404)
    return send_file(path)
