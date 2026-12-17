import re
import shutil
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse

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


def _split_sql_statements(script):
    """Split a DDL/seed SQL script into standalone non-empty statements."""
    statements, buf = [], []
    in_single = False
    i = 0
    n = len(script)
    while i < n:
        ch = script[i]
        if not in_single and ch == "-" and i + 1 < n and script[i + 1] == "-":
            while i < n and script[i] != "\n":
                i += 1
            continue
        if ch == "'":
            buf.append(ch)
            if in_single and i + 1 < n and script[i + 1] == "'":
                buf.append("'")
                i += 2
                continue
            in_single = not in_single
        elif ch == ";" and not in_single:
            stmt = "".join(buf).strip()
            if stmt:
                statements.append(stmt)
            buf = []
        else:
            buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        statements.append(tail)
    return statements


class PgConnection:
    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, params=()):
        if re.fullmatch(r"BEGIN(\s+IMMEDIATE)?", sql.strip(), re.I):
            if psycopg is not None and self._conn.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS:
                return PgCursor(_NoOpCursor())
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
        for stmt in _split_sql_statements(script):
            cur.execute(stmt)
        return cur

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


class _NoOpCursor:
    rowcount = 0

    def fetchone(self):
        return None

    def fetchall(self):
        return []

    def __iter__(self):
        return iter(())


def is_postgres(app=None):
    cfg = (app or current_app).config
    return bool(cfg.get("DATABASE_URL"))


def _connect_postgres(dsn, retries=4, delay=2.5):
    last_exc = None
    for attempt in range(1, retries + 1):
        try:
            return psycopg.connect(dsn, connect_timeout=15)
        except psycopg.OperationalError as exc:
            last_exc = exc
            if attempt < retries:
                current_app.logger.warning(
                    "PostgreSQL connection attempt %d/%d failed (%s); retrying in %.1fs...",
                    attempt, retries, exc, delay,
                )
                time.sleep(delay)
    host = urlparse(dsn).hostname or "<unknown>"
    raise psycopg.OperationalError(
        f"{last_exc} — Verify that trustcart-ai and trustcart-db are in the SAME Render region, "
        f"trustcart-db is active, and DATABASE_URL points to the current database host (currently '{host}')."
    ) from last_exc


def get_db():
    if "db" not in g:
        if is_postgres():
            if psycopg is None:
                raise RuntimeError("DATABASE_URL is set, but psycopg is not installed.")
            raw = _connect_postgres(current_app.config["DATABASE_URL"])
            g.db = PgConnection(raw)
        else:
            if (current_app.config.get("REQUIRE_POSTGRES")) and not current_app.config.get("TESTING"):
                raise RuntimeError("DATABASE_URL is required in production; refusing SQLite fallback.")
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


@click.command("check-db")
@with_appcontext
def check_db_command():
    """Verify database connectivity before initialization or server startup."""
    row = get_db().execute("SELECT 1").fetchone()
    if not row or row[0] != 1:
        raise click.ClickException("Database health query returned an unexpected result.")
    if is_postgres():
        parsed = urlparse(current_app.config["DATABASE_URL"])
        sslmode = parse_qs(parsed.query).get("sslmode", ["default"])[0]
        click.echo(f"PostgreSQL connection verified (host={parsed.hostname or 'unknown'}, sslmode={sslmode}).")
    else:
        click.echo(f"SQLite connection verified (path={current_app.config['DATABASE']}).")


def init_app(app):
    app.teardown_appcontext(close_db)
    for cmd in (check_db_command, init_db_command, reset_db_command, seed_demo_command, seed_qr_demo_command, prune_demo_products_command):
        app.cli.add_command(cmd)
