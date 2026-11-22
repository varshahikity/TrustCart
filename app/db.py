import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

import click
from flask import current_app, g

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "database" / "schema.sql"
SCHEMA_VERSION = 5


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(current_app.config["DATABASE"], timeout=15)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
        g.db.execute("PRAGMA journal_mode = WAL")
    return g.db


def close_db(_e=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def _existing_version(conn):
    has_users = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'").fetchone()
    if not has_users:
        return None  # fresh database
    has_meta = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_meta'").fetchone()
    if not has_meta:
        return 0
    row = conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
    return int(row[0]) if row else 0


def init_db():
    """Create tables on a fresh database. Refuses to touch an older schema."""
    conn = get_db()
    version = _existing_version(conn)
    if version == 3:
        _migrate_3_to_4(conn)
        _migrate_4_to_5(conn)
    elif version == 4:
        _migrate_4_to_5(conn)
    elif version is not None and version < 3:
        raise click.ClickException(
            f"This database uses an older schema (v{version}, need v{SCHEMA_VERSION}). "
            "Run: python -m flask --app app reset-db   (your old file is backed up first)")
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    conn.execute("UPDATE schema_meta SET value=? WHERE key='schema_version'", (str(SCHEMA_VERSION),))
    conn.commit()


def _columns(conn, table):
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _migrate_4_to_5(conn):
    """Adds the GST fields to seller_profiles; the new GST tables come from schema.sql."""
    for col in ("gstin", "seller_role", "gst_status"):
        if col not in _columns(conn, "seller_profiles"):
            conn.execute(f"ALTER TABLE seller_profiles ADD COLUMN {col} TEXT")
    conn.commit()


def _migrate_3_to_4(conn):
    """In-place upgrade that keeps all data: new nullable columns, then the new table (created by schema.sql)."""
    for table, col, ddl in (("seller_profiles", "match_percent", "REAL"),
                            ("verification_runs", "match_percent", "REAL"),
                            ("verification_runs", "decision", "TEXT")):
        if col not in _columns(conn, table):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
    conn.commit()


@click.command("init-db")
def init_db_command():
    """Create all tables on a fresh database."""
    init_db()
    click.echo("Database initialised.")


@click.command("reset-db")
@click.option("--yes", is_flag=True, help="Skip the confirmation prompt.")
def reset_db_command(yes):
    """Back up the current database, then create a fresh one with the latest schema."""
    path = Path(current_app.config["DATABASE"])
    if path.exists():
        if not yes:
            click.confirm(f"Back up and replace {path}?", abort=True)
        close_db()
        backups = path.parent / "backups"
        backups.mkdir(exist_ok=True)
        dest = backups / f"{path.stem}-{datetime.now():%Y%m%d-%H%M%S}.db"
        shutil.copy2(path, dest)
        for suffix in ("-wal", "-shm"):
            p = Path(str(path) + suffix)
            if p.exists():
                p.unlink()
        path.unlink()
        click.echo(f"Old database backed up to {dest}")
    init_db()
    click.echo("Fresh database created. Uploaded files were not touched.")


@click.command("seed-demo")
def seed_demo_command():
    """Insert synthetic demo sellers (with verified documents), customers and sample products (safe to repeat)."""
    from database.seed_demo_data import prune_removed_products, seed, verify_seeded_sellers
    init_db()
    click.echo(seed(get_db()))
    click.echo(prune_removed_products(get_db(), current_app.static_folder))
    click.echo(verify_seeded_sellers(current_app._get_current_object()))


@click.command("prune-demo-products")
def prune_demo_products_command():
    """Remove the sample products that are no longer part of the demo set (safe to repeat)."""
    from database.seed_demo_data import prune_removed_products
    init_db()
    click.echo(prune_removed_products(get_db(), current_app.static_folder))


@click.command("seed-qr-demo")
def seed_qr_demo_command():
    """Create demo orders whose tokens match the sample QR images (safe to repeat)."""
    from database.seed_demo_data import seed, seed_qr_orders, verify_seeded_sellers
    init_db()
    seed(get_db())
    verify_seeded_sellers(current_app._get_current_object())
    click.echo(seed_qr_orders(get_db(), current_app.config))


def init_app(app):
    app.teardown_appcontext(close_db)
    for cmd in (init_db_command, reset_db_command, seed_demo_command, seed_qr_demo_command, prune_demo_products_command):
        app.cli.add_command(cmd)
