# tests/test_db.py
import sqlite3
import pytest

from ipo_watcher import db
from ipo_watcher.d1_connection import D1Connection


@pytest.fixture(autouse=True)
def _no_owner(monkeypatch):
    monkeypatch.setattr(db.config, "ALERT_TO", "")


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    db.init_db(c)
    yield c
    c.close()


def test_ipo_snapshot_close_date_and_is_listed_read_back(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.record_ipo_snapshot(conn, company_id, status="open", close_date="2026-10-20")
    assert db.get_latest_close_date(conn, company_id) == "2026-10-20"
    assert db.get_latest_is_listed(conn, company_id) is False


def test_init_db_creates_tables(conn):
    tables = {
        row["name"]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert {"companies", "filings", "gmp_snapshots", "gmp_notifications"} <= tables


def test_init_db_adds_open_date_column_to_pre_existing_gmp_snapshots_table():
    # Simulates the real production DB: a gmp_snapshots table created
    # before open_date existed in SCHEMA. CREATE TABLE IF NOT EXISTS is a
    # no-op against an existing table, so init_db must separately detect
    # and ALTER TABLE to add the missing column, or every poll crashes
    # with "table gmp_snapshots has no column named open_date".
    conn = db.connect(":memory:")
    conn.execute("""
        CREATE TABLE companies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            first_seen_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE gmp_snapshots (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            company_id  INTEGER NOT NULL REFERENCES companies(id),
            gmp_rupees  REAL,
            gmp_pct     REAL NOT NULL,
            close_date  TEXT,
            is_listed   INTEGER,
            polled_at   TEXT NOT NULL
        )
    """)
    conn.execute(
        "INSERT INTO companies (name, first_seen_at) VALUES ('Acme Robotics Ltd', '2026-01-01T00:00:00+05:30')"
    )
    conn.execute(
        "INSERT INTO gmp_snapshots (company_id, gmp_pct, polled_at) VALUES (1, 5.0, '2026-01-01T00:00:00+05:30')"
    )
    conn.commit()

    db.init_db(conn)

    cols = {row["name"] for row in conn.execute("PRAGMA table_info(gmp_snapshots)")}
    assert "open_date" in cols
    row = conn.execute("SELECT gmp_pct, open_date FROM gmp_snapshots WHERE id = 1").fetchone()
    assert row["gmp_pct"] == 5.0
    assert row["open_date"] is None
    conn.close()


def test_init_db_is_idempotent_when_open_date_column_already_exists(conn):
    # Calling init_db twice (as every real run does, via db.connect + init_db
    # each time) must not raise "duplicate column name".
    db.init_db(conn)
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(gmp_snapshots)")}
    assert "open_date" in cols


def test_has_notified_application_open_returns_false_with_no_prior_notification(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    assert db.has_notified_application_open(conn, company_id, "2026-11-18") is False


def test_has_notified_application_open_returns_true_once_recorded(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.record_application_open_notification(conn, company_id, "2026-11-18")
    assert db.has_notified_application_open(conn, company_id, "2026-11-18") is True


def test_has_notified_application_open_does_not_match_a_different_open_date(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.record_application_open_notification(conn, company_id, "2026-11-18")
    assert db.has_notified_application_open(conn, company_id, "2026-11-19") is False


def test_has_notified_application_open_does_not_leak_between_companies(conn):
    company_a, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    company_b, _ = db._get_or_create_company(conn, "Gaurik Fashions Limited")
    db.record_application_open_notification(conn, company_a, "2026-11-18")
    assert db.has_notified_application_open(conn, company_b, "2026-11-18") is False


def test_has_notified_application_open_is_unaffected_by_unrelated_gmp_snapshots(conn):
    # Regression for the bug a review caught: recording a GMP snapshot
    # that happens to carry the same open_date value (days before the
    # window actually opens) must NOT look like an already-sent
    # notification. Only record_application_open_notification marks it sent.
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.record_ipo_snapshot(conn, company_id, open_date="2026-11-18")
    db.record_ipo_snapshot(conn, company_id, open_date="2026-11-18")
    assert db.has_notified_application_open(conn, company_id, "2026-11-18") is False


def test_record_application_open_notification_is_idempotent_per_company_and_open_date(conn):
    # Defense in depth, matching the filings.dedup_key pattern: a second
    # INSERT for the same (company_id, open_date) must not raise or create
    # a duplicate row, even though code-level dedup is also supposed to
    # prevent this from ever being attempted.
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.record_application_open_notification(conn, company_id, "2026-11-18")
    db.record_application_open_notification(conn, company_id, "2026-11-18")
    count = conn.execute(
        "SELECT COUNT(*) AS n FROM application_open_notifications WHERE company_id = ? AND open_date = ?",
        (company_id, "2026-11-18"),
    ).fetchone()["n"]
    assert count == 1


def test_get_latest_close_date_returns_none_with_no_snapshot(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    assert db.get_latest_close_date(conn, company_id) is None


def test_get_latest_is_listed_returns_none_with_no_snapshot(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    assert db.get_latest_is_listed(conn, company_id) is None


def test_get_latest_is_listed_distinguishes_false_from_no_data(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.record_ipo_snapshot(conn, company_id, status="open")
    assert db.get_latest_is_listed(conn, company_id) is False

    company_id_2, _ = db._get_or_create_company(conn, "Gaurik Fashions Limited")
    assert db.get_latest_is_listed(conn, company_id_2) is None


def test_get_latest_is_listed_picks_most_recent_value(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.record_ipo_snapshot(conn, company_id, status="open")
    db.record_ipo_snapshot(conn, company_id, status="listed")
    assert db.get_latest_is_listed(conn, company_id) is True


def test_upsert_filing_creates_company_on_first_filing(conn):
    result = db.upsert_filing(
        conn,
        company_name="Gaurik Fashions Limited",
        filing_type="Addendum to DRHP",
        filing_date="2026-09-04",
        document_url="https://www.sebi.gov.in/sebi_data/attachdocs/sep-2026/1.PDF",
        source_page_url="https://www.sebi.gov.in/filings/public-issues/sep-2026/gaurik-fashions-limited-addendum-to-drhp_104276.html",
    )
    assert result["is_new_filing"] is True
    assert result["is_new_company"] is True
    company_row = conn.execute(
        "SELECT * FROM companies WHERE name = ?", ("Gaurik Fashions Limited",)
    ).fetchone()
    assert company_row is not None


def test_upsert_filing_is_idempotent(conn):
    args = dict(
        company_name="Acme Robotics Ltd",
        filing_type="DRHP",
        filing_date="2026-09-05",
        document_url="https://www.sebi.gov.in/sebi_data/attachdocs/sep-2026/2.PDF",
        source_page_url="https://www.sebi.gov.in/filings/public-issues/sep-2026/acme-robotics-drhp_1.html",
    )
    first = db.upsert_filing(conn, **args)
    second = db.upsert_filing(conn, **args)
    assert first["is_new_filing"] is True
    assert second["is_new_filing"] is False
    count = conn.execute("SELECT COUNT(*) AS n FROM filings").fetchone()["n"]
    assert count == 1


def test_corrigendum_reuses_existing_company(conn):
    db.upsert_filing(
        conn,
        company_name="Acme Robotics Ltd",
        filing_type="DRHP",
        filing_date="2026-09-05",
        document_url="https://www.sebi.gov.in/sebi_data/attachdocs/sep-2026/2.PDF",
        source_page_url="https://www.sebi.gov.in/filings/public-issues/sep-2026/acme-robotics-drhp_1.html",
    )
    result = db.upsert_filing(
        conn,
        company_name="Acme Robotics Ltd",
        filing_type="Corrigendum to DRHP",
        filing_date="2026-09-06",
        document_url="https://www.sebi.gov.in/sebi_data/attachdocs/sep-2026/3.PDF",
        source_page_url="https://www.sebi.gov.in/filings/public-issues/sep-2026/acme-robotics-corrigendum_2.html",
    )
    assert result["is_new_filing"] is True
    assert result["is_new_company"] is False
    count = conn.execute("SELECT COUNT(*) AS n FROM filings").fetchone()["n"]
    assert count == 2


def test_get_unnotified_filings_marks_first_filing(conn):
    db.upsert_filing(
        conn, company_name="New Co", filing_type="DRHP", filing_date="2026-09-01",
        document_url="https://x/1.pdf", source_page_url="https://x/1.html",
    )
    db.upsert_filing(
        conn, company_name="New Co", filing_type="Corrigendum to DRHP", filing_date="2026-09-02",
        document_url="https://x/2.pdf", source_page_url="https://x/2.html",
    )
    rows = db.get_unnotified_filings(conn)
    assert len(rows) == 2
    assert rows[0]["is_first_filing"] == 1
    assert rows[1]["is_first_filing"] == 0
    assert rows[0]["company_name"] == "New Co"

    db.mark_notified(conn, [r["id"] for r in rows])
    assert db.get_unnotified_filings(conn) == []


def test_get_filings_needing_download_and_set_pdf_info(conn):
    result = db.upsert_filing(
        conn, company_name="New Co", filing_type="DRHP", filing_date="2026-09-01",
        document_url="https://x/1.pdf", source_page_url="https://x/1.html",
    )
    pending = db.get_filings_needing_download(conn)
    assert len(pending) == 1
    assert pending[0]["company_name"] == "New Co"

    db.set_pdf_info(conn, result["filing_id"], "data/pdfs/new_co/1.pdf", "deadbeef")
    assert db.get_filings_needing_download(conn) == []


@pytest.fixture
def sub(conn):
    return db.add_subscriber(conn, "Someone", "someone@x.com")[0]


def test_add_watch_then_is_watching(conn, sub):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    assert db.is_watching(conn, sub, company_id) is False
    db.add_watch(conn, sub, company_id)
    assert db.is_watching(conn, sub, company_id) is True


def test_add_watch_is_idempotent(conn, sub):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, sub, company_id)
    db.add_watch(conn, sub, company_id)  # must not raise
    count = conn.execute(
        "SELECT COUNT(*) AS n FROM subscriber_watches WHERE company_id = ?", (company_id,)
    ).fetchone()["n"]
    assert count == 1


def test_remove_watch_then_is_watching_false(conn, sub):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, sub, company_id)
    db.remove_watch(conn, sub, company_id)
    assert db.is_watching(conn, sub, company_id) is False


def test_remove_watch_on_never_watched_company_is_a_no_op(conn, sub):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.remove_watch(conn, sub, company_id)  # must not raise
    assert db.is_watching(conn, sub, company_id) is False


def test_get_watched_company_ids_returns_only_watched(conn, sub):
    watched_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    unwatched_id, _ = db._get_or_create_company(conn, "Gaurik Fashions Limited")
    db.add_watch(conn, sub, watched_id)
    assert db.get_watched_company_ids(conn, sub) == [watched_id]
    assert unwatched_id not in db.get_watched_company_ids(conn, sub)


def test_watch_digest_notification_round_trip(conn, sub):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    assert db.has_sent_watch_digest_today(conn, sub, company_id, "2026-12-05") is False
    db.record_watch_digest_notification(conn, sub, company_id, "2026-12-05")
    assert db.has_sent_watch_digest_today(conn, sub, company_id, "2026-12-05") is True
    assert db.has_sent_watch_digest_today(conn, sub, company_id, "2026-12-06") is False


def test_listing_day_notification_round_trip(conn, sub):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    assert db.has_notified_listing_day(conn, sub, company_id) is False
    db.record_listing_day_notification(conn, sub, company_id)
    assert db.has_notified_listing_day(conn, sub, company_id) is True


def test_owner_seed_is_idempotent_and_found_by_email(conn, monkeypatch):
    a, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    conn.execute("INSERT INTO watched_companies (company_id, watched_at) VALUES (?, 'x')", (a,))
    conn.execute("INSERT INTO listing_day_notifications (company_id, notified_at) VALUES (?, 'x')", (a,))
    db.add_subscriber(conn, "Friend", "f@x.com")
    monkeypatch.setattr(db.config, "ALERT_TO", " Owner@X.com ")
    for _ in range(3):
        db.init_db(conn)
    owner = db.get_owner(conn)
    assert owner["email"] == "owner@x.com"
    assert owner["id"] != db.get_subscriber_by_email(conn, "f@x.com")["id"]
    assert db.get_watched_company_ids(conn, owner["id"]) == [a]
    assert db.has_notified_listing_day(conn, owner["id"], a)
    assert conn.execute("SELECT COUNT(*) AS n FROM subscriber_watches").fetchone()["n"] == 1


def test_seed_copy_retried_if_marker_missing(conn, monkeypatch):
    # A D1 call failed after the owner INSERT but before the copies: the
    # owner row exists, the marker doesn't, and the old rows are still there.
    a, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    conn.execute("INSERT INTO watched_companies (company_id, watched_at) VALUES (?, 'x')", (a,))
    conn.execute("INSERT INTO listing_day_notifications (company_id, notified_at) VALUES (?, 'x')", (a,))
    conn.execute(
        "INSERT INTO subscribers (email, name, active, created_at) VALUES ('owner@x.com', 'Owner', 1, 'x')"
    )
    monkeypatch.setattr(db.config, "ALERT_TO", "owner@x.com")
    db.init_db(conn)
    owner = db.get_owner(conn)
    assert db.get_watched_company_ids(conn, owner["id"]) == [a]
    assert db.has_notified_listing_day(conn, owner["id"], a)
    assert conn.execute("SELECT 1 FROM migrations WHERE name = 'owner_watch_copy'").fetchone()


def test_seed_copy_not_rerun_after_marker(conn, monkeypatch):
    a, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    conn.execute("INSERT INTO watched_companies (company_id, watched_at) VALUES (?, 'x')", (a,))
    monkeypatch.setattr(db.config, "ALERT_TO", "owner@x.com")
    db.init_db(conn)
    owner = db.get_owner(conn)
    db.remove_watch(conn, owner["id"], a)
    db.init_db(conn)
    assert db.get_watched_company_ids(conn, owner["id"]) == []


def test_seed_skipped_when_alert_to_empty(conn):
    db.init_db(conn)
    assert db.list_subscribers(conn) == []
    assert db.get_owner(conn) is None


def test_add_subscriber_added_updated_reactivated(conn):
    sid, status = db.add_subscriber(conn, "Friend", "f@x.com")
    assert status == "added"
    assert db.add_subscriber(conn, "Friendly", " F@X.com ") == (sid, "updated")
    assert db.get_subscriber(conn, sid)["name"] == "Friendly"
    db.deactivate_subscriber(conn, sid)
    assert db.get_subscriber(conn, sid)["active"] == 0
    assert db.get_subscriber(conn, sid)["unsubscribed_at"] is not None
    assert db.get_active_subscribers(conn) == []
    assert db.add_subscriber(conn, "Back", "f@x.com") == (sid, "reactivated")
    row = db.get_subscriber(conn, sid)
    assert row["active"] == 1 and row["unsubscribed_at"] is None and row["name"] == "Back"


def test_get_companies_with_pending_listing_day_watchers_ignores_inactive_and_notified(conn):
    a, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    b, _ = db._get_or_create_company(conn, "Beta Foods Ltd")
    s1, _ = db.add_subscriber(conn, "One", "one@x.com")
    s2, _ = db.add_subscriber(conn, "Two", "two@x.com")
    assert db.get_companies_with_pending_listing_day_watchers(conn) == set()
    db.add_watch(conn, s1, a)
    db.add_watch(conn, s2, a)
    db.add_watch(conn, s1, b)
    assert db.get_companies_with_pending_listing_day_watchers(conn) == {a, b}
    db.record_listing_day_notification(conn, s1, a)
    assert db.get_companies_with_pending_listing_day_watchers(conn) == {a, b}
    db.deactivate_subscriber(conn, s2)
    assert db.get_companies_with_pending_listing_day_watchers(conn) == {b}


def test_connect_returns_d1_connection_when_cloudflare_config_set(monkeypatch):
    monkeypatch.setattr(db.config, "CLOUDFLARE_ACCOUNT_ID", "acct")
    monkeypatch.setattr(db.config, "CLOUDFLARE_D1_DATABASE_ID", "dbid")
    monkeypatch.setattr(db.config, "CLOUDFLARE_API_TOKEN", "tok")
    conn = db.connect("ignored/path.db")
    assert isinstance(conn, D1Connection)


def test_connect_returns_sqlite_connection_when_cloudflare_config_unset(tmp_path, monkeypatch):
    monkeypatch.setattr(db.config, "CLOUDFLARE_ACCOUNT_ID", "")
    monkeypatch.setattr(db.config, "CLOUDFLARE_D1_DATABASE_ID", "")
    monkeypatch.setattr(db.config, "CLOUDFLARE_API_TOKEN", "")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    conn = db.connect(str(tmp_path / "test.db"))
    assert isinstance(conn, sqlite3.Connection)
    conn.close()


def test_connect_raises_when_cloudflare_config_is_partial(monkeypatch):
    monkeypatch.setattr(db.config, "CLOUDFLARE_ACCOUNT_ID", "acct")
    monkeypatch.setattr(db.config, "CLOUDFLARE_D1_DATABASE_ID", "")
    monkeypatch.setattr(db.config, "CLOUDFLARE_API_TOKEN", "tok")
    with pytest.raises(RuntimeError):
        db.connect("ignored/path.db")


def test_connect_raises_in_github_actions_without_cloudflare_config(tmp_path, monkeypatch):
    monkeypatch.setattr(db.config, "CLOUDFLARE_ACCOUNT_ID", "")
    monkeypatch.setattr(db.config, "CLOUDFLARE_D1_DATABASE_ID", "")
    monkeypatch.setattr(db.config, "CLOUDFLARE_API_TOKEN", "")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    with pytest.raises(RuntimeError):
        db.connect(str(tmp_path / "test.db"))


def test_record_ipo_snapshot_and_get_latest_snapshot_returns_newest(conn):
    cid, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.record_ipo_snapshot(conn, cid, status="open", qib_times=1.5)
    db.record_ipo_snapshot(conn, cid, status="closed", qib_times=120.0)
    snap = db.get_latest_snapshot(conn, cid)
    assert snap["qib_times"] == 120.0
    assert snap["status"] == "closed"
    assert db.get_latest_snapshot(conn, cid + 99) is None


@pytest.mark.parametrize("status,expected", [
    ("listed", True), ("open", False), ("withdrawn", False), (None, None),
])
def test_get_latest_is_listed_maps_status(conn, status, expected):
    cid, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.record_ipo_snapshot(conn, cid, status=status)
    assert db.get_latest_is_listed(conn, cid) is expected


def test_get_latest_is_listed_none_without_row(conn):
    cid, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    assert db.get_latest_is_listed(conn, cid) is None
    assert db.get_latest_close_date(conn, cid) is None


def test_threshold_notifications_round_trip_and_ignore_duplicates(conn):
    cid, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.record_threshold_notifications(conn, cid, "qib", [50.0, 100.0])
    db.record_threshold_notifications(conn, cid, "qib", [50.0])
    assert db.get_notified_threshold_levels(conn, cid, "qib") == {50.0, 100.0}
    assert db.get_notified_threshold_levels(conn, cid, "total") == set()


def test_init_db_backfills_ipo_snapshots_from_latest_gmp_snapshot(conn):
    a, _ = db._get_or_create_company(conn, "A Ltd")
    b, _ = db._get_or_create_company(conn, "B Ltd")
    ins = ("INSERT INTO gmp_snapshots (company_id, gmp_pct, close_date, is_listed, open_date, polled_at) "
           "VALUES (?, 1.0, ?, ?, ?, ?)")
    conn.execute(ins, (a, None, 0, None, "2026-11-01T10:00:00+05:30"))
    conn.execute(ins, (a, "2026-12-01", 1, None, "2026-12-02T10:00:00+05:30"))
    conn.execute(ins, (b, None, 0, "2027-01-05", "2026-12-02T10:00:00+05:30"))
    conn.execute("DELETE FROM ipo_snapshots")
    conn.commit()
    db.init_db(conn)
    sa = db.get_latest_snapshot(conn, a)
    assert sa["status"] == "listed" and sa["close_date"] == "2026-12-01"
    sb = db.get_latest_snapshot(conn, b)
    assert sb["status"] is None and sb["open_date"] == "2027-01-05"
    assert db.get_latest_is_listed(conn, a) is True


def test_backfill_runs_only_when_ipo_snapshots_empty(conn):
    a, _ = db._get_or_create_company(conn, "A Ltd")
    db.record_ipo_snapshot(conn, a, status="open")
    c, _ = db._get_or_create_company(conn, "C Ltd")
    conn.execute("INSERT INTO gmp_snapshots (company_id, gmp_pct, polled_at) VALUES (?, 1.0, '2026-12-02T10:00:00+05:30')", (c,))
    conn.commit()
    db.init_db(conn)
    assert db.get_latest_snapshot(conn, c) is None


def test_backfill_uses_grouped_max_id_not_correlated_subquery(conn):
    seen = []

    class Recorder:
        def execute(self, sql, *a):
            seen.append(sql)
            return conn.execute(sql, *a)

    db._backfill_ipo_snapshots(Recorder())
    insert = next(s for s in seen if "INSERT INTO ipo_snapshots" in s)
    assert "GROUP BY company_id" in insert
    assert "ORDER BY" not in insert


def test_get_latest_snapshots_with_status_returns_latest_per_company_with_name(conn):
    a, _ = db._get_or_create_company(conn, "A Ltd")
    b, _ = db._get_or_create_company(conn, "B Ltd")
    db.record_ipo_snapshot(conn, a, status="upcoming")
    db.record_ipo_snapshot(conn, a, status="open", qib_times=12.0)
    db.record_ipo_snapshot(conn, b, status="open")
    db.record_ipo_snapshot(conn, b, status="listed")
    rows = db.get_latest_snapshots_with_status(conn, ("open", "closed"))
    assert [(r["company_id"], r["company_name"], r["qib_times"]) for r in rows] == [(a, "A Ltd", 12.0)]
