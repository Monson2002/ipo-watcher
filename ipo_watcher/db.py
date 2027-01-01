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

CREATE TABLE IF NOT EXISTS ipo_snapshots (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id       INTEGER NOT NULL REFERENCES companies(id),
    status           TEXT,
    open_date        TEXT,
    close_date       TEXT,
    listing_date     TEXT,
    listing_price    REAL,
    listing_gain_pct REAL,
    qib_times        REAL,
    nii_times        REAL,
    retail_times     REAL,
    total_times      REAL,
    polled_at        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ipo_snapshots_company ON ipo_snapshots(company_id);

CREATE TABLE IF NOT EXISTS subscription_threshold_notifications (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    metric      TEXT NOT NULL,
    level       REAL NOT NULL,
    notified_at TEXT NOT NULL,
    UNIQUE(company_id, metric, level)
);

CREATE TABLE IF NOT EXISTS subscribers (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    email           TEXT NOT NULL UNIQUE,
    name            TEXT,
    active          INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT NOT NULL,
    unsubscribed_at TEXT
);

CREATE TABLE IF NOT EXISTS subscriber_watches (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    subscriber_id INTEGER NOT NULL REFERENCES subscribers(id),
    company_id    INTEGER NOT NULL REFERENCES companies(id),
    watched_at    TEXT NOT NULL,
    UNIQUE(subscriber_id, company_id)
);

CREATE TABLE IF NOT EXISTS subscriber_watch_digest_notifications (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    subscriber_id INTEGER NOT NULL REFERENCES subscribers(id),
    company_id    INTEGER NOT NULL REFERENCES companies(id),
    digest_date   TEXT NOT NULL,
    notified_at   TEXT NOT NULL,
    UNIQUE(subscriber_id, company_id, digest_date)
);

CREATE TABLE IF NOT EXISTS subscriber_listing_day_notifications (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    subscriber_id INTEGER NOT NULL REFERENCES subscribers(id),
    company_id    INTEGER NOT NULL REFERENCES companies(id),
    notified_at   TEXT NOT NULL,
    UNIQUE(subscriber_id, company_id)
);

CREATE TABLE IF NOT EXISTS migrations (
    name       TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL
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
    _backfill_ipo_snapshots(conn)
    _seed_owner(conn)
    conn.commit()


def _seed_owner(conn):
    # Separate idempotent statements, no transaction (D1 has none). The copy
    # of the frozen single-user tables is gated on the 'owner_watch_copy'
    # marker, written last: a failure mid-way retries next run, and once
    # written a later unwatch is never undone by re-copying.
    email = _normalize_email(config.ALERT_TO)
    if not email:
        return
    conn.execute(
        "INSERT OR IGNORE INTO subscribers (email, name, active, created_at) VALUES (?, 'Owner', 1, ?)",
        (email, _now_iso()),
    )
    if conn.execute("SELECT 1 FROM migrations WHERE name = 'owner_watch_copy'").fetchone():
        return
    owner_id = get_subscriber_by_email(conn, email)["id"]
    conn.execute(
        """INSERT OR IGNORE INTO subscriber_watches (subscriber_id, company_id, watched_at)
           SELECT ?, company_id, watched_at FROM watched_companies""",
        (owner_id,),
    )
    conn.execute(
        """INSERT OR IGNORE INTO subscriber_watch_digest_notifications
           (subscriber_id, company_id, digest_date, notified_at)
           SELECT ?, company_id, digest_date, notified_at FROM watch_digest_notifications""",
        (owner_id,),
    )
    conn.execute(
        """INSERT OR IGNORE INTO subscriber_listing_day_notifications (subscriber_id, company_id, notified_at)
           SELECT ?, company_id, notified_at FROM listing_day_notifications""",
        (owner_id,),
    )
    conn.execute(
        "INSERT OR IGNORE INTO migrations (name, applied_at) VALUES ('owner_watch_copy', ?)", (_now_iso(),)
    )


def _backfill_ipo_snapshots(conn):
    # One-time seed from the latest gmp_snapshots row per company, so an
    # already-listed company outside the v3 20-row window is still rejected.
    if conn.execute("SELECT 1 FROM ipo_snapshots LIMIT 1").fetchone():
        return
    conn.execute(
        """INSERT INTO ipo_snapshots (company_id, status, open_date, close_date, polled_at)
           SELECT g.company_id, CASE WHEN g.is_listed = 1 THEN 'listed' END, g.open_date, g.close_date, g.polled_at
           FROM gmp_snapshots g
           WHERE g.id IN (SELECT MAX(id) FROM gmp_snapshots GROUP BY company_id)"""
    )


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


def record_ipo_snapshot(
    conn, company_id, *, status=None, open_date=None, close_date=None, listing_date=None,
    listing_price=None, listing_gain_pct=None, qib_times=None, nii_times=None,
    retail_times=None, total_times=None,
):
    conn.execute(
        """INSERT INTO ipo_snapshots
           (company_id, status, open_date, close_date, listing_date, listing_price,
            listing_gain_pct, qib_times, nii_times, retail_times, total_times, polled_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (company_id, status, open_date, close_date, listing_date, listing_price,
         listing_gain_pct, qib_times, nii_times, retail_times, total_times, _now_iso()),
    )
    conn.commit()


def get_latest_snapshot(conn, company_id):
    row = conn.execute(
        "SELECT * FROM ipo_snapshots WHERE company_id = ? ORDER BY polled_at DESC, id DESC LIMIT 1",
        (company_id,),
    ).fetchone()
    return dict(row) if row else None


def get_latest_snapshots_with_status(conn, statuses):
    """Each company's latest snapshot, with its name, when that snapshot's
    status is in `statuses` — one query instead of a D1 round trip per
    company (the set of snapshotted companies only ever grows)."""
    placeholders = ", ".join("?" for _ in statuses)
    return [
        dict(r) for r in conn.execute(
            f"""SELECT s.*, c.name AS company_name FROM ipo_snapshots s
                JOIN companies c ON c.id = s.company_id
                WHERE s.id IN (SELECT MAX(id) FROM ipo_snapshots GROUP BY company_id)
                  AND s.status IN ({placeholders})
                ORDER BY s.company_id""",
            tuple(statuses),
        )
    ]


def get_latest_close_date(conn, company_id):
    snap = get_latest_snapshot(conn, company_id)
    return snap["close_date"] if snap else None


def get_latest_is_listed(conn, company_id):
    snap = get_latest_snapshot(conn, company_id)
    if snap is None or snap["status"] is None:
        return None
    return snap["status"] == "listed"


def get_notified_threshold_levels(conn, company_id, metric):
    rows = conn.execute(
        "SELECT level FROM subscription_threshold_notifications WHERE company_id = ? AND metric = ?",
        (company_id, metric),
    )
    return {r["level"] for r in rows}


def record_threshold_notifications(conn, company_id, metric, levels):
    for level in levels:
        conn.execute(
            """INSERT OR IGNORE INTO subscription_threshold_notifications
               (company_id, metric, level, notified_at) VALUES (?, ?, ?, ?)""",
            (company_id, metric, level, _now_iso()),
        )
    conn.commit()


def _normalize_email(email):
    return (email or "").strip().lower()


def add_subscriber(conn, name, email):
    email = _normalize_email(email)
    existing = get_subscriber_by_email(conn, email)
    if existing is None:
        cur = conn.execute(
            "INSERT INTO subscribers (email, name, active, created_at) VALUES (?, ?, 1, ?)",
            (email, name, _now_iso()),
        )
        conn.commit()
        return cur.lastrowid, "added"
    if existing["active"]:
        conn.execute("UPDATE subscribers SET name = ? WHERE id = ?", (name, existing["id"]))
        conn.commit()
        return existing["id"], "updated"
    conn.execute(
        "UPDATE subscribers SET name = ?, active = 1, unsubscribed_at = NULL WHERE id = ?",
        (name, existing["id"]),
    )
    conn.commit()
    return existing["id"], "reactivated"


def get_subscriber(conn, subscriber_id):
    return conn.execute("SELECT * FROM subscribers WHERE id = ?", (subscriber_id,)).fetchone()


def get_subscriber_by_email(conn, email):
    return conn.execute(
        "SELECT * FROM subscribers WHERE email = ?", (_normalize_email(email),)
    ).fetchone()


def get_owner(conn):
    """The owner is whoever ALERT_TO names - never MIN(id)."""
    email = _normalize_email(config.ALERT_TO)
    return get_subscriber_by_email(conn, email) if email else None


def get_active_subscribers(conn):
    return conn.execute("SELECT * FROM subscribers WHERE active = 1 ORDER BY id").fetchall()


def list_subscribers(conn):
    return conn.execute("SELECT * FROM subscribers ORDER BY id").fetchall()


def deactivate_subscriber(conn, subscriber_id):
    # active = 1 guard keeps a repeat unsubscribe from moving unsubscribed_at.
    conn.execute(
        "UPDATE subscribers SET active = 0, unsubscribed_at = ? WHERE id = ? AND active = 1",
        (_now_iso(), subscriber_id),
    )
    conn.commit()


def add_watch(conn, subscriber_id, company_id):
    conn.execute(
        "INSERT OR IGNORE INTO subscriber_watches (subscriber_id, company_id, watched_at) VALUES (?, ?, ?)",
        (subscriber_id, company_id, _now_iso()),
    )
    conn.commit()


def remove_watch(conn, subscriber_id, company_id):
    conn.execute(
        "DELETE FROM subscriber_watches WHERE subscriber_id = ? AND company_id = ?",
        (subscriber_id, company_id),
    )
    conn.commit()


def is_watching(conn, subscriber_id, company_id):
    row = conn.execute(
        "SELECT 1 FROM subscriber_watches WHERE subscriber_id = ? AND company_id = ? LIMIT 1",
        (subscriber_id, company_id),
    ).fetchone()
    return row is not None


def get_watched_company_ids(conn, subscriber_id):
    return [
        row["company_id"] for row in conn.execute(
            "SELECT company_id FROM subscriber_watches WHERE subscriber_id = ? ORDER BY company_id",
            (subscriber_id,),
        )
    ]


def has_sent_watch_digest_today(conn, subscriber_id, company_id, digest_date):
    row = conn.execute(
        """SELECT 1 FROM subscriber_watch_digest_notifications
           WHERE subscriber_id = ? AND company_id = ? AND digest_date = ? LIMIT 1""",
        (subscriber_id, company_id, digest_date),
    ).fetchone()
    return row is not None


def record_watch_digest_notification(conn, subscriber_id, company_id, digest_date):
    conn.execute(
        """INSERT OR IGNORE INTO subscriber_watch_digest_notifications
           (subscriber_id, company_id, digest_date, notified_at) VALUES (?, ?, ?, ?)""",
        (subscriber_id, company_id, digest_date, _now_iso()),
    )
    conn.commit()


def has_notified_listing_day(conn, subscriber_id, company_id):
    row = conn.execute(
        "SELECT 1 FROM subscriber_listing_day_notifications WHERE subscriber_id = ? AND company_id = ? LIMIT 1",
        (subscriber_id, company_id),
    ).fetchone()
    return row is not None


def record_listing_day_notification(conn, subscriber_id, company_id):
    conn.execute(
        """INSERT OR IGNORE INTO subscriber_listing_day_notifications
           (subscriber_id, company_id, notified_at) VALUES (?, ?, ?)""",
        (subscriber_id, company_id, _now_iso()),
    )
    conn.commit()


def get_companies_with_pending_listing_day_watchers(conn):
    """Company ids some active subscriber watches and hasn't yet been sent
    the listing-day email for. One query per poll, not one per company."""
    return {
        row["company_id"] for row in conn.execute(
            """SELECT DISTINCT w.company_id FROM subscriber_watches w JOIN subscribers s ON s.id = w.subscriber_id
               WHERE s.active = 1
                 AND NOT EXISTS (SELECT 1 FROM subscriber_listing_day_notifications n
                                 WHERE n.subscriber_id = w.subscriber_id AND n.company_id = w.company_id)"""
        )
    }
