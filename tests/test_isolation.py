import sqlite3

from ipo_watcher import config, db


def test_suite_never_points_at_production_d1(tmp_path):
    # A developer's .env may hold the real D1 credentials (the subscribers CLI
    # needs them); the test suite must still only ever touch throwaway SQLite.
    assert not (config.CLOUDFLARE_ACCOUNT_ID or config.CLOUDFLARE_D1_DATABASE_ID or config.CLOUDFLARE_API_TOKEN)
    conn = db.connect(str(tmp_path / "t.db"))
    try:
        assert isinstance(conn, sqlite3.Connection)
    finally:
        conn.close()


def test_suite_never_holds_real_brevo_key():
    assert config.BREVO_API_KEY == ""
