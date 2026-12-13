from unittest.mock import patch, MagicMock

import pytest

from ipo_watcher.d1_connection import D1Connection, D1Error


def _mock_response(json_data):
    resp = MagicMock()
    resp.json.return_value = json_data
    return resp


def test_execute_select_returns_dict_rows():
    conn = D1Connection("acct", "db", "token")
    response_json = {
        "success": True,
        "result": [{"results": [{"id": 1, "name": "Acme"}], "success": True,
                    "meta": {"changes": 0, "last_row_id": 0}}],
    }
    with patch("ipo_watcher.d1_connection.requests.post", return_value=_mock_response(response_json)):
        cur = conn.execute("SELECT * FROM companies WHERE id = ?", (1,))
    assert cur.fetchall() == [{"id": 1, "name": "Acme"}]
    assert cur.fetchone() == {"id": 1, "name": "Acme"}


def test_execute_fetchone_returns_none_when_no_rows():
    conn = D1Connection("acct", "db", "token")
    response_json = {"success": True, "result": [{"results": [], "success": True, "meta": {"changes": 0, "last_row_id": 0}}]}
    with patch("ipo_watcher.d1_connection.requests.post", return_value=_mock_response(response_json)):
        cur = conn.execute("SELECT * FROM companies WHERE id = ?", (999,))
    assert cur.fetchone() is None


def test_execute_insert_sets_rowcount_and_lastrowid():
    conn = D1Connection("acct", "db", "token")
    response_json = {"success": True, "result": [{"results": [], "success": True, "meta": {"changes": 1, "last_row_id": 42}}]}
    with patch("ipo_watcher.d1_connection.requests.post", return_value=_mock_response(response_json)):
        cur = conn.execute("INSERT INTO companies (name) VALUES (?)", ("Acme",))
    assert cur.rowcount == 1
    assert cur.lastrowid == 42


def test_execute_without_params_omits_params_key():
    conn = D1Connection("acct", "db", "token")
    response_json = {"success": True, "result": [{"results": [], "success": True, "meta": {"changes": 0, "last_row_id": 0}}]}
    with patch("ipo_watcher.d1_connection.requests.post", return_value=_mock_response(response_json)) as mock_post:
        conn.execute("PRAGMA table_info(companies)")
    assert "params" not in mock_post.call_args.kwargs["json"]


def test_execute_with_params_sends_them_as_a_list():
    conn = D1Connection("acct", "db", "token")
    response_json = {"success": True, "result": [{"results": [], "success": True, "meta": {"changes": 0, "last_row_id": 0}}]}
    with patch("ipo_watcher.d1_connection.requests.post", return_value=_mock_response(response_json)) as mock_post:
        conn.execute("SELECT * FROM companies WHERE id = ?", (1,))
    assert mock_post.call_args.kwargs["json"]["params"] == [1]


def test_executescript_sends_full_multi_statement_sql_in_one_call():
    conn = D1Connection("acct", "db", "token")
    response_json = {"success": True, "result": [
        {"results": [], "success": True, "meta": {"changes": 0, "last_row_id": 0}},
        {"results": [], "success": True, "meta": {"changes": 0, "last_row_id": 0}},
    ]}
    script = "CREATE TABLE a (id INTEGER); CREATE TABLE b (id INTEGER);"
    with patch("ipo_watcher.d1_connection.requests.post", return_value=_mock_response(response_json)) as mock_post:
        conn.executescript(script)
    mock_post.assert_called_once()
    assert mock_post.call_args.kwargs["json"]["sql"] == script


def test_executemany_sends_one_call_per_params_tuple():
    conn = D1Connection("acct", "db", "token")
    response_json = {"success": True, "result": [{"results": [], "success": True, "meta": {"changes": 1, "last_row_id": 0}}]}
    with patch("ipo_watcher.d1_connection.requests.post", return_value=_mock_response(response_json)) as mock_post:
        conn.executemany("UPDATE filings SET notified_at = ? WHERE id = ?", [("t1", 1), ("t1", 2)])
    assert mock_post.call_count == 2


def test_commit_is_a_noop():
    conn = D1Connection("acct", "db", "token")
    with patch("ipo_watcher.d1_connection.requests.post") as mock_post:
        conn.commit()
    mock_post.assert_not_called()


def test_close_is_a_noop():
    # run.py/gmp_source.py/watch_handler.py all call conn.close() in a
    # finally block, matching sqlite3.Connection's interface - D1Connection
    # holds no persistent resource (each call is its own HTTP request), so
    # this just needs to exist and not raise.
    conn = D1Connection("acct", "db", "token")
    with patch("ipo_watcher.d1_connection.requests.post") as mock_post:
        conn.close()
    mock_post.assert_not_called()


def test_execute_raises_d1error_on_success_false():
    conn = D1Connection("acct", "db", "token")
    response_json = {"success": False, "errors": [{"code": 7500, "message": "FOREIGN KEY constraint failed"}], "result": None}
    with patch("ipo_watcher.d1_connection.requests.post", return_value=_mock_response(response_json)):
        with pytest.raises(D1Error):
            conn.execute("INSERT INTO filings (company_id) VALUES (?)", (9999,))


def test_execute_sends_authorization_header_and_correct_url():
    conn = D1Connection("acct123", "db456", "tok789")
    response_json = {"success": True, "result": [{"results": [], "success": True, "meta": {"changes": 0, "last_row_id": 0}}]}
    with patch("ipo_watcher.d1_connection.requests.post", return_value=_mock_response(response_json)) as mock_post:
        conn.execute("SELECT 1")
    call = mock_post.call_args
    assert call.args[0] == "https://api.cloudflare.com/client/v4/accounts/acct123/d1/database/db456/query"
    assert call.kwargs["headers"]["Authorization"] == "Bearer tok789"
