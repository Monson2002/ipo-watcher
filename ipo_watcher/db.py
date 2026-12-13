# ipo_watcher/db.py
import os
import sqlite3
import hashlib
import datetime

from . import config, d1_connection

SCHEMA = """
CREATE TABLE IF NOT EXISTS companies (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL UNIQUE,
    first_seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS filings (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id        INTEGER NOT NULL REFERENCES companies(id),
    filing_type       TEXT NOT NULL,
    filing_date       TEXT NOT NULL,
    document_url      TEXT NOT NULL,
    source_page_url   TEXT NOT NULL,
    dedup_key         TEXT NOT NULL UNIQUE,
    pdf_path          TEXT,
    pdf_sha256        TEXT,
    discovered_at     TEXT NOT NULL,
    notified_at       TEXT
);

CREATE INDEX IF NOT EXISTS idx_filings_company ON filings(company_id);

CREATE TABLE IF NOT EXISTS gmp_snapshots (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    gmp_rupees  REAL,
    gmp_pct     REAL NOT NULL,
    close_date  TEXT,
    is_listed   INTEGER,
    open_date   TEXT,
    polled_at   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_gmp_snapshots_company ON gmp_snapshots(company_id);

CREATE TABLE IF NOT EXISTS gmp_notifications (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    gmp_pct     REAL NOT NULL,
    notified_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_gmp_notifications_company ON gmp_notifications(company_id);

CREATE TABLE IF NOT EXISTS application_open_notifications (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    open_date   TEXT NOT NULL,
    notified_at TEXT NOT NULL,
    UNIQUE(company_id, open_date)
);

CREATE INDEX IF NOT EXISTS idx_application_open_notifications_company ON application_open_notifications(company_id);

CREATE TABLE IF NOT EXISTS watched_companies (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    watched_at  TEXT NOT NULL,
    UNIQUE(company_id)
);

CREATE TABLE IF NOT EXISTS watch_digest_notifications (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    digest_date TEXT NOT NULL,
    notified_at TEXT NOT NULL,
    UNIQUE(company_id, digest_date)
);

CREATE TABLE IF NOT EXISTS listing_day_notifications (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    notified_at TEXT NOT NULL,
    UNIQUE(company_id)
);
"""


def connect(db_path):
    cloudflare_vars = (config.CLOUDFLARE_ACCOUNT_ID, config.CLOUDFLARE_D1_DATABASE_ID, config.CLOUDFLARE_API_TOKEN)
    if any(cloudflare_vars) and not all(cloudflare_vars):
        raise RuntimeError(
            "Partial Cloudflare D1 configuration: CLOUDFLARE_ACCOUNT_ID, "
            "CLOUDFLARE_D1_DATABASE_ID, and CLOUDFLARE_API_TOKEN must all be "
            "set together, or all left unset."
        )
    if all(cloudflare_vars):
        return d1_connection.D1Connection(*cloudflare_vars)
    if os.environ.get("GITHUB_ACTIONS"):
        raise RuntimeError(
            "Running in GitHub Actions but Cloudflare D1 is not configured - "
            "refusing to silently fall back to a throwaway local sqlite file "
            "in production."
        )
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn):
    conn.executescript(SCHEMA)
    # CREATE TABLE IF NOT EXISTS is a no-op against a table that already
    # exists, so a new column added to SCHEMA never reaches a real,
    # already-deployed DB — confirmed live 2026-11-22, the real DB was
    # missing open_date and every poll would crash on the first INSERT.
    _ensure_column(conn, "gmp_snapshots", "open_date", "TEXT")
    _ensure_column(conn, "gmp_snapshots", "listing_price", "REAL")
    _ensure_column(conn, "gmp_snapshots", "listing_gain_percent", "REAL")
    conn.commit()


def _ensure_column(conn, table, column, column_type):
    cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {column_type}")


def _now_iso():
    return datetime.datetime.now(config.IST).isoformat(timespec="seconds")


def _compute_dedup_key(company_name, filing_type, filing_date, document_url):
    raw = f"{company_name}|{filing_type}|{filing_date}|{document_url}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _get_or_create_company(conn, name):
    row = conn.execute("SELECT id FROM companies WHERE name = ?", (name,)).fetchone()
    if row:
        return row["id"], False
    cur = conn.execute(
        "INSERT INTO companies (name, first_seen_at) VALUES (?, ?)",
        (name, _now_iso()),
    )
    conn.commit()
    return cur.lastrowid, True


def upsert_filing(conn, company_name, filing_type, filing_date, document_url, source_page_url):
    company_id, is_new_company = _get_or_create_company(conn, company_name)
    dedup_key = _compute_dedup_key(company_name, filing_type, filing_date, document_url)
    cur = conn.execute(
        """INSERT OR IGNORE INTO filings
           (company_id, filing_type, filing_date, document_url, source_page_url, dedup_key, discovered_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (company_id, filing_type, filing_date, document_url, source_page_url, dedup_key, _now_iso()),
    )
    conn.commit()
    is_new_filing = cur.rowcount == 1
    return {
        "filing_id": cur.lastrowid if is_new_filing else None,
        "is_new_filing": is_new_filing,
        "is_new_company": is_new_company,
    }


def get_unnotified_filings(conn):
    return conn.execute(
        """SELECT f.*, c.name AS company_name,
                  (SELECT COUNT(*) FROM filings f2
                     WHERE f2.company_id = f.company_id AND f2.id < f.id) = 0 AS is_first_filing
           FROM filings f JOIN companies c ON c.id = f.company_id
           WHERE f.notified_at IS NULL
           ORDER BY f.id ASC"""
    ).fetchall()


def mark_notified(conn, filing_ids):
    if not filing_ids:
        return
    ts = _now_iso()
    conn.executemany(
        "UPDATE filings SET notified_at = ? WHERE id = ?",
        [(ts, fid) for fid in filing_ids],
    )
    conn.commit()


def get_filings_needing_download(conn):
    return conn.execute(
        """SELECT f.*, c.name AS company_name
           FROM filings f JOIN companies c ON c.id = f.company_id
           WHERE f.pdf_path IS NULL"""
    ).fetchall()


def set_pdf_info(conn, filing_id, pdf_path, pdf_sha256):
    conn.execute(
        "UPDATE filings SET pdf_path = ?, pdf_sha256 = ? WHERE id = ?",
        (pdf_path, pdf_sha256, filing_id),
    )
    conn.commit()


def record_gmp_snapshot(
    conn, company_id, gmp_pct, gmp_rupees=None, close_date=None, is_listed=None,
    open_date=None, listing_price=None, listing_gain_percent=None,
):
    conn.execute(
        """INSERT INTO gmp_snapshots
           (company_id, gmp_rupees, gmp_pct, close_date, is_listed, open_date,
            listing_price, listing_gain_percent, polled_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            company_id,
            gmp_rupees,
            gmp_pct,
            close_date,
            None if is_listed is None else int(is_listed),
            open_date,
            listing_price,
            listing_gain_percent,
            _now_iso(),
        ),
    )
    conn.commit()


def has_notified_application_open(conn, company_id, open_date):
    row = conn.execute(
        "SELECT 1 FROM application_open_notifications WHERE company_id = ? AND open_date = ? LIMIT 1",
        (company_id, open_date),
    ).fetchone()
    return row is not None


def record_application_open_notification(conn, company_id, open_date):
    conn.execute(
        "INSERT OR IGNORE INTO application_open_notifications (company_id, open_date, notified_at) VALUES (?, ?, ?)",
        (company_id, open_date, _now_iso()),
    )
    conn.commit()


def get_latest_gmp_pct(conn, company_id):
    row = conn.execute(
        "SELECT gmp_pct FROM gmp_snapshots WHERE company_id = ? ORDER BY polled_at DESC, id DESC LIMIT 1",
        (company_id,),
    ).fetchone()
    return row["gmp_pct"] if row else None


def get_latest_close_date(conn, company_id):
    row = conn.execute(
        "SELECT close_date FROM gmp_snapshots WHERE company_id = ? ORDER BY polled_at DESC, id DESC LIMIT 1",
        (company_id,),
    ).fetchone()
    return row["close_date"] if row else None


def get_latest_is_listed(conn, company_id):
    row = conn.execute(
        "SELECT is_listed FROM gmp_snapshots WHERE company_id = ? ORDER BY polled_at DESC, id DESC LIMIT 1",
        (company_id,),
    ).fetchone()
    if row is None or row["is_listed"] is None:
        return None
    return bool(row["is_listed"])


def record_gmp_notification(conn, company_id, gmp_pct):
    conn.execute(
        "INSERT INTO gmp_notifications (company_id, gmp_pct, notified_at) VALUES (?, ?, ?)",
        (company_id, gmp_pct, _now_iso()),
    )
    conn.commit()


def get_last_notified_gmp_pct(conn, company_id):
    row = conn.execute(
        "SELECT gmp_pct FROM gmp_notifications WHERE company_id = ? ORDER BY notified_at DESC, id DESC LIMIT 1",
        (company_id,),
    ).fetchone()
    return row["gmp_pct"] if row else None


def get_notified_company_ids(conn):
    return [
        row["company_id"]
        for row in conn.execute("SELECT DISTINCT company_id FROM gmp_notifications")
    ]


def get_filing_notified_company_ids(conn):
    return [
        row["company_id"]
        for row in conn.execute(
            "SELECT DISTINCT company_id FROM filings WHERE notified_at IS NOT NULL"
        )
    ]


def add_watch(conn, company_id):
    conn.execute(
        "INSERT OR IGNORE INTO watched_companies (company_id, watched_at) VALUES (?, ?)",
        (company_id, _now_iso()),
    )
    conn.commit()


def remove_watch(conn, company_id):
    conn.execute("DELETE FROM watched_companies WHERE company_id = ?", (company_id,))
    conn.commit()


def is_watching(conn, company_id):
    row = conn.execute(
        "SELECT 1 FROM watched_companies WHERE company_id = ? LIMIT 1", (company_id,)
    ).fetchone()
    return row is not None


def get_watched_company_ids(conn):
    return [row["company_id"] for row in conn.execute("SELECT company_id FROM watched_companies")]


def has_sent_watch_digest_today(conn, company_id, digest_date):
    row = conn.execute(
        "SELECT 1 FROM watch_digest_notifications WHERE company_id = ? AND digest_date = ? LIMIT 1",
        (company_id, digest_date),
    ).fetchone()
    return row is not None


def record_watch_digest_notification(conn, company_id, digest_date):
    conn.execute(
        "INSERT OR IGNORE INTO watch_digest_notifications (company_id, digest_date, notified_at) VALUES (?, ?, ?)",
        (company_id, digest_date, _now_iso()),
    )
    conn.commit()


def has_notified_listing_day(conn, company_id):
    row = conn.execute(
        "SELECT 1 FROM listing_day_notifications WHERE company_id = ? LIMIT 1", (company_id,)
    ).fetchone()
    return row is not None


def record_listing_day_notification(conn, company_id):
    conn.execute(
        "INSERT OR IGNORE INTO listing_day_notifications (company_id, notified_at) VALUES (?, ?)",
        (company_id, _now_iso()),
    )
    conn.commit()
