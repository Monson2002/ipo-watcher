import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

from ipo_watcher import db, gmp_source
from ipo_watcher.gmp_source import (
    IpoRow,
    _normalize_name,
    fetch_gmp_listing,
    match_company,
    parse_ipo_listing,
    poll_gmp_snapshots,
)

FIXTURE = Path(__file__).parent / "fixtures" / "ipo_guru_v3_mainboard_ipos.json"


@pytest.fixture
def conn(monkeypatch):
    monkeypatch.setattr(db.config, "ALERT_TO", "owner@x.com")
    c = db.connect(":memory:")
    db.init_db(c)
    yield c
    c.close()


@pytest.fixture(autouse=True)
def _default_api_key(monkeypatch):
    monkeypatch.setattr("ipo_watcher.gmp_source.config.IPO_GURU_API_KEY", "test-key-123")


def _owner(conn):
    return db.get_owner(conn)["id"]


def _envelope(entries):
    return {"data": entries, "meta": {"count": len(entries)}}


def _fixture_rows():
    return {r.company_name: r for r in parse_ipo_listing(json.loads(FIXTURE.read_text()))}


def test_parse_ipo_listing_reads_fixture():
    rows = _fixture_rows()
    assert len(rows) == 20
    r = rows["Anjali Labtech"]
    assert r.status == "listed"
    assert r.qib_times == 226.58
    assert r.total_times == 103.27
    assert r.listing_price == 807.4
    assert r.listing_gain_pct == 49.8


def test_parse_ipo_listing_keeps_null_figures():
    r = _fixture_rows()["NDR InvIT Trust"]
    assert r.retail_times is None
    assert r.qib_times == 1.69


def test_parse_ipo_listing_skips_non_dict_and_nameless_entries():
    rows = parse_ipo_listing(_envelope([None, "x", {"status": "open"}, {"name": ""}, {"name": 5}, {"name": "Ok Co"}]))
    assert [r.company_name for r in rows] == ["Ok Co"]


def test_parse_ipo_listing_ignores_non_string_status():
    assert parse_ipo_listing(_envelope([{"name": "A", "status": 5}]))[0].status is None
    assert parse_ipo_listing(_envelope([{"name": "A", "status": ""}]))[0].status is None


def test_parse_ipo_listing_validates_dates_and_numbers():
    r = parse_ipo_listing(_envelope([{
        "name": "A", "open_date": "2026-12-18", "close_date": "18/12/2026",
        "qib_times": "abc", "total_times": float("nan"), "nii_times": "2.5",
    }]))[0]
    assert (r.open_date, r.close_date) == ("2026-12-18", None)
    assert (r.qib_times, r.total_times, r.nii_times) == (None, None, 2.5)


@pytest.mark.parametrize("bad", [["not", "a", "dict"], {"data": None}, {"data": "x"}, {}])
def test_parse_ipo_listing_handles_malformed_response(bad):
    assert parse_ipo_listing(bad) == []


def test_normalize_name_strips_trailing_parenthetical():
    assert _normalize_name("Oravel Stays Ltd (OYO)") == _normalize_name("Oravel Stays Limited") == "oravel stays"


def test_match_company_exact_match(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    assert match_company(conn, "Acme Robotics Ltd") == company_id


def test_match_company_no_match_returns_none(conn):
    db._get_or_create_company(conn, "Acme Robotics Ltd")
    assert match_company(conn, "Totally Unrelated Co") is None


def test_match_company_matches_despite_case_and_whitespace(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    assert match_company(conn, "  ACME ROBOTICS LTD  ") == company_id


def test_match_company_matches_despite_suffix_difference(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    assert match_company(conn, "Acme Robotics") == company_id


def test_match_company_matches_limited_suffix_specifically(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Limited")
    assert match_company(conn, "Acme Robotics Ltd") == company_id


def test_match_company_picks_lowest_id_on_normalization_collision(conn, caplog):
    first_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db._get_or_create_company(conn, "Acme Robotics Limited")
    assert match_company(conn, "Acme Robotics Pvt") == first_id
    assert "Multiple companies normalize" in caplog.text



def test_fetch_gmp_listing_uses_v3_mainboard_endpoint():
    fake_response = MagicMock()
    fake_response.json.return_value = {"success": True, "data": []}
    fake_response.raise_for_status = MagicMock()
    with patch("ipo_watcher.gmp_source.requests.get", return_value=fake_response) as mock_get:
        fetch_gmp_listing()
    args, _ = mock_get.call_args
    assert args[0] == "https://www.ipoguru.in/api/v3/mainboard-ipos?limit=20"
    assert "X-API-KEY" in mock_get.call_args.kwargs["headers"]
    mock_get.assert_called_once()


def test_fetch_gmp_listing_sends_api_key_header_and_returns_json(monkeypatch):
    monkeypatch.setattr("ipo_watcher.gmp_source.config.IPO_GURU_API_KEY", "test-key-123")
    fake_response = MagicMock()
    fake_response.json.return_value = {"success": True, "data": []}
    fake_response.raise_for_status = MagicMock()
    with patch("ipo_watcher.gmp_source.requests.get", return_value=fake_response) as mock_get:
        result = fetch_gmp_listing()
    assert result == {"success": True, "data": []}
    _, kwargs = mock_get.call_args
    assert kwargs["headers"]["X-API-KEY"] == "test-key-123"


def test_fetch_gmp_listing_retries_on_connection_error_then_succeeds(monkeypatch):
    monkeypatch.setattr("ipo_watcher.gmp_source.config.IPO_GURU_API_KEY", "test-key-123")
    fake_response = MagicMock()
    fake_response.json.return_value = {"success": True, "data": []}
    fake_response.raise_for_status = MagicMock()
    with patch(
        "ipo_watcher.gmp_source.requests.get",
        side_effect=[requests.ConnectionError("boom"), fake_response],
    ) as mock_get, patch("ipo_watcher.gmp_source.time.sleep"):
        result = fetch_gmp_listing()
    assert result == {"success": True, "data": []}
    assert mock_get.call_count == 2


def test_fetch_gmp_listing_does_not_retry_on_invalid_url_error(monkeypatch):
    monkeypatch.setattr("ipo_watcher.gmp_source.config.IPO_GURU_API_KEY", "test-key-123")
    with patch(
        "ipo_watcher.gmp_source.requests.get",
        side_effect=requests.exceptions.InvalidURL("bad url"),
    ) as mock_get:
        with pytest.raises(requests.exceptions.InvalidURL):
            fetch_gmp_listing()
    assert mock_get.call_count == 1


def test_fetch_gmp_listing_does_not_retry_on_http_error(monkeypatch):
    monkeypatch.setattr("ipo_watcher.gmp_source.config.IPO_GURU_API_KEY", "test-key-123")
    fake_response = MagicMock()
    fake_response.raise_for_status.side_effect = requests.HTTPError("429 Client Error")
    with patch("ipo_watcher.gmp_source.requests.get", return_value=fake_response) as mock_get:
        with pytest.raises(requests.HTTPError):
            fetch_gmp_listing()
    assert mock_get.call_count == 1


def _v3(entries):
    return {"data": entries, "meta": {}}


def _run_poll(conn, entries):
    with patch("ipo_watcher.gmp_source.fetch_gmp_listing", return_value=_v3(entries)):
        return poll_gmp_snapshots(conn)


def _result(**kw):
    base = {"matched": 0, "unmatched": 0, "skipped_errors": 0, "failed": False, "opens_today": [], "listed_today": []}
    base.update(kw)
    return base


def test_poll_stores_snapshot_for_every_matched_entry_without_gmp(conn):
    a, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    b, _ = db._get_or_create_company(conn, "Gaurik Fashions Limited")
    result = _run_poll(conn, [
        {"name": "Acme Robotics Ltd", "status": "open", "qib_times": 5.5},
        {"name": "Gaurik Fashions Limited", "status": "closed", "close_date": "2026-12-22", "retail_times": 3.0},
    ])
    assert result["matched"] == 2
    assert conn.execute("SELECT COUNT(*) AS n FROM ipo_snapshots").fetchone()["n"] == 2
    assert db.get_latest_snapshot(conn, a)["qib_times"] == 5.5
    assert db.get_latest_snapshot(conn, b)["retail_times"] == 3.0


def test_poll_partial_match(conn):
    db._get_or_create_company(conn, "Acme Robotics Ltd")
    result = _run_poll(conn, [{"name": "Acme Robotics Ltd"}, {"name": "Totally Unknown Co"}])
    assert result == _result(matched=1, unmatched=1)


def test_poll_matches_through_trailing_parenthetical(conn):
    db._get_or_create_company(conn, "Oravel Stays Limited")
    assert _run_poll(conn, [{"name": "Oravel Stays Ltd (OYO)"}])["matched"] == 1


def test_poll_counts_skipped_errors_for_malformed_rows(conn):
    db._get_or_create_company(conn, "Acme Robotics Ltd")
    result = _run_poll(conn, [{"name": "Acme Robotics Ltd"}, {"status": "open"}, None])
    assert result == _result(matched=1, skipped_errors=2)


def test_poll_stores_status_and_dates(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    _run_poll(conn, [{"name": "Acme Robotics Ltd", "status": "closed", "close_date": "2026-10-20"}])
    snap = db.get_latest_snapshot(conn, company_id)
    assert snap["status"] == "closed"
    assert snap["close_date"] == "2026-10-20"


def test_poll_flags_company_whose_window_opens_today(conn, monkeypatch):
    monkeypatch.setattr(gmp_source, "_today", lambda: "2026-11-18")
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    result = _run_poll(conn, [{"name": "Acme Robotics Ltd", "open_date": "2026-11-18"}])
    assert result["opens_today"] == [{
        "company_id": company_id, "company_name": "Acme Robotics Ltd", "open_date": "2026-11-18",
    }]


def test_poll_does_not_reflag_once_already_notified(conn, monkeypatch):
    monkeypatch.setattr(gmp_source, "_today", lambda: "2026-11-18")
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.record_application_open_notification(conn, company_id, "2026-11-18")
    assert _run_poll(conn, [{"name": "Acme Robotics Ltd", "open_date": "2026-11-18"}])["opens_today"] == []


def test_poll_flags_open_day_even_when_an_earlier_poll_already_stored_the_same_open_date(conn, monkeypatch):
    # Regression: IPO Guru reports open_date days early, so a snapshot with it
    # exists long before the trigger day. Dedup must be on application_open_notifications.
    monkeypatch.setattr(gmp_source, "_today", lambda: "2026-11-13")
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    entry = {"name": "Acme Robotics Ltd", "open_date": "2026-11-18"}
    assert _run_poll(conn, [entry])["opens_today"] == []
    monkeypatch.setattr(gmp_source, "_today", lambda: "2026-11-18")
    assert [r["company_id"] for r in _run_poll(conn, [entry])["opens_today"]] == [company_id]


def test_poll_does_not_duplicate_a_company_appearing_twice_in_one_response(conn, monkeypatch):
    monkeypatch.setattr(gmp_source, "_today", lambda: "2026-11-18")
    db._get_or_create_company(conn, "Acme Robotics Ltd")
    entry = {"name": "Acme Robotics Ltd", "open_date": "2026-11-18"}
    assert len(_run_poll(conn, [entry, entry])["opens_today"]) == 1


def test_poll_does_not_flag_company_opening_a_different_day(conn, monkeypatch):
    monkeypatch.setattr(gmp_source, "_today", lambda: "2026-11-18")
    db._get_or_create_company(conn, "Acme Robotics Ltd")
    assert _run_poll(conn, [{"name": "Acme Robotics Ltd", "open_date": "2026-11-20"}])["opens_today"] == []


LISTED = {
    "name": "Acme Robotics Ltd", "status": "listed", "listing_price": 145.5,
    "listing_gain_pct": 21.3, "qib_times": 80.5, "total_times": 60.1,
}


def test_poll_flags_listed_today_for_watched_company_with_price(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, _owner(conn), company_id)
    assert _run_poll(conn, [LISTED])["listed_today"] == [{
        "company_id": company_id, "company_name": "Acme Robotics Ltd",
        "listing_price": 145.5, "listing_gain_pct": 21.3, "listing_date": None,
        "qib_times": 80.5, "total_times": 60.1,
    }]


def test_poll_does_not_flag_unwatched_company_as_listed_today(conn):
    db._get_or_create_company(conn, "Acme Robotics Ltd")
    assert _run_poll(conn, [LISTED])["listed_today"] == []


def test_poll_waits_for_listing_price_before_flagging(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, _owner(conn), company_id)
    no_price = {"name": "Acme Robotics Ltd", "status": "listed"}
    assert _run_poll(conn, [no_price])["listed_today"] == []
    assert [r["company_id"] for r in _run_poll(conn, [LISTED])["listed_today"]] == [company_id]


def test_poll_requires_listed_status_for_listing_day(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, _owner(conn), company_id)
    assert _run_poll(conn, [{**LISTED, "status": "closed"}])["listed_today"] == []
    assert _run_poll(conn, [{**LISTED, "status": "withdrawn"}])["listed_today"] == []
    assert _run_poll(conn, [{**LISTED, "status": None}])["listed_today"] == []


def test_poll_does_not_reflag_once_listing_day_notified(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, _owner(conn), company_id)
    db.record_listing_day_notification(conn, _owner(conn), company_id)
    assert _run_poll(conn, [LISTED])["listed_today"] == []


def test_poll_does_not_duplicate_listed_today_for_two_entries_in_one_response(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, _owner(conn), company_id)
    assert len(_run_poll(conn, [LISTED, LISTED])["listed_today"]) == 1


def test_poll_does_not_flag_listed_today_when_only_inactive_subscriber_watches(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    friend, _ = db.add_subscriber(conn, "Friend", "friend@x.com")
    db.add_watch(conn, friend, company_id)
    db.deactivate_subscriber(conn, friend)
    assert _run_poll(conn, [LISTED])["listed_today"] == []


def test_poll_checks_pending_listing_day_watchers_once_per_poll(conn):
    a, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    b, _ = db._get_or_create_company(conn, "Beta Foods Ltd")
    db.add_watch(conn, _owner(conn), a)
    db.add_watch(conn, _owner(conn), b)
    with patch.object(
        db, "get_companies_with_pending_listing_day_watchers",
        wraps=db.get_companies_with_pending_listing_day_watchers,
    ) as spy:
        rows = _run_poll(conn, [LISTED, {**LISTED, "name": "Beta Foods Ltd"}])["listed_today"]
    assert [r["company_id"] for r in rows] == [a, b]
    assert spy.call_count == 1


def test_poll_skips_cleanly_when_api_key_missing(conn, monkeypatch):
    monkeypatch.setattr("ipo_watcher.gmp_source.config.IPO_GURU_API_KEY", "")
    with patch("ipo_watcher.gmp_source.requests.get") as mock_get:
        result = poll_gmp_snapshots(conn)
    mock_get.assert_not_called()
    assert result == _result(failed=True)


@pytest.mark.parametrize("exc", [requests.HTTPError("429 Client Error"), requests.ConnectionError("boom")])
def test_poll_aborts_cleanly_on_fetch_error(conn, exc):
    db._get_or_create_company(conn, "Acme Robotics Ltd")
    with patch("ipo_watcher.gmp_source.fetch_gmp_listing", side_effect=exc):
        result = poll_gmp_snapshots(conn)
    assert result == _result(failed=True)
    assert conn.execute("SELECT COUNT(*) AS n FROM ipo_snapshots").fetchone()["n"] == 0


def test_poll_does_not_crash_on_non_dict_response(conn):
    with patch("ipo_watcher.gmp_source.fetch_gmp_listing", return_value=["not", "a", "dict"]):
        assert poll_gmp_snapshots(conn) == _result()


def test_main_returns_true_when_poll_and_threshold_alerts_both_succeed(tmp_path, monkeypatch):
    monkeypatch.setattr(gmp_source.config, "DB_PATH", str(tmp_path / "main_ok.db"))
    with patch("ipo_watcher.gmp_source.poll_gmp_snapshots", return_value={"matched": 1, "unmatched": 0, "skipped_errors": 0, "failed": False}), \
         patch("ipo_watcher.run.send_subscription_threshold_alerts", return_value=True):
        ok = gmp_source.main()
    assert ok is True


def test_main_returns_false_when_poll_failed(tmp_path, monkeypatch):
    monkeypatch.setattr(gmp_source.config, "DB_PATH", str(tmp_path / "main_poll_fail.db"))
    with patch("ipo_watcher.gmp_source.poll_gmp_snapshots", return_value={"matched": 0, "unmatched": 0, "skipped_errors": 0, "failed": True}), \
         patch("ipo_watcher.run.send_subscription_threshold_alerts", return_value=True):
        ok = gmp_source.main()
    assert ok is False


def test_main_returns_false_when_threshold_alert_send_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(gmp_source.config, "DB_PATH", str(tmp_path / "main_alert_fail.db"))
    with patch("ipo_watcher.gmp_source.poll_gmp_snapshots", return_value={"matched": 1, "unmatched": 0, "skipped_errors": 0, "failed": False}), \
         patch("ipo_watcher.run.send_subscription_threshold_alerts", return_value=False):
        ok = gmp_source.main()
    assert ok is False


def test_main_sends_application_open_alert_when_poll_reports_opens_today(tmp_path, monkeypatch):
    db_path = str(tmp_path / "main_opens.db")
    monkeypatch.setattr(gmp_source.config, "DB_PATH", db_path)
    setup_conn = db.connect(db_path)
    db.init_db(setup_conn)
    company_id, _ = db._get_or_create_company(setup_conn, "Acme Robotics Ltd")
    setup_conn.close()

    poll_result = {
        "matched": 1, "unmatched": 0, "skipped_errors": 0, "failed": False,
        "opens_today": [{
            "company_id": company_id, "company_name": "Acme Robotics Ltd",
            "open_date": "2026-11-18",
        }],
    }
    with patch("ipo_watcher.gmp_source.poll_gmp_snapshots", return_value=poll_result), \
         patch("ipo_watcher.run.send_application_open_alerts", return_value=True) as mock_open_send, \
         patch("ipo_watcher.run.send_subscription_threshold_alerts", return_value=True), \
         patch("ipo_watcher.run.send_watch_digest", return_value=True):
        ok = gmp_source.main()
    call_args = mock_open_send.call_args[0]
    assert len(call_args) == 2
    assert call_args[1] == poll_result["opens_today"]
    assert ok is True

    verify_conn = db.connect(db_path)
    assert db.has_notified_application_open(verify_conn, company_id, "2026-11-18") is True
    verify_conn.close()


def test_main_does_not_record_application_open_notification_when_send_fails(tmp_path, monkeypatch):
    db_path = str(tmp_path / "main_opens_fail.db")
    monkeypatch.setattr(gmp_source.config, "DB_PATH", db_path)
    setup_conn = db.connect(db_path)
    db.init_db(setup_conn)
    company_id, _ = db._get_or_create_company(setup_conn, "Acme Robotics Ltd")
    setup_conn.close()

    poll_result = {
        "matched": 1, "unmatched": 0, "skipped_errors": 0, "failed": False,
        "opens_today": [{
            "company_id": company_id, "company_name": "Acme Robotics Ltd",
            "open_date": "2026-11-18",
        }],
    }
    with patch("ipo_watcher.gmp_source.poll_gmp_snapshots", return_value=poll_result), \
         patch("ipo_watcher.run.send_application_open_alerts", return_value=False), \
         patch("ipo_watcher.run.send_subscription_threshold_alerts", return_value=True) as mock_threshold_send:
        ok = gmp_source.main()
    assert ok is False
    # A failed application-open send must not short-circuit the rest of
    # the cycle — the subscription threshold alert still has to run.
    mock_threshold_send.assert_called_once()

    # Not recording on a failed send is what allows the next poll to retry
    # the alert instead of losing it permanently (the bug a review caught).
    verify_conn = db.connect(db_path)
    assert db.has_notified_application_open(verify_conn, company_id, "2026-11-18") is False
    verify_conn.close()


def test_main_calls_send_application_open_alerts_with_conn(tmp_path, monkeypatch):
    db_path = str(tmp_path / "main_conn.db")
    monkeypatch.setattr(gmp_source.config, "DB_PATH", db_path)
    setup_conn = db.connect(db_path)
    db.init_db(setup_conn)
    company_id, _ = db._get_or_create_company(setup_conn, "Acme Robotics Ltd")
    setup_conn.close()
    poll_result = {
        "matched": 1, "unmatched": 0, "skipped_errors": 0, "failed": False,
        "opens_today": [{"company_id": company_id, "company_name": "Acme Robotics Ltd", "open_date": "2026-12-05"}],
        "listed_today": [],
    }
    with patch("ipo_watcher.gmp_source.poll_gmp_snapshots", return_value=poll_result), \
         patch("ipo_watcher.run.send_application_open_alerts", return_value=True) as mock_open_send, \
         patch("ipo_watcher.run.send_subscription_threshold_alerts", return_value=True), \
         patch("ipo_watcher.run.send_watch_digest", return_value=True):
        gmp_source.main()
    args = mock_open_send.call_args[0]
    assert len(args) == 2  # (conn, rows) — not just (rows,)


def test_main_sends_listing_day_alert_via_run(tmp_path, monkeypatch):
    db_path = str(tmp_path / "main_listed.db")
    monkeypatch.setattr(gmp_source.config, "DB_PATH", db_path)
    setup_conn = db.connect(db_path)
    db.init_db(setup_conn)
    company_id, _ = db._get_or_create_company(setup_conn, "Acme Robotics Ltd")
    setup_conn.close()

    poll_result = {
        "matched": 1, "unmatched": 0, "skipped_errors": 0, "failed": False,
        "opens_today": [],
        "listed_today": [{
            "company_id": company_id, "company_name": "Acme Robotics Ltd",
            "listing_price": 145.5, "listing_gain_percent": 21.3,
        }],
    }
    with patch("ipo_watcher.gmp_source.poll_gmp_snapshots", return_value=poll_result), \
         patch("ipo_watcher.run.send_listing_day_alerts", return_value=True) as mock_listed_send, \
         patch("ipo_watcher.run.send_subscription_threshold_alerts", return_value=True), \
         patch("ipo_watcher.run.send_watch_digest", return_value=True):
        ok = gmp_source.main()
    assert mock_listed_send.call_args[0][1] == poll_result["listed_today"]
    assert ok is True


def test_main_returns_false_when_listing_day_send_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(gmp_source.config, "DB_PATH", str(tmp_path / "main_listed_fail.db"))
    poll_result = {
        "matched": 1, "unmatched": 0, "skipped_errors": 0, "failed": False, "opens_today": [],
        "listed_today": [{"company_id": 1, "company_name": "Acme Robotics Ltd", "listing_price": 145.5}],
    }
    with patch("ipo_watcher.gmp_source.poll_gmp_snapshots", return_value=poll_result), \
         patch("ipo_watcher.run.send_listing_day_alerts", return_value=False), \
         patch("ipo_watcher.run.send_subscription_threshold_alerts", return_value=True), \
         patch("ipo_watcher.run.send_watch_digest", return_value=True):
        assert gmp_source.main() is False


def test_main_calls_send_watch_digest(tmp_path, monkeypatch):
    monkeypatch.setattr(gmp_source.config, "DB_PATH", str(tmp_path / "main_digest.db"))
    poll_result = {
        "matched": 0, "unmatched": 0, "skipped_errors": 0, "failed": False,
        "opens_today": [], "listed_today": [],
    }
    with patch("ipo_watcher.gmp_source.poll_gmp_snapshots", return_value=poll_result), \
         patch("ipo_watcher.run.send_subscription_threshold_alerts", return_value=True), \
         patch("ipo_watcher.run.send_watch_digest", return_value=True) as mock_digest:
        gmp_source.main()
    mock_digest.assert_called_once()


def test_main_does_not_call_application_open_alerts_when_nothing_opened_today(tmp_path, monkeypatch):
    monkeypatch.setattr(gmp_source.config, "DB_PATH", str(tmp_path / "main_no_opens.db"))
    poll_result = {
        "matched": 1, "unmatched": 0, "skipped_errors": 0, "failed": False, "opens_today": [], "listed_today": [],
    }
    with patch("ipo_watcher.gmp_source.poll_gmp_snapshots", return_value=poll_result), \
         patch("ipo_watcher.run.send_application_open_alerts") as mock_open_send, \
         patch("ipo_watcher.run.send_subscription_threshold_alerts", return_value=True):
        ok = gmp_source.main()
    mock_open_send.assert_not_called()
    assert ok is True


def test_poll_listed_row_carries_listing_date(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, _owner(conn), company_id)
    rows = _run_poll(conn, [{**LISTED, "listing_date": "2026-12-18"}])["listed_today"]
    assert rows[0]["listing_date"] == "2026-12-18"


def test_poll_does_not_flag_withdrawn_ipo_opening_today(conn, monkeypatch):
    monkeypatch.setattr(gmp_source, "_today", lambda: "2026-11-18")
    db._get_or_create_company(conn, "Acme Robotics Ltd")
    entry = {"name": "Acme Robotics Ltd", "open_date": "2026-11-18", "status": "withdrawn"}
    assert _run_poll(conn, [entry])["opens_today"] == []
