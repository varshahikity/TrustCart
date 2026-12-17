import os

from flask import Flask, render_template
from flask_wtf.csrf import CSRFProtect
from werkzeug.middleware.proxy_fix import ProxyFix

from config import Config, normalize_database_url
from app import db

csrf = CSRFProtect()

CATEGORY_ICONS = {"Electronics": "monitor", "Computer Accessories": "monitor", "Home & Kitchen": "home",
                  "Fashion": "shirt", "Bags & Accessories": "bag", "Books & Stationery": "book"}


def create_app(test_config=None):
    # Frontend templates and static assets live in the sibling /frontend folder.
    project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    frontend_dir = os.path.join(project_root, "frontend")
    app = Flask(
        __name__,
        template_folder=os.path.join(frontend_dir, "templates"),
        static_folder=os.path.join(frontend_dir, "static"),
        static_url_path="/static",
    )
    app.config.from_object(Config)
    if test_config:
        app.config.update(test_config)
    if not test_config or ("DATABASE_URL" not in test_config and "DATABASE" not in test_config):
        env_url = normalize_database_url(app.config.get("DATABASE_URL") or os.environ.get("DATABASE_URL", ""))
        if env_url:
            app.config["DATABASE_URL"] = env_url

    if (os.environ.get("RENDER") or app.config.get("REQUIRE_POSTGRES")) and not app.config.get("TESTING") and not app.config.get("DATABASE_URL"):
        raise RuntimeError(
            "DATABASE_URL is required in production on Render; refusing to fall back to ephemeral SQLite."
        )

    # Honour reverse-proxy headers (Render TLS proxy) for HTTPS URLs and client IP rate limiting.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_port=1)

    if (os.environ.get("RENDER") or app.config.get("DATABASE_URL")) and app.config.get("SECRET_KEY") == "dev-only-secret-change-me":
        app.logger.warning("SECRET_KEY is using the default dev value in production; set a strong SECRET_KEY env var.")

    if not app.config.get("DATABASE_URL"):
        os.makedirs(os.path.dirname(app.config["DATABASE"]), exist_ok=True)
    for sub in ("seller_documents", "product_images", "mismatch_evidence", "qr_codes"):
        os.makedirs(os.path.join(app.config["UPLOAD_FOLDER"], sub), exist_ok=True)

    csrf.init_app(app)
    db.init_app(app)

    from app.admin.routes import bp as admin_bp
    from app.auth.routes import bp as auth_bp, bootstrap_admin_command, create_admin_command
    from app.auth.utils import load_user
    from app.customers.routes import bp as customers_bp
    from app.main.routes import bp as main_bp
    from app.orders.routes import bp as orders_bp
    from app.products.routes import bp as products_bp
    from app.sellers.routes import bp as sellers_bp
    from app.verification.routes import bp as verification_bp

    for bp in (main_bp, products_bp, auth_bp, customers_bp, sellers_bp, orders_bp, verification_bp, admin_bp):
        app.register_blueprint(bp)
    app.cli.add_command(create_admin_command)
    app.cli.add_command(bootstrap_admin_command)
    app.before_request(load_user)

    @app.route("/healthz")
    def healthz():
        return {"status": "ok"}, 200

    @app.errorhandler(403)
    def forbidden(_e):
        return render_template("errors/403.html"), 403

    @app.errorhandler(404)
    def not_found(_e):
        return render_template("errors/404.html"), 404

    @app.errorhandler(413)
    def too_large(_e):
        return render_template("errors/413.html"), 413

    @app.errorhandler(429)
    def too_many(_e):
        return render_template("errors/429.html"), 429

    @app.errorhandler(500)
    def server_error(_e):
        return render_template("errors/500.html"), 500

    @app.after_request
    def security_headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault("Permissions-Policy", "camera=(self), microphone=(), geolocation=()")
        return resp

    @app.template_filter("dict_with")
    def dict_with(d, key, value):
        out = dict(d)
        out[key] = value
        return out

    @app.template_filter("pretty")
    def pretty(s):
        return (s or "").replace("_", " ").capitalize()

    @app.template_filter("inr")
    def inr(v):
        return "\u20b9{:,.2f}".format(v or 0)

    def product_image(p):
        from flask import url_for
        path = p["image_path"] if "image_path" in p.keys() else None
        if not path:
            return None
        if path.startswith("static:"):
            return url_for("static", filename=path[7:])
        return url_for("products.image", product_id=p["id"])

    # Globals are visible inside imported macros (context-processor values are not).
    app.jinja_env.globals.update(category_icons=CATEGORY_ICONS, product_image=product_image)

    @app.context_processor
    def inject_globals():
        from flask import g
        from services.notifications import unread_count
        brand = app.config["BRAND_NAME"]
        a, b = (brand[:-4], brand[-4:]) if brand.lower().endswith("cart") and len(brand) > 4 else (brand, "")

        n = 0
        if getattr(g, "user", None):
            n = unread_count(db.get_db(), g.user["id"])
        return {"brand": brand, "brand_a": a, "brand_b": b, "notif_count": n}

    return app
