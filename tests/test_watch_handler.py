import pytest
from unittest.mock import patch
from ipo_watcher import db, notifier, watch_handler


@pytest.fixture
def setup(tmp_path, monkeypatch):
    """Owner (via ALERT_TO) and friend, plus one company. Returns
    (db_path, company_id, owner_id, friend_id)."""
    db_path = str(tmp_path / "handler.db")
    monkeypatch.setattr(watch_handler.config, "ALERT_TO", "owner@x.com")
    monkeypatch.setattr(watch_handler.config, "DB_PATH", db_path)
    conn = db.connect(db_path)
    db.init_db(conn)
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    owner_id = db.get_owner(conn)["id"]
    friend_id, _ = db.add_subscriber(conn, "Friend", "friend@x.com")
    conn.close()
    return db_path, company_id, owner_id, friend_id


def _check(db_path, fn, *args):
    conn = db.connect(db_path)
    try:
        return fn(conn, *args)
    finally:
        conn.close()


def test_watch_ipo_adds_watch_for_open_company(setup):
    db_path, company_id, owner_id, _ = setup
    watch_handler.main("watch-ipo", company_id, owner_id)
    assert _check(db_path, db.is_watching, owner_id, company_id) is True


def test_watch_ipo_rejects_already_listed_company(setup):
    db_path, company_id, owner_id, _ = setup
    _check(db_path, lambda c: db.record_ipo_snapshot(c, company_id, status="listed"))
    with patch("ipo_watcher.watch_handler._run.send_watch_rejected", return_value=notifier.SENT) as mock_reject:
        watch_handler.main("watch-ipo", company_id, owner_id)
    args = mock_reject.call_args[0]
    assert args[1]["id"] == owner_id
    assert args[2:] == ("Acme Robotics Ltd", "it's already listed")
    assert _check(db_path, db.is_watching, owner_id, company_id) is False


def test_watch_ipo_rejects_closed_company(setup):
    db_path, company_id, owner_id, _ = setup
    _check(db_path, lambda c: db.record_ipo_snapshot(c, company_id, status="open", close_date="2000-01-01"))
    with patch("ipo_watcher.watch_handler._run.send_watch_rejected", return_value=notifier.SENT) as mock_reject:
        watch_handler.main("watch-ipo", company_id, owner_id)
    assert mock_reject.call_args[0][2:] == ("Acme Robotics Ltd", "its application window closed on 2000-01-01")
    assert _check(db_path, db.is_watching, owner_id, company_id) is False


def test_unwatch_ipo_removes_watch(setup):
    db_path, company_id, owner_id, _ = setup
    _check(db_path, db.add_watch, owner_id, company_id)
    watch_handler.main("unwatch-ipo", company_id, owner_id)
    assert _check(db_path, db.is_watching, owner_id, company_id) is False


def test_watch_ipo_is_per_subscriber(setup):
    db_path, company_id, owner_id, friend_id = setup
    watch_handler.main("watch-ipo", company_id, friend_id)
    assert _check(db_path, db.is_watching, friend_id, company_id) is True
    assert _check(db_path, db.is_watching, owner_id, company_id) is False


def test_legacy_watch_without_subscriber_id_uses_owner(setup):
    db_path, company_id, owner_id, friend_id = setup
    watch_handler.main("watch-ipo", company_id)
    assert _check(db_path, db.is_watching, owner_id, company_id) is True
    assert _check(db_path, db.is_watching, friend_id, company_id) is False


def test_legacy_watch_without_owner_is_noop(setup, monkeypatch):
    db_path, company_id, _, _ = setup
    monkeypatch.setattr(watch_handler.config, "ALERT_TO", "")
    watch_handler.main("watch-ipo", company_id)
    n = _check(db_path, lambda c: c.execute("SELECT COUNT(*) AS n FROM subscriber_watches").fetchone()["n"])
    assert n == 0


def test_unsubscribe_deactivates_and_is_idempotent(setup):
    db_path, _, owner_id, friend_id = setup
    watch_handler.main("unsubscribe", None, friend_id)
    first = _check(db_path, db.get_subscriber, friend_id)
    assert first["active"] == 0 and first["unsubscribed_at"] is not None
    watch_handler.main("unsubscribe", None, friend_id)
    again = _check(db_path, db.get_subscriber, friend_id)
    assert again["active"] == 0 and again["unsubscribed_at"] == first["unsubscribed_at"]
    assert _check(db_path, db.get_subscriber, owner_id)["active"] == 1
    watch_handler.main("unsubscribe", None, 9999)  # unknown id: no crash


def test_watch_for_inactive_subscriber_is_ignored(setup, caplog):
    db_path, company_id, _, friend_id = setup
    _check(db_path, db.deactivate_subscriber, friend_id)
    watch_handler.main("watch-ipo", company_id, friend_id)
    assert _check(db_path, db.is_watching, friend_id, company_id) is False
    assert "Ignoring watch-ipo for unknown or inactive subscriber" in caplog.text
    assert "@" not in caplog.text


def test_rejection_email_goes_to_clicking_subscriber(setup):
    db_path, company_id, _, friend_id = setup
    _check(db_path, lambda c: db.record_ipo_snapshot(c, company_id, status="listed"))
    with patch("ipo_watcher.watch_handler._run.send_watch_rejected", return_value=notifier.SENT) as mock_reject:
        watch_handler.main("watch-ipo", company_id, friend_id)
    assert mock_reject.call_args[0][1]["email"] == "friend@x.com"


def test_unsubscribe_without_subscriber_id_never_resolves_to_owner(setup, caplog):
    db_path, _, owner_id, _ = setup
    watch_handler.main("unsubscribe", None, None)
    assert _check(db_path, db.get_subscriber, owner_id)["active"] == 1
    assert "Ignoring unsubscribe with no subscriber id" in caplog.text


@pytest.mark.parametrize("event_type", ["watch-ipo", "unwatch-ipo"])
def test_watch_event_without_company_id_is_ignored(setup, caplog, event_type):
    db_path, _, owner_id, _ = setup
    watch_handler.main(event_type, None, owner_id)
    n = _check(db_path, lambda c: c.execute("SELECT COUNT(*) AS n FROM subscriber_watches").fetchone()["n"])
    assert n == 0
    assert f"Ignoring {event_type} with no company id" in caplog.text


def test_failed_rejection_email_logs_warning_with_subscriber_id(setup, caplog):
    db_path, company_id, _, friend_id = setup
    _check(db_path, lambda c: db.record_ipo_snapshot(c, company_id, status="listed"))
    with patch("ipo_watcher.watch_handler._run.send_watch_rejected", return_value=notifier.TRANSIENT):
        watch_handler.main("watch-ipo", company_id, friend_id)
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert any(f"subscriber {friend_id}" in r.getMessage() for r in warnings)
    assert "@" not in caplog.text


def test_sent_rejection_email_logs_no_warning(setup, caplog):
    db_path, company_id, _, friend_id = setup
    _check(db_path, lambda c: db.record_ipo_snapshot(c, company_id, status="listed"))
    with patch("ipo_watcher.watch_handler._run.send_watch_rejected", return_value=notifier.SENT):
        watch_handler.main("watch-ipo", company_id, friend_id)
    assert not [r for r in caplog.records if r.levelname == "WARNING"]
