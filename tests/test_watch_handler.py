from unittest.mock import patch
from ipo_watcher import db, watch_handler


def test_watch_ipo_adds_watch_for_open_company(tmp_path):
    conn = db.connect(str(tmp_path / "handler1.db"))
    db.init_db(conn)
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    conn.close()
    with patch("ipo_watcher.watch_handler.config.DB_PATH", str(tmp_path / "handler1.db")):
        watch_handler.main("watch-ipo", company_id)
    verify_conn = db.connect(str(tmp_path / "handler1.db"))
    assert db.is_watching(verify_conn, company_id) is True
    verify_conn.close()


def test_watch_ipo_rejects_already_listed_company(tmp_path):
    db_path = str(tmp_path / "handler2.db")
    conn = db.connect(db_path)
    db.init_db(conn)
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.record_gmp_snapshot(conn, company_id, gmp_pct=18.4, is_listed=True)
    conn.close()
    with patch("ipo_watcher.watch_handler.config.DB_PATH", db_path), \
         patch("ipo_watcher.watch_handler._run.send_watch_rejected", return_value=True) as mock_reject:
        watch_handler.main("watch-ipo", company_id)
    mock_reject.assert_called_once_with("Acme Robotics Ltd", "it's already listed")
    verify_conn = db.connect(db_path)
    assert db.is_watching(verify_conn, company_id) is False
    verify_conn.close()


def test_watch_ipo_rejects_closed_company(tmp_path):
    db_path = str(tmp_path / "handler3.db")
    conn = db.connect(db_path)
    db.init_db(conn)
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.record_gmp_snapshot(conn, company_id, gmp_pct=18.4, close_date="2000-01-01")
    conn.close()
    with patch("ipo_watcher.watch_handler.config.DB_PATH", db_path), \
         patch("ipo_watcher.watch_handler._run.send_watch_rejected", return_value=True) as mock_reject:
        watch_handler.main("watch-ipo", company_id)
    mock_reject.assert_called_once_with("Acme Robotics Ltd", "its application window closed on 2000-01-01")
    verify_conn = db.connect(db_path)
    assert db.is_watching(verify_conn, company_id) is False
    verify_conn.close()


def test_unwatch_ipo_removes_watch(tmp_path):
    db_path = str(tmp_path / "handler4.db")
    conn = db.connect(db_path)
    db.init_db(conn)
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, company_id)
    conn.close()
    with patch("ipo_watcher.watch_handler.config.DB_PATH", db_path):
        watch_handler.main("unwatch-ipo", company_id)
    verify_conn = db.connect(db_path)
    assert db.is_watching(verify_conn, company_id) is False
    verify_conn.close()
