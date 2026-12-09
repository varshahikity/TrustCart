import re
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

import click
from flask import current_app, g
from flask.cli import with_appcontext

try:
    import psycopg
    from psycopg.rows import dict_row
    IntegrityError = (sqlite3.IntegrityError, psycopg.IntegrityError)
except ImportError:  # local fallback when psycopg is not installed
    psycopg = None
    dict_row = None
    IntegrityError = (sqlite3.IntegrityError,)

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "database" / "schema.sql"
PG_SCHEMA_PATH = Path(__file__).resolve().parent.parent / "database" / "schema_pg.sql"
SCHEMA_VERSION = 5


class PgRow(dict):
    """Dict-like row that also supports integer indexing (like sqlite3.Row)."""

    def __getitem__(self, key):
        if isinstance(key, (int, slice)):
            return list(self.values())[key]
        return super().__getitem__(key)


class PgCursor:
    def __init__(self, cur, lastrowid=None):
        self._cur = cur
        self.lastrowid = lastrowid
        self.rowcount = cur.rowcount

    def fetchone(self):
        row = self._cur.fetchone()
        return PgRow(row) if row is not None else None

    def fetchall(self):
        return [PgRow(r) for r in self._cur.fetchall()]

    def __iter__(self):
        for r in self._cur:
            yield PgRow(r)


def _replace_qmarks(sql):
    out = []
    in_single = False
    i = 0
    while i < len(sql):
        ch = sql[i]
        if ch == "'":
            out.append(ch)
            if in_single and i + 1 < len(sql) and sql[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            in_single = not in_single
        elif ch == "?" and not in_single:
            out.append("%s")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def translate_sql_for_pg(sql):
    """Translate TrustCart's SQLite SQL into PostgreSQL-compatible SQL."""
    s = sql.strip()
    if re.fullmatch(r"BEGIN\s+IMMEDIATE", s, re.I):
        return "BEGIN", False

    s = re.sub(
        r"datetime\(\s*'now'\s*,\s*\?\s*\)",
        "to_char((timezone('UTC', now()) + (?)::interval), 'YYYY-MM-DD HH24:MI:SS')",
        s,
        flags=re.I,
    )
    s = re.sub(
        r"datetime\(\s*'now'\s*\)",
        "to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS')",
        s,
        flags=re.I,
    )
    s = re.sub(r"\s+COLLATE\s+NOCASE\b", "", s, flags=re.I)
    s = re.sub(r"\bLIKE\b", "ILIKE", s)

    ignore_conflict = bool(re.match(r"^\s*INSERT\s+OR\s+IGNORE\s+INTO\b", s, re.I))
    if ignore_conflict:
        s = re.sub(r"^\s*INSERT\s+OR\s+IGNORE\s+INTO\b", "INSERT INTO", s, count=1, flags=re.I)
        if "ON CONFLICT" not in s.upper():
            s = s.rstrip(";") + " ON CONFLICT DO NOTHING"

    s = _replace_qmarks(s)

    wants_id = False
    m = re.match(r"^\s*INSERT\s+INTO\s+([A-Za-z_][A-Za-z0-9_]*)\b", s, re.I)
    if m and m.group(1).lower() != "schema_meta" and "RETURNING" not in s.upper() and not ignore_conflict:
        s = s.rstrip(";") + " RETURNING id"
        wants_id = True
    return s, wants_id


class PgConnection:
    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, params=()):
        pg_sql, wants_id = translate_sql_for_pg(sql)
        cur = self._conn.cursor(row_factory=dict_row)
        cur.execute(pg_sql, tuple(params) if params else ())
        lastrowid = None
        if wants_id:
            row = cur.fetchone()
            if row is not None and "id" in row:
                lastrowid = row["id"]
        return PgCursor(cur, lastrowid=lastrowid)

    def executescript(self, script):
        cur = self._conn.cursor()
        cur.execute(script)
        return cur

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


def is_postgres(app=None):
    cfg = (app or current_app).config
    return bool(cfg.get("DATABASE_URL"))


def get_db():
    if "db" not in g:
        if is_postgres():
            if psycopg is None:
                raise RuntimeError("DATABASE_URL is set, but psycopg is not installed.")
            raw = psycopg.connect(current_app.config["DATABASE_URL"], connect_timeout=15)
            g.db = PgConnection(raw)
        else:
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
    """Create tables on a fresh database. Upgrades SQLite v3/v4 in place."""
    conn = get_db()
    if is_postgres():
        conn.executescript(PG_SCHEMA_PATH.read_text(encoding="utf-8"))
        conn.execute("UPDATE schema_meta SET value=? WHERE key='schema_version'", (str(SCHEMA_VERSION),))
        conn.commit()
        return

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
@with_appcontext
def init_db_command():
    """Create all tables on a fresh database."""
    init_db()
    click.echo("Database initialised.")


@click.command("reset-db")
@with_appcontext
@click.option("--yes", is_flag=True, help="Skip the confirmation prompt.")
def reset_db_command(yes):
    """Back up the current SQLite database, then create a fresh one with the latest schema."""
    if is_postgres():
        raise click.ClickException("reset-db is only supported for local SQLite databases.")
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
@with_appcontext
def seed_demo_command():
    """Insert synthetic demo sellers (with verified documents), customers and sample products (safe to repeat)."""
    from database.seed_demo_data import prune_removed_products, seed, verify_seeded_sellers
    init_db()
    click.echo(seed(get_db()))
    click.echo(prune_removed_products(get_db(), current_app.static_folder))
    click.echo(verify_seeded_sellers(current_app._get_current_object()))


@click.command("prune-demo-products")
@with_appcontext
def prune_demo_products_command():
    """Remove the sample products that are no longer part of the demo set (safe to repeat)."""
    from database.seed_demo_data import prune_removed_products
    init_db()
    click.echo(prune_removed_products(get_db(), current_app.static_folder))


@click.command("seed-qr-demo")
@with_appcontext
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
