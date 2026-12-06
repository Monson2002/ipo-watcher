from unittest.mock import MagicMock, patch

import pytest
import requests

from ipo_watcher import db, gmp_source
from ipo_watcher.gmp_source import (
    GmpRow,
    fetch_gmp_listing,
    match_company,
    parse_gmp_listing,
    poll_gmp_snapshots,
)


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    db.init_db(c)
    yield c
    c.close()


@pytest.fixture(autouse=True)
def _default_api_key(monkeypatch):
    monkeypatch.setattr("ipo_watcher.gmp_source.config.IPO_GURU_API_KEY", "test-key-123")


def _envelope(entries):
    return {"success": True, "plan": "standard", "count": len(entries), "data": entries}


def test_parse_gmp_listing_normal_row():
    response = _envelope([
        {
            "slug": "acme-robotics",
            "name": "Acme Robotics Ltd",
            "display_name": "Acme Robotics",
            "status": "Open",
            "gmp": {
                "price": "7.5",
                "percentage": "5.07",
                "estimated_listing_price": 155.5,
                "updated_at_label": "22 Sep 2026, 12:36 PM IST",
            },
        }
    ])
    rows = parse_gmp_listing(response)
    assert rows == [GmpRow(company_name="Acme Robotics Ltd", gmp_pct=5.07, gmp_rupees=7.5)]


def test_parse_gmp_listing_skips_entry_with_no_gmp_key():
    response = _envelope([
        {"slug": "upcoming-co", "name": "Upcoming Co Ltd", "status": "Upcoming"},
    ])
    assert parse_gmp_listing(response) == []


def test_parse_gmp_listing_skips_entry_with_unparseable_percentage():
    response = _envelope([
        {"name": "Bad Data Ltd", "gmp": {"price": "7.5", "percentage": "N/A"}},
    ])
    assert parse_gmp_listing(response) == []


def test_parse_gmp_listing_ignores_unknown_fields():
    response = _envelope([
        {
            "name": "Future Fields Ltd",
            "gmp": {"price": "10", "percentage": "8.0"},
            "some_new_field_ipo_guru_adds_later": {"nested": True},
        }
    ])
    rows = parse_gmp_listing(response)
    assert rows == [GmpRow(company_name="Future Fields Ltd", gmp_pct=8.0, gmp_rupees=10.0)]


def test_parse_gmp_listing_handles_missing_gmp_rupees_price():
    response = _envelope([
        {"name": "Percent Only Ltd", "gmp": {"percentage": "3.2"}},
    ])
    rows = parse_gmp_listing(response)
    assert rows == [GmpRow(company_name="Percent Only Ltd", gmp_pct=3.2, gmp_rupees=None)]


def test_parse_gmp_listing_skips_entry_with_nan_or_infinite_percentage():
    response = _envelope([
        {"name": "Nan Co Ltd", "gmp": {"percentage": "nan"}},
        {"name": "Inf Co Ltd", "gmp": {"percentage": "inf"}},
    ])
    assert parse_gmp_listing(response) == []


def test_parse_gmp_listing_skips_entry_with_missing_name():
    response = _envelope([
        {"gmp": {"percentage": "5.0", "price": "7.0"}},
    ])
    assert parse_gmp_listing(response) == []


def test_parse_gmp_listing_handles_data_key_being_none():
    response = {"success": False, "error": "missing_key", "data": None}
    assert parse_gmp_listing(response) == []


def test_parse_gmp_listing_handles_non_dict_response():
    assert parse_gmp_listing(["not", "a", "dict"]) == []


def test_parse_gmp_listing_handles_non_list_data_value():
    assert parse_gmp_listing({"data": "x"}) == []


def test_parse_gmp_listing_skips_null_entries():
    response = _envelope([None, {"name": "Acme Robotics Ltd", "gmp": {"percentage": "5.0"}}])
    rows = parse_gmp_listing(response)
    assert len(rows) == 1
    assert rows[0].company_name == "Acme Robotics Ltd"


def test_parse_gmp_listing_skips_non_dict_entries():
    response = _envelope(["just a string", {"name": "Acme Robotics Ltd", "gmp": {"percentage": "5.0"}}])
    rows = parse_gmp_listing(response)
    assert len(rows) == 1
    assert rows[0].company_name == "Acme Robotics Ltd"


def test_parse_gmp_listing_skips_entry_with_non_string_name():
    response = _envelope([
        {"name": 12345, "gmp": {"percentage": "5.0"}},
        {"name": "Acme Robotics Ltd", "gmp": {"percentage": "5.0"}},
    ])
    rows = parse_gmp_listing(response)
    assert len(rows) == 1
    assert rows[0].company_name == "Acme Robotics Ltd"


def test_parse_gmp_listing_reads_close_date_and_is_listed():
    response = _envelope([
        {
            "name": "Acme Robotics Ltd",
            "gmp": {"percentage": "5.07", "price": "7.5"},
            "close_date": "2026-10-20",
            "is_listed": False,
        }
    ])
    rows = parse_gmp_listing(response)
    assert rows == [
        GmpRow(
            company_name="Acme Robotics Ltd",
            gmp_pct=5.07,
            gmp_rupees=7.5,
            close_date="2026-10-20",
            is_listed=False,
        )
    ]


def test_parse_gmp_listing_treats_unexpected_is_listed_type_as_none():
    response = _envelope([
        {"name": "Weird Co Ltd", "gmp": {"percentage": "5.0"}, "is_listed": "yes please"},
    ])
    rows = parse_gmp_listing(response)
    assert rows[0].is_listed is None


def test_parse_gmp_listing_accepts_string_booleans_for_is_listed():
    response = _envelope([
        {"name": "String True Ltd", "gmp": {"percentage": "5.0"}, "is_listed": "true"},
        {"name": "String False Ltd", "gmp": {"percentage": "5.0"}, "is_listed": "false"},
    ])
    rows = parse_gmp_listing(response)
    assert rows[0].is_listed is True
    assert rows[1].is_listed is False


def test_parse_gmp_listing_treats_malformed_close_date_as_none():
    response = _envelope([
        {"name": "Bad Date Ltd", "gmp": {"percentage": "5.0"}, "close_date": "20-Oct-2026"},
    ])
    rows = parse_gmp_listing(response)
    assert rows[0].close_date is None


def test_parse_gmp_listing_defaults_close_date_and_is_listed_to_none_when_absent():
    response = _envelope([
        {"name": "Upcoming Co Ltd", "gmp": {"percentage": "5.0"}},
    ])
    rows = parse_gmp_listing(response)
    assert rows[0].close_date is None
    assert rows[0].is_listed is None


def test_parse_gmp_listing_reads_open_date():
    response = _envelope([
        {
            "name": "Acme Robotics Ltd",
            "gmp": {"percentage": "5.07", "price": "7.5"},
            "open_date": "2026-11-18",
        }
    ])
    rows = parse_gmp_listing(response)
    assert rows[0].open_date == "2026-11-18"


def test_parse_gmp_listing_treats_malformed_open_date_as_none():
    response = _envelope([
        {"name": "Bad Date Ltd", "gmp": {"percentage": "5.0"}, "open_date": "18-Nov-2026"},
    ])
    rows = parse_gmp_listing(response)
    assert rows[0].open_date is None


def test_parse_gmp_listing_defaults_open_date_to_none_when_absent():
    response = _envelope([
        {"name": "Upcoming Co Ltd", "gmp": {"percentage": "5.0"}},
    ])
    rows = parse_gmp_listing(response)
    assert rows[0].open_date is None


def test_parse_gmp_listing_reads_listing_price_and_gain():
    response = _envelope([
        {
            "name": "Acme Robotics Ltd",
            "gmp": {"percentage": "5.07", "price": "7.5"},
            "listing_price": "145.5",
            "listing_gain_percent": "21.3",
        }
    ])
    rows = parse_gmp_listing(response)
    assert rows[0].listing_price == 145.5
    assert rows[0].listing_gain_percent == 21.3


def test_parse_gmp_listing_defaults_listing_fields_to_none_when_absent():
    response = _envelope([{"name": "Upcoming Co Ltd", "gmp": {"percentage": "5.0"}}])
    rows = parse_gmp_listing(response)
    assert rows[0].listing_price is None
    assert rows[0].listing_gain_percent is None


def test_parse_gmp_listing_treats_malformed_listing_fields_as_none():
    response = _envelope([
        {"name": "Bad Co Ltd", "gmp": {"percentage": "5.0"}, "listing_price": "not-a-number"},
    ])
    rows = parse_gmp_listing(response)
    assert rows[0].listing_price is None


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


def test_fetch_gmp_listing_uses_v2_endpoint_with_no_month_limit():
    fake_response = MagicMock()
    fake_response.json.return_value = {"success": True, "data": []}
    fake_response.raise_for_status = MagicMock()
    with patch("ipo_watcher.gmp_source.requests.get", return_value=fake_response) as mock_get:
        fetch_gmp_listing()
    args, _ = mock_get.call_args
    assert args[0] == "https://www.ipoguru.in/api/v2/ipos?months=0"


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


def test_poll_gmp_snapshots_all_matched(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    fake_json = {
        "success": True,
        "data": [{"name": "Acme Robotics Ltd", "gmp": {"percentage": "5.07", "price": "7.5"}}],
    }
    with patch("ipo_watcher.gmp_source.fetch_gmp_listing", return_value=fake_json):
        result = poll_gmp_snapshots(conn)
    assert result == {
        "matched": 1, "unmatched": 0, "skipped_errors": 0, "failed": False, "opens_today": [], "listed_today": [],
    }
    assert db.get_latest_gmp_pct(conn, company_id) == 5.07


def test_poll_gmp_snapshots_partial_match(conn):
    db._get_or_create_company(conn, "Acme Robotics Ltd")
    fake_json = {
        "success": True,
        "data": [
            {"name": "Acme Robotics Ltd", "gmp": {"percentage": "5.0", "price": "7.0"}},
            {"name": "Totally Unknown Co", "gmp": {"percentage": "9.0", "price": "12.0"}},
        ],
    }
    with patch("ipo_watcher.gmp_source.fetch_gmp_listing", return_value=fake_json):
        result = poll_gmp_snapshots(conn)
    assert result == {
        "matched": 1, "unmatched": 1, "skipped_errors": 0, "failed": False, "opens_today": [], "listed_today": [],
    }
    assert conn.execute("SELECT COUNT(*) AS n FROM gmp_snapshots").fetchone()["n"] == 1


def test_poll_gmp_snapshots_does_not_cross_attribute_between_companies(conn):
    company_a, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    company_b, _ = db._get_or_create_company(conn, "Gaurik Fashions Limited")
    fake_json = {
        "success": True,
        "data": [
            {"name": "Acme Robotics Ltd", "gmp": {"percentage": "5.0", "price": "7.0"}},
            {"name": "Gaurik Fashions Limited", "gmp": {"percentage": "20.0", "price": "40.0"}},
        ],
    }
    with patch("ipo_watcher.gmp_source.fetch_gmp_listing", return_value=fake_json):
        poll_gmp_snapshots(conn)
    assert db.get_latest_gmp_pct(conn, company_a) == 5.0
    assert db.get_latest_gmp_pct(conn, company_b) == 20.0


def test_poll_gmp_snapshots_counts_skipped_errors_for_malformed_rows(conn):
    db._get_or_create_company(conn, "Acme Robotics Ltd")
    fake_json = {
        "success": True,
        "data": [
            {"name": "Acme Robotics Ltd", "gmp": {"percentage": "5.0", "price": "7.0"}},
            {"name": "Bad Data Ltd", "gmp": {"percentage": "N/A"}},
            {"gmp": {"percentage": "9.0"}},
        ],
    }
    with patch("ipo_watcher.gmp_source.fetch_gmp_listing", return_value=fake_json):
        result = poll_gmp_snapshots(conn)
    assert result == {
        "matched": 1, "unmatched": 0, "skipped_errors": 2, "failed": False, "opens_today": [], "listed_today": [],
    }


def test_poll_gmp_snapshots_passes_close_date_and_is_listed_through(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    fake_json = {
        "success": True,
        "data": [{
            "name": "Acme Robotics Ltd",
            "gmp": {"percentage": "5.0", "price": "7.0"},
            "close_date": "2026-10-20",
            "is_listed": False,
        }],
    }
    with patch("ipo_watcher.gmp_source.fetch_gmp_listing", return_value=fake_json):
        poll_gmp_snapshots(conn)
    assert db.get_latest_close_date(conn, company_id) == "2026-10-20"
    assert db.get_latest_is_listed(conn, company_id) is False


def test_poll_gmp_snapshots_flags_company_whose_window_opens_today(conn, monkeypatch):
    monkeypatch.setattr(gmp_source, "_today", lambda: "2026-11-18")
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    fake_json = {
        "success": True,
        "data": [{
            "name": "Acme Robotics Ltd",
            "gmp": {"percentage": "18.4"},
            "open_date": "2026-11-18",
        }],
    }
    with patch("ipo_watcher.gmp_source.fetch_gmp_listing", return_value=fake_json):
        result = poll_gmp_snapshots(conn)
    assert result["opens_today"] == [{
        "company_id": company_id, "company_name": "Acme Robotics Ltd",
        "gmp_pct": 18.4, "open_date": "2026-11-18",
    }]


def test_poll_gmp_snapshots_does_not_reflag_once_already_notified(conn, monkeypatch):
    monkeypatch.setattr(gmp_source, "_today", lambda: "2026-11-18")
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.record_application_open_notification(conn, company_id, "2026-11-18")
    fake_json = {
        "success": True,
        "data": [{
            "name": "Acme Robotics Ltd",
            "gmp": {"percentage": "18.4"},
            "open_date": "2026-11-18",
        }],
    }
    with patch("ipo_watcher.gmp_source.fetch_gmp_listing", return_value=fake_json):
        result = poll_gmp_snapshots(conn)
    assert result["opens_today"] == []


def test_poll_gmp_snapshots_flags_open_day_even_when_an_earlier_poll_already_stored_the_same_open_date(conn, monkeypatch):
    # Regression: IPO Guru reports open_date days before the window opens,
    # so a gmp_snapshots row carrying it already exists long before "today"
    # matches. The real trigger day must still fire — dedup must be based
    # on whether the alert was actually SENT (application_open_notifications),
    # never on gmp_snapshots already containing this open_date value.
    monkeypatch.setattr(gmp_source, "_today", lambda: "2026-11-13")
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    earlier_poll_json = {
        "success": True,
        "data": [{
            "name": "Acme Robotics Ltd",
            "gmp": {"percentage": "4.0"},
            "open_date": "2026-11-18",
        }],
    }
    with patch("ipo_watcher.gmp_source.fetch_gmp_listing", return_value=earlier_poll_json):
        earlier_result = poll_gmp_snapshots(conn)
    assert earlier_result["opens_today"] == []

    monkeypatch.setattr(gmp_source, "_today", lambda: "2026-11-18")
    open_day_json = {
        "success": True,
        "data": [{
            "name": "Acme Robotics Ltd",
            "gmp": {"percentage": "18.4"},
            "open_date": "2026-11-18",
        }],
    }
    with patch("ipo_watcher.gmp_source.fetch_gmp_listing", return_value=open_day_json):
        open_day_result = poll_gmp_snapshots(conn)
    assert open_day_result["opens_today"] == [{
        "company_id": company_id, "company_name": "Acme Robotics Ltd",
        "gmp_pct": 18.4, "open_date": "2026-11-18",
    }]


def test_poll_gmp_snapshots_does_not_duplicate_a_company_appearing_twice_in_one_response(conn, monkeypatch):
    # The dedup table is only updated after the whole poll completes and
    # the send succeeds (so a failed send can retry) — which means it
    # can't catch two rows for the same company within a single poll on
    # its own. A per-poll "already queued" guard is needed too.
    monkeypatch.setattr(gmp_source, "_today", lambda: "2026-11-18")
    db._get_or_create_company(conn, "Acme Robotics Ltd")
    fake_json = {
        "success": True,
        "data": [
            {"name": "Acme Robotics Ltd", "gmp": {"percentage": "18.0"}, "open_date": "2026-11-18"},
            {"name": "Acme Robotics Ltd", "gmp": {"percentage": "18.4"}, "open_date": "2026-11-18"},
        ],
    }
    with patch("ipo_watcher.gmp_source.fetch_gmp_listing", return_value=fake_json):
        result = poll_gmp_snapshots(conn)
    assert len(result["opens_today"]) == 1


def test_poll_gmp_snapshots_does_not_flag_company_opening_a_different_day(conn, monkeypatch):
    monkeypatch.setattr(gmp_source, "_today", lambda: "2026-11-18")
    db._get_or_create_company(conn, "Acme Robotics Ltd")
    fake_json = {
        "success": True,
        "data": [{
            "name": "Acme Robotics Ltd",
            "gmp": {"percentage": "18.4"},
            "open_date": "2026-11-20",
        }],
    }
    with patch("ipo_watcher.gmp_source.fetch_gmp_listing", return_value=fake_json):
        result = poll_gmp_snapshots(conn)
    assert result["opens_today"] == []


def test_poll_gmp_snapshots_flags_listed_today_for_watched_company_with_price(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, company_id)
    fake_json = {
        "success": True,
        "data": [{
            "name": "Acme Robotics Ltd", "gmp": {"percentage": "18.4"},
            "is_listed": True, "listing_price": "145.5", "listing_gain_percent": "21.3",
        }],
    }
    with patch("ipo_watcher.gmp_source.fetch_gmp_listing", return_value=fake_json):
        result = poll_gmp_snapshots(conn)
    assert result["listed_today"] == [{
        "company_id": company_id, "company_name": "Acme Robotics Ltd",
        "gmp_pct": 18.4, "listing_price": 145.5, "listing_gain_percent": 21.3,
    }]


def test_poll_gmp_snapshots_does_not_flag_unwatched_company_as_listed_today(conn):
    db._get_or_create_company(conn, "Acme Robotics Ltd")  # not watched
    fake_json = {
        "success": True,
        "data": [{
            "name": "Acme Robotics Ltd", "gmp": {"percentage": "18.4"},
            "is_listed": True, "listing_price": "145.5",
        }],
    }
    with patch("ipo_watcher.gmp_source.fetch_gmp_listing", return_value=fake_json):
        result = poll_gmp_snapshots(conn)
    assert result["listed_today"] == []


def test_poll_gmp_snapshots_waits_for_listing_price_before_flagging(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, company_id)
    is_listed_no_price = {
        "success": True,
        "data": [{"name": "Acme Robotics Ltd", "gmp": {"percentage": "18.4"}, "is_listed": True}],
    }
    with patch("ipo_watcher.gmp_source.fetch_gmp_listing", return_value=is_listed_no_price):
        first_result = poll_gmp_snapshots(conn)
    assert first_result["listed_today"] == []

    is_listed_with_price = {
        "success": True,
        "data": [{
            "name": "Acme Robotics Ltd", "gmp": {"percentage": "18.4"},
            "is_listed": True, "listing_price": "145.5",
        }],
    }
    with patch("ipo_watcher.gmp_source.fetch_gmp_listing", return_value=is_listed_with_price):
        second_result = poll_gmp_snapshots(conn)
    assert len(second_result["listed_today"]) == 1
    assert second_result["listed_today"][0]["company_id"] == company_id


def test_poll_gmp_snapshots_does_not_reflag_once_listing_day_notified(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, company_id)
    db.record_listing_day_notification(conn, company_id)
    fake_json = {
        "success": True,
        "data": [{
            "name": "Acme Robotics Ltd", "gmp": {"percentage": "18.4"},
            "is_listed": True, "listing_price": "145.5",
        }],
    }
    with patch("ipo_watcher.gmp_source.fetch_gmp_listing", return_value=fake_json):
        result = poll_gmp_snapshots(conn)
    assert result["listed_today"] == []


def test_poll_gmp_snapshots_does_not_duplicate_listed_today_for_two_entries_in_one_response(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, company_id)
    fake_json = {
        "success": True,
        "data": [
            {"name": "Acme Robotics Ltd", "gmp": {"percentage": "18.0"}, "is_listed": True, "listing_price": "145.0"},
            {"name": "Acme Robotics Ltd", "gmp": {"percentage": "18.4"}, "is_listed": True, "listing_price": "145.5"},
        ],
    }
    with patch("ipo_watcher.gmp_source.fetch_gmp_listing", return_value=fake_json):
        result = poll_gmp_snapshots(conn)
    assert len(result["listed_today"]) == 1


def test_poll_gmp_snapshots_skips_cleanly_when_api_key_missing(conn, monkeypatch):
    monkeypatch.setattr("ipo_watcher.gmp_source.config.IPO_GURU_API_KEY", "")
    db._get_or_create_company(conn, "Acme Robotics Ltd")
    with patch("ipo_watcher.gmp_source.requests.get") as mock_get:
        result = poll_gmp_snapshots(conn)
    mock_get.assert_not_called()
    assert result == {
        "matched": 0, "unmatched": 0, "skipped_errors": 0, "failed": True, "opens_today": [], "listed_today": [],
    }


def test_poll_gmp_snapshots_aborts_cleanly_on_http_error(conn):
    db._get_or_create_company(conn, "Acme Robotics Ltd")
    with patch(
        "ipo_watcher.gmp_source.fetch_gmp_listing",
        side_effect=requests.HTTPError("429 Client Error"),
    ):
        result = poll_gmp_snapshots(conn)
    assert result == {
        "matched": 0, "unmatched": 0, "skipped_errors": 0, "failed": True, "opens_today": [], "listed_today": [],
    }
    assert conn.execute("SELECT COUNT(*) AS n FROM gmp_snapshots").fetchone()["n"] == 0


def test_poll_gmp_snapshots_does_not_crash_on_non_dict_response(conn):
    db._get_or_create_company(conn, "Acme Robotics Ltd")
    with patch("ipo_watcher.gmp_source.fetch_gmp_listing", return_value=["not", "a", "dict"]):
        result = poll_gmp_snapshots(conn)
    assert result == {
        "matched": 0, "unmatched": 0, "skipped_errors": 0, "failed": False, "opens_today": [], "listed_today": [],
    }


def test_poll_gmp_snapshots_aborts_cleanly_on_network_error(conn):
    db._get_or_create_company(conn, "Acme Robotics Ltd")
    with patch(
        "ipo_watcher.gmp_source.fetch_gmp_listing",
        side_effect=requests.ConnectionError("boom"),
    ):
        result = poll_gmp_snapshots(conn)
    assert result == {
        "matched": 0, "unmatched": 0, "skipped_errors": 0, "failed": True, "opens_today": [], "listed_today": [],
    }
    assert conn.execute("SELECT COUNT(*) AS n FROM gmp_snapshots").fetchone()["n"] == 0


def test_main_returns_true_when_poll_and_update_alerts_both_succeed(tmp_path, monkeypatch):
    monkeypatch.setattr(gmp_source.config, "DB_PATH", str(tmp_path / "main_ok.db"))
    with patch("ipo_watcher.gmp_source.poll_gmp_snapshots", return_value={"matched": 1, "unmatched": 0, "skipped_errors": 0, "failed": False}), \
         patch("ipo_watcher.run.send_gmp_update_alerts", return_value=True):
        ok = gmp_source.main()
    assert ok is True


def test_main_returns_false_when_poll_failed(tmp_path, monkeypatch):
    monkeypatch.setattr(gmp_source.config, "DB_PATH", str(tmp_path / "main_poll_fail.db"))
    with patch("ipo_watcher.gmp_source.poll_gmp_snapshots", return_value={"matched": 0, "unmatched": 0, "skipped_errors": 0, "failed": True}), \
         patch("ipo_watcher.run.send_gmp_update_alerts", return_value=True):
        ok = gmp_source.main()
    assert ok is False


def test_main_returns_false_when_update_alert_send_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(gmp_source.config, "DB_PATH", str(tmp_path / "main_alert_fail.db"))
    with patch("ipo_watcher.gmp_source.poll_gmp_snapshots", return_value={"matched": 1, "unmatched": 0, "skipped_errors": 0, "failed": False}), \
         patch("ipo_watcher.run.send_gmp_update_alerts", return_value=False):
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
            "gmp_pct": 18.4, "open_date": "2026-11-18",
        }],
    }
    with patch("ipo_watcher.gmp_source.poll_gmp_snapshots", return_value=poll_result), \
         patch("ipo_watcher.run.send_application_open_alerts", return_value=True) as mock_open_send, \
         patch("ipo_watcher.run.send_gmp_update_alerts", return_value=True), \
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
            "gmp_pct": 18.4, "open_date": "2026-11-18",
        }],
    }
    with patch("ipo_watcher.gmp_source.poll_gmp_snapshots", return_value=poll_result), \
         patch("ipo_watcher.run.send_application_open_alerts", return_value=False), \
         patch("ipo_watcher.run.send_gmp_update_alerts", return_value=True) as mock_update_send:
        ok = gmp_source.main()
    assert ok is False
    # A failed application-open send must not short-circuit the rest of
    # the cycle — the existing "GMP moved" alert still has to run.
    mock_update_send.assert_called_once()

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
        "opens_today": [{"company_id": company_id, "company_name": "Acme Robotics Ltd", "gmp_pct": 18.4, "open_date": "2026-12-05"}],
        "listed_today": [],
    }
    with patch("ipo_watcher.gmp_source.poll_gmp_snapshots", return_value=poll_result), \
         patch("ipo_watcher.run.send_application_open_alerts", return_value=True) as mock_open_send, \
         patch("ipo_watcher.run.send_gmp_update_alerts", return_value=True), \
         patch("ipo_watcher.run.send_watch_digest", return_value=True):
        gmp_source.main()
    args = mock_open_send.call_args[0]
    assert len(args) == 2  # (conn, rows) — not just (rows,)


def test_main_sends_listing_day_alert_and_records_notification(tmp_path, monkeypatch):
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
            "gmp_pct": 18.4, "listing_price": 145.5, "listing_gain_percent": 21.3,
        }],
    }
    with patch("ipo_watcher.gmp_source.poll_gmp_snapshots", return_value=poll_result), \
         patch("ipo_watcher.run.send_listing_day_alerts", return_value=True) as mock_listed_send, \
         patch("ipo_watcher.run.send_gmp_update_alerts", return_value=True), \
         patch("ipo_watcher.run.send_watch_digest", return_value=True):
        ok = gmp_source.main()
    mock_listed_send.assert_called_once_with(poll_result["listed_today"])
    assert ok is True
    verify_conn = db.connect(db_path)
    assert db.has_notified_listing_day(verify_conn, company_id) is True
    verify_conn.close()


def test_main_calls_send_watch_digest(tmp_path, monkeypatch):
    monkeypatch.setattr(gmp_source.config, "DB_PATH", str(tmp_path / "main_digest.db"))
    poll_result = {
        "matched": 0, "unmatched": 0, "skipped_errors": 0, "failed": False,
        "opens_today": [], "listed_today": [],
    }
    with patch("ipo_watcher.gmp_source.poll_gmp_snapshots", return_value=poll_result), \
         patch("ipo_watcher.run.send_gmp_update_alerts", return_value=True), \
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
         patch("ipo_watcher.run.send_gmp_update_alerts", return_value=True):
        ok = gmp_source.main()
    mock_open_send.assert_not_called()
    assert ok is True
