"""Deployment readiness tests: /healthz, ProxyFix, PostgreSQL SQL translation, PgRow, and bootstrap-admin CLI."""
from pathlib import Path

from werkzeug.middleware.proxy_fix import ProxyFix

from app import create_app
from app.db import PgRow, translate_sql_for_pg


def test_healthz_endpoint(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.get_json() == {"status": "ok"}


def test_proxy_fix_configured(app):
    assert isinstance(app.wsgi_app, ProxyFix)


def test_pg_row_supports_dict_and_index_access():
    row = PgRow({"id": 42, "status": "approved"})
    assert row["id"] == 42
    assert row["status"] == "approved"
    assert row[0] == 42
    assert row[1] == "approved"


def test_translate_sql_for_pg_variants():
    sql, wants_id = translate_sql_for_pg("BEGIN IMMEDIATE")
    assert sql == "BEGIN"
    assert wants_id is False

    sql, wants_id = translate_sql_for_pg(
        "INSERT INTO users (name,email,password_hash,role) VALUES (?,?,?,'admin')"
    )
    assert sql == "INSERT INTO users (name,email,password_hash,role) VALUES (%s,%s,%s,'admin') RETURNING id"
    assert wants_id is True

    sql, wants_id = translate_sql_for_pg(
        "INSERT OR IGNORE INTO schema_meta VALUES ('schema_version','5')"
    )
    assert "ON CONFLICT DO NOTHING" in sql
    assert "INSERT OR IGNORE" not in sql
    assert wants_id is False

    sql, _ = translate_sql_for_pg(
        "UPDATE seller_profiles SET reviewed_at=datetime('now') WHERE registration_number=? COLLATE NOCASE"
    )
    assert "timezone('UTC', now())" in sql
    assert "COLLATE NOCASE" not in sql
    assert "%s" in sql

    sql, _ = translate_sql_for_pg("SELECT datetime('now', ?) FROM products WHERE name LIKE ?")
    assert "(%s)::interval" in sql
    assert "ILIKE %s" in sql


def test_bootstrap_admin_cli(tmp_path, monkeypatch):
    app = create_app({
        "TESTING": True,
        "WTF_CSRF_ENABLED": False,
        "RATE_LIMIT_ENABLED": False,
        "DATABASE": str(tmp_path / "boot.db"),
        "UPLOAD_FOLDER": str(tmp_path / "uploads"),
    })
    runner = app.test_cli_runner()
    chk_res = runner.invoke(args=["check-db"])
    assert chk_res.exit_code == 0 and "connection verified" in chk_res.output.lower()
    init_res = runner.invoke(args=["init-db"])
    assert init_res.exit_code == 0

    monkeypatch.delenv("ADMIN_EMAIL", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    res = runner.invoke(args=["bootstrap-admin"])
    assert res.exit_code == 0
    assert "skipping" in res.output.lower()

    monkeypatch.setenv("ADMIN_EMAIL", "Admin.Boot@TrustCart.local")
    monkeypatch.setenv("ADMIN_PASSWORD", "StrongPass99")
    monkeypatch.setenv("ADMIN_NAME", "Ops Admin")
    res = runner.invoke(args=["bootstrap-admin"])
    assert res.exit_code == 0
    assert "created" in res.output.lower()

    # Running a second time is idempotent
    res2 = runner.invoke(args=["bootstrap-admin"])
    assert res2.exit_code == 0
    assert "already exists" in res2.output.lower()


def test_schema_pg_file_exists_and_has_core_tables():
    schema_pg = Path(__file__).resolve().parent.parent / "database" / "schema_pg.sql"
    text = schema_pg.read_text(encoding="utf-8")
    for table in (
        "users",
        "seller_profiles",
        "seller_documents",
        "products",
        "orders",
        "order_verification_tokens",
        "mismatch_reports",
    ):
        assert f"CREATE TABLE IF NOT EXISTS {table}" in text


def test_normalize_database_url_and_render_postgres_requirement(monkeypatch):
    import pytest
    from config import normalize_database_url
    from app.db import _split_sql_statements

    assert normalize_database_url("postgres://u:p@dpg-abc-a/trustcart") == "postgresql://u:p@dpg-abc-a/trustcart"
    assert normalize_database_url(
        "postgres://u:p@dpg-abc-a.oregon-postgres.render.com/trustcart"
    ) == "postgresql://u:p@dpg-abc-a.oregon-postgres.render.com/trustcart?sslmode=require"
    assert normalize_database_url(
        "postgresql://u:p@dpg-abc-a.oregon-postgres.render.com/trustcart?sslmode=verify-full"
    ).endswith("sslmode=verify-full")
    # Duplicate sslmode parameters (e.g. ?sslmode=require&sslmode=require) are collapsed to one
    deduped = normalize_database_url(
        "postgres://u:p@dpg-abc-a.ohio-postgres.render.com/trustcart?sslmode=require&sslmode=require&connect_timeout=10"
    )
    assert deduped.count("sslmode=") == 1 and "sslmode=require" in deduped and "connect_timeout=10" in deduped

    schema_pg = Path(__file__).resolve().parent.parent / "database" / "schema_pg.sql"
    stmts = _split_sql_statements(schema_pg.read_text(encoding="utf-8"))
    assert len(stmts) >= 20
    assert stmts[0].startswith("CREATE TABLE IF NOT EXISTS schema_meta")
    assert stmts[-1].startswith("INSERT INTO schema_meta")

    monkeypatch.setenv("RENDER", "true")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="DATABASE_URL is required"):
        create_app({"TESTING": False, "REQUIRE_POSTGRES": True, "DATABASE_URL": ""})


def test_seed_qr_orders_restores_missing_qr_png_without_duplicating_rows(app):
    import os
    from app.db import get_db
    from database.seed_demo_data import seed_qr_orders

    qr_file = os.path.join(app.config["UPLOAD_FOLDER"], "qr_codes", "TC-DEMO-0001.png")
    if os.path.isfile(qr_file):
        os.remove(qr_file)
    assert not os.path.isfile(qr_file)
    with app.app_context():
        msg = seed_qr_orders(get_db(), app.config)
        assert "0 created" in msg
    assert os.path.isfile(qr_file)
