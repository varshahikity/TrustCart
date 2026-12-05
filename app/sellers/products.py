import os

from flask import (abort, current_app, flash, g, redirect, render_template, request, url_for)

from app.auth.utils import approved_seller_required
from app.db import get_db
from app.sellers.routes import bp
from services.file_utils import UploadError, store_file, validate_upload


def _categories():
    return [r["name"] for r in get_db().execute("SELECT name FROM categories ORDER BY name")]


def _validate(form, cats, errors):
    name = form.get("name", "").strip()
    desc = form.get("description", "").strip()
    cat = form.get("category", "")
    try:
        price = round(float(form.get("price", "")), 2)
    except ValueError:
        price = None
    try:
        stock = int(form.get("stock", ""))
    except ValueError:
        stock = None
    if len(name) < 2 or len(name) > 120:
        errors["name"] = "Enter a product name (2 to 120 characters)."
    if len(desc) > 1000:
        errors["description"] = "Keep the description under 1000 characters."
    if cat not in cats:
        errors["category"] = "Choose a category."
    if price is None or price <= 0 or price > 1_000_000:
        errors["price"] = "Enter a price greater than 0 (in INR)."
    if stock is None or stock < 0 or stock > 100_000:
        errors["stock"] = "Enter a stock quantity between 0 and 100000."
    return name, desc, cat, price, stock


def _image(errors):
    fs = request.files.get("image")
    if fs is None or not fs.filename:
        return None
    ext = fs.filename.rsplit(".", 1)[-1].lower() if "." in fs.filename else ""
    if ext not in ("png", "jpg", "jpeg"):
        errors["image"] = "Product images must be PNG or JPG."
        return None
    try:
        data, ext, _orig = validate_upload(fs, current_app.config["MAX_UPLOAD_BYTES"], "Product image")
    except UploadError as exc:
        errors["image"] = str(exc)
        return None
    return data, ext


@bp.route("/products")
@approved_seller_required
def products():
    rows = get_db().execute("SELECT * FROM products WHERE seller_id=? ORDER BY id DESC", (g.seller["id"],)).fetchall()
    return render_template("sellers/products.html", rows=rows)


@bp.route("/products/new", methods=["GET", "POST"])
@approved_seller_required
def product_new():
    return _form(None)


@bp.route("/products/<int:product_id>/edit", methods=["GET", "POST"])
@approved_seller_required
def product_edit(product_id):
    p = get_db().execute("SELECT * FROM products WHERE id=? AND seller_id=?", (product_id, g.seller["id"])).fetchone()
    if p is None:
        abort(404)  # also covers another seller's product
    return _form(p)


def _form(product):
    db, cats, errors = get_db(), _categories(), {}
    values = request.form if request.method == "POST" else (dict(product) if product else {})
    if request.method == "POST":
        name, desc, cat, price, stock = _validate(request.form, cats, errors)
        img = _image(errors)
        if not errors:
            path = product["image_path"] if product else None
            if img:
                stored, _ = store_file(img[0], img[1], os.path.join(current_app.config["UPLOAD_FOLDER"],
                                       "product_images", str(g.seller["id"])))
                path = os.path.join(str(g.seller["id"]), stored)
            if product:
                db.execute("""UPDATE products SET name=?,description=?,category=?,price=?,stock=?,image_path=?,
                              updated_at=datetime('now') WHERE id=? AND seller_id=?""",
                           (name, desc, cat, price, stock, path, product["id"], g.seller["id"]))
                flash("Product updated.", "success")
            else:
                db.execute("""INSERT INTO products (seller_id,name,description,category,price,stock,image_path)
                              VALUES (?,?,?,?,?,?,?)""", (g.seller["id"], name, desc, cat, price, stock, path))
                flash("Product added to the catalogue.", "success")
            db.commit()
            return redirect(url_for("sellers.products"))
        flash("Please fix the highlighted fields.", "error")
    return render_template("sellers/product_form.html", errors=errors, values=values, product=product, cats=cats)


@bp.route("/products/<int:product_id>/toggle", methods=["POST"])
@approved_seller_required
def product_toggle(product_id):
    db = get_db()
    p = db.execute("SELECT id,status FROM products WHERE id=? AND seller_id=?", (product_id, g.seller["id"])).fetchone()
    if p is None:
        abort(404)
    new = "inactive" if p["status"] == "active" else "active"
    db.execute("UPDATE products SET status=?, updated_at=datetime('now') WHERE id=?", (new, product_id))
    db.commit()
    flash(f"Product is now {new}.", "success")
    return redirect(url_for("sellers.products"))
