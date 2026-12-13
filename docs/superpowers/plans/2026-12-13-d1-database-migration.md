# D1 Database Migration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stop tracking `data/ipo_watcher.db` in git. Replace it with Cloudflare D1, reached via a drop-in connection adapter so `ipo_watcher/db.py`'s ~25 functions and every caller stay byte-for-byte unchanged. Local dev and the pytest suite keep using plain SQLite; only GitHub Actions (production) talks to D1.

**Architecture:** A new `D1Connection`/`D1Cursor` pair in `ipo_watcher/d1_connection.py` implements exactly the subset of the `sqlite3.Connection`/cursor interface `db.py` actually calls (`execute`, `executemany`, `executescript`, `commit`, dict-style row access, `.rowcount`/`.lastrowid`), backed by HTTP calls to Cloudflare D1's REST query API. `db.connect()` picks this adapter or real `sqlite3` based on three new optional config vars. The three GitHub Actions workflows lose their "commit the db file back" step and gain the three Cloudflare secrets instead.

**Tech Stack:** Python, `requests` (already a direct dependency — no new one), Cloudflare D1 REST API, `wrangler` CLI (one-time migration only, user-run).

**Spec:** `docs/superpowers/specs/2026-12-13-d1-database-migration-design.md`

## Global Constraints

- `db.py`'s ~25 functions and every call site in `run.py`/`gmp_source.py`/`watch_handler.py` must not change at all — confirmed via a live spike that D1's REST API supports multi-statement calls, `PRAGMA table_info`, numeric params, and dict-keyed row results identically to `sqlite3` (spec's "Spike findings").
- The pytest suite (270 tests as of this plan) must keep passing exactly as-is with zero new network calls — tests never set the three Cloudflare config vars, so `db.connect()` always falls back to real `sqlite3` for them.
- Migration cutover is **freeze then cut over** (spec's decision): the two cron-scheduled workflows have their schedules disabled before the "remove commit step" change ships, and are only re-enabled after the one-time data migration is confirmed.
- `git add` is as far as any task's "Commit" step goes in this repo (CLAUDE.md) — never `git commit`/`git push`. Every task below's "Commit" step means `git add` only.

## Review Focus

- **A D1 API call that returns HTTP 200 but `"success": false`** (e.g. a constraint violation) — must raise, not silently return empty/zero results as if the write succeeded. Covered in Task 2.
- **`executemany` with an empty sequence** (mirrors `db.mark_notified(conn, [])`'s existing no-op early-return, but if that guard were ever removed, `executemany` itself must not make a pointless or malformed HTTP call for zero params) — covered in Task 2.
- **A workflow whose schedule was frozen in Task 3 but whose secrets weren't yet added** (the actual window this plan's whole sequencing exists to protect) — covered by Task 3's freeze happening in a separate, earlier commit from Task 4's "remove commit step," so no gap exists where cron is live, the commit step is gone, and D1 isn't yet configured.
- **The real migration dump including the `_cf_KV` bookkeeping table or `BEGIN TRANSACTION`/`COMMIT` wrapper lines**, which D1's own import docs say will break the import with "cannot start a transaction within a transaction" — covered by Task 7's exact cleanup steps.
- **Re-enabling the frozen schedules with the wrong cron values** (a transcription error restoring e.g. the wrong weekday list) — avoided by Task 3 commenting out the original lines in place rather than deleting them, so Task 8 uncomments rather than retypes.

---

### Task 1: `config.py` — Cloudflare D1 connection settings

**Files:**
- Modify: `ipo_watcher/config.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Consumes: nothing new.
- Produces: `config.CLOUDFLARE_ACCOUNT_ID`, `config.CLOUDFLARE_D1_DATABASE_ID`, `config.CLOUDFLARE_API_TOKEN` (all `str`, default `""`) — consumed by Task 2's `db.connect()`.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_config.py`:

```python
def test_cloudflare_account_id_defaults_to_empty_string(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "")
    import importlib
    importlib.reload(config)
    assert config.CLOUDFLARE_ACCOUNT_ID == ""


def test_cloudflare_account_id_reads_real_value(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct-123")
    import importlib
    importlib.reload(config)
    assert config.CLOUDFLARE_ACCOUNT_ID == "acct-123"


def test_cloudflare_d1_database_id_defaults_to_empty_string(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_D1_DATABASE_ID", "")
    import importlib
    importlib.reload(config)
    assert config.CLOUDFLARE_D1_DATABASE_ID == ""


def test_cloudflare_d1_database_id_reads_real_value(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_D1_DATABASE_ID", "db-456")
    import importlib
    importlib.reload(config)
    assert config.CLOUDFLARE_D1_DATABASE_ID == "db-456"


def test_cloudflare_api_token_defaults_to_empty_string(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "")
    import importlib
    importlib.reload(config)
    assert config.CLOUDFLARE_API_TOKEN == ""


def test_cloudflare_api_token_reads_real_value(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "tok-789")
    import importlib
    importlib.reload(config)
    assert config.CLOUDFLARE_API_TOKEN == "tok-789"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_config.py -k cloudflare -v`
Expected: `FAIL` — `AttributeError: module 'ipo_watcher.config' has no attribute 'CLOUDFLARE_ACCOUNT_ID'` (and similarly for the other two).

- [ ] **Step 3: Add the three config vars**

In `ipo_watcher/config.py`, after `WATCH_WORKER_URL = _env("WATCH_WORKER_URL")`:

```python
# Cloudflare D1 connection settings for ipo_watcher.d1_connection.D1Connection.
# When all three are set, db.connect() talks to D1 over its REST API
# instead of opening a local sqlite3 file - production (GitHub Actions)
# only. Local dev and the test suite never set these, so they always get
# plain sqlite3.
CLOUDFLARE_ACCOUNT_ID = _env("CLOUDFLARE_ACCOUNT_ID")
CLOUDFLARE_D1_DATABASE_ID = _env("CLOUDFLARE_D1_DATABASE_ID")
CLOUDFLARE_API_TOKEN = _env("CLOUDFLARE_API_TOKEN")
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_config.py -v`
Expected: all tests `PASS`.

- [ ] **Step 5: Commit**

```bash
git add ipo_watcher/config.py tests/test_config.py
```

---

### Task 2: `ipo_watcher/d1_connection.py` — the D1 adapter + `db.connect()` wiring

**Files:**
- Create: `ipo_watcher/d1_connection.py`
- Modify: `ipo_watcher/db.py` (`connect` only)
- Test: `tests/test_d1_connection.py` (new), `tests/test_db.py` (add two tests)

**Interfaces:**
- Consumes: `config.CLOUDFLARE_ACCOUNT_ID`/`CLOUDFLARE_D1_DATABASE_ID`/`CLOUDFLARE_API_TOKEN` (Task 1).
- Produces: `D1Connection(account_id, database_id, api_token)` with `.execute(sql, params=None)`, `.executemany(sql, seq_of_params)`, `.executescript(sql)`, `.commit()`; `D1Error` exception. `db.connect(db_path)`'s existing signature unchanged, but returns a `D1Connection` when all three Cloudflare config vars are set. No other function in `db.py` changes.

- [ ] **Step 1: Write the failing tests for `D1Connection`**

Create `tests/test_d1_connection.py`:

```python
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_d1_connection.py -v`
Expected: `FAIL` — `ModuleNotFoundError: No module named 'ipo_watcher.d1_connection'`.

- [ ] **Step 3: Implement `ipo_watcher/d1_connection.py`**

```python
import requests


class D1Error(Exception):
    pass


class D1Cursor:
    def __init__(self, rows, rowcount, lastrowid):
        self._rows = rows
        self.rowcount = rowcount
        self.lastrowid = lastrowid

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows

    def __iter__(self):
        return iter(self._rows)


class D1Connection:
    """Implements exactly the subset of sqlite3.Connection's interface
    ipo_watcher/db.py calls, backed by Cloudflare D1's REST query API -
    confirmed via a live spike (see docs/superpowers/specs/
    2026-12-13-d1-database-migration-design.md) that D1 supports
    multi-statement calls, PRAGMA table_info, numeric params, and
    dict-keyed row results identically to sqlite3."""

    def __init__(self, account_id, database_id, api_token):
        self._url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/d1/database/{database_id}/query"
        self._headers = {"Authorization": f"Bearer {api_token}", "Content-Type": "application/json"}

    def _query(self, sql, params=None):
        payload = {"sql": sql}
        if params is not None:
            payload["params"] = list(params)
        response = requests.post(self._url, headers=self._headers, json=payload, timeout=30)
        data = response.json()
        if not data.get("success"):
            raise D1Error(data)
        return data["result"]

    def execute(self, sql, params=None):
        result = self._query(sql, params)
        last = result[-1]
        return D1Cursor(last["results"], last["meta"]["changes"], last["meta"]["last_row_id"])

    def executemany(self, sql, seq_of_params):
        for params in seq_of_params:
            self._query(sql, params)

    def executescript(self, sql):
        self._query(sql)

    def commit(self):
        pass
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_d1_connection.py -v`
Expected: all tests `PASS`.

- [ ] **Step 5: Write the failing tests for `db.connect()`'s backend switch**

Add to `tests/test_db.py`:

```python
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
    conn = db.connect(str(tmp_path / "test.db"))
    assert isinstance(conn, sqlite3.Connection)
    conn.close()
```

Add `from ipo_watcher.d1_connection import D1Connection` to `tests/test_db.py`'s imports (`sqlite3` is very likely already imported there for other tests — check first and add only if missing).

- [ ] **Step 6: Run tests to verify they fail**

Run: `uv run pytest tests/test_db.py -k cloudflare_config -v`
Expected: `FAIL` — `AssertionError` (currently always returns a real `sqlite3.Connection` regardless of config).

- [ ] **Step 7: Update `db.connect()`**

In `ipo_watcher/db.py`, add the import `from . import d1_connection` near the top, and replace `connect`:

```python
def connect(db_path):
    if config.CLOUDFLARE_ACCOUNT_ID and config.CLOUDFLARE_D1_DATABASE_ID and config.CLOUDFLARE_API_TOKEN:
        return d1_connection.D1Connection(
            config.CLOUDFLARE_ACCOUNT_ID, config.CLOUDFLARE_D1_DATABASE_ID, config.CLOUDFLARE_API_TOKEN,
        )
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn
```

- [ ] **Step 8: Run tests to verify they pass**

Run: `uv run pytest tests/test_db.py tests/test_d1_connection.py -v`
Expected: all tests `PASS`.

- [ ] **Step 9: Run the full suite**

Run: `uv run pytest tests/ -v`
Expected: all tests `PASS` (270 existing + this task's new tests) — confirms zero behavior change for every existing caller.

- [ ] **Step 10: Commit**

```bash
git add ipo_watcher/d1_connection.py ipo_watcher/db.py tests/test_d1_connection.py tests/test_db.py
```

---

### Task 3: Freeze the two cron schedules

**Files:**
- Modify: `.github/workflows/sebi-collector.yml`, `.github/workflows/gmp-poller.yml`
- Test: `tests/test_workflows.py`

**Interfaces:**
- Consumes: nothing.
- Produces: nothing new — this task only disables two workflows' `schedule:` triggers ahead of Task 4's "remove the commit step" change, per the spec's freeze-then-cut-over decision. `watch-requests.yml` has no `schedule:` trigger (it only fires on `repository_dispatch`) and is untouched by this task.

- [ ] **Step 1: Write the failing tests**

Replace in `tests/test_workflows.py`:

```python
def test_collector_workflow_is_valid_yaml_with_expected_schedule():
    wf = _load("sebi-collector.yml")
    assert wf["on"]["schedule"] == [{"cron": "30 3 * * 1,3,5"}]
    assert "workflow_dispatch" in wf["on"]
```

with:

```python
def test_collector_workflow_schedule_is_disabled_during_migration_freeze():
    wf = _load("sebi-collector.yml")
    assert "schedule" not in wf["on"]
    assert "workflow_dispatch" in wf["on"]
```

and replace:

```python
def test_poller_workflow_is_valid_yaml_with_expected_schedule():
    wf = _load("gmp-poller.yml")
    expected_crons = [
        "30 3 * * 1-5", "15 4 * * 1-5", "1 5 * * 1-5", "45 5 * * 1-5",
        "30 6 * * 1-5", "15 7 * * 1-5", "1 8 * * 1-5", "45 8 * * 1-5",
        "30 9 * * 1-5", "15 10 * * 1-5",
    ]
    assert [c["cron"] for c in wf["on"]["schedule"]] == expected_crons
    assert "workflow_dispatch" in wf["on"]
```

with:

```python
def test_poller_workflow_schedule_is_disabled_during_migration_freeze():
    wf = _load("gmp-poller.yml")
    assert "schedule" not in wf["on"]
    assert "workflow_dispatch" in wf["on"]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_workflows.py -k migration_freeze -v`
Expected: `FAIL` — `KeyError`/`AssertionError` (schedule still present).

- [ ] **Step 3: Comment out both schedules**

In `.github/workflows/sebi-collector.yml`, replace:

```yaml
"on":
  schedule:
    - cron: '30 3 * * 1,3,5'
  workflow_dispatch: {}
```

with:

```yaml
"on":
  # Schedule temporarily disabled during the D1 migration cutover (see
  # docs/superpowers/plans/2026-12-13-d1-database-migration.md, Tasks 3/8) -
  # re-enable by uncommenting once Task 7's one-time data migration
  # confirms the real data landed in D1.
  # schedule:
  #   - cron: '30 3 * * 1,3,5'
  workflow_dispatch: {}
```

In `.github/workflows/gmp-poller.yml`, replace:

```yaml
"on":
  schedule:
    - cron: '30 3 * * 1-5'
    - cron: '15 4 * * 1-5'
    - cron: '1 5 * * 1-5'
    - cron: '45 5 * * 1-5'
    - cron: '30 6 * * 1-5'
    - cron: '15 7 * * 1-5'
    - cron: '1 8 * * 1-5'
    - cron: '45 8 * * 1-5'
    - cron: '30 9 * * 1-5'
    - cron: '15 10 * * 1-5'
  workflow_dispatch: {}
```

with:

```yaml
"on":
  # Schedule temporarily disabled during the D1 migration cutover (see
  # docs/superpowers/plans/2026-12-13-d1-database-migration.md, Tasks 3/8) -
  # re-enable by uncommenting once Task 7's one-time data migration
  # confirms the real data landed in D1.
  # schedule:
  #   - cron: '30 3 * * 1-5'
  #   - cron: '15 4 * * 1-5'
  #   - cron: '1 5 * * 1-5'
  #   - cron: '45 5 * * 1-5'
  #   - cron: '30 6 * * 1-5'
  #   - cron: '15 7 * * 1-5'
  #   - cron: '1 8 * * 1-5'
  #   - cron: '45 8 * * 1-5'
  #   - cron: '30 9 * * 1-5'
  #   - cron: '15 10 * * 1-5'
  workflow_dispatch: {}
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_workflows.py -v`
Expected: all tests `PASS`.

- [ ] **Step 5: Commit**

```bash
git add .github/workflows/sebi-collector.yml .github/workflows/gmp-poller.yml tests/test_workflows.py
```

---

### Task 4: Remove the "commit the DB" step, wire in the Cloudflare secrets

**Files:**
- Modify: `.github/workflows/sebi-collector.yml`, `.github/workflows/gmp-poller.yml`, `.github/workflows/watch-requests.yml`
- Test: `tests/test_workflows.py`

**Interfaces:**
- Consumes: Task 1's three config var names (used as the new secret names).
- Produces: nothing new — all three workflows stop committing `data/ipo_watcher.db` and start passing the three Cloudflare secrets through to their run step's env, so `db.connect()` (Task 2) picks D1 once those secrets exist in GitHub.

- [ ] **Step 1: Write the failing tests**

In `tests/test_workflows.py`, replace:

```python
def test_collector_workflow_secret_names_match_config():
    wf = _load("sebi-collector.yml")
    step = _find_step(wf, lambda s: "ipo_watcher.run" in s.get("run", ""))
    env = step.get("env", {})
    assert set(env.keys()) == {
        "RESEND_API_KEY", "ALERT_FROM", "ALERT_TO",
        "WATCH_LINK_SECRET", "WATCH_WORKER_URL",
    }
    for value in env.values():
        assert value.startswith("${{ secrets.")
```

with:

```python
def test_collector_workflow_secret_names_match_config():
    wf = _load("sebi-collector.yml")
    step = _find_step(wf, lambda s: "ipo_watcher.run" in s.get("run", ""))
    env = step.get("env", {})
    assert set(env.keys()) == {
        "RESEND_API_KEY", "ALERT_FROM", "ALERT_TO",
        "WATCH_LINK_SECRET", "WATCH_WORKER_URL",
        "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_D1_DATABASE_ID", "CLOUDFLARE_API_TOKEN",
    }
    for value in env.values():
        assert value.startswith("${{ secrets.")
```

and replace:

```python
def test_poller_workflow_secret_names_match_config():
    wf = _load("gmp-poller.yml")
    step = _find_step(wf, lambda s: "ipo_watcher.gmp_source" in s.get("run", ""))
    env = step.get("env", {})
    assert set(env.keys()) == {
        "RESEND_API_KEY", "ALERT_FROM", "ALERT_TO", "IPO_GURU_API_KEY",
        "GMP_MOVEMENT_THRESHOLD", "WATCH_LINK_SECRET", "WATCH_WORKER_URL",
    }
    for value in env.values():
        assert value.startswith("${{ secrets.")
```

with:

```python
def test_poller_workflow_secret_names_match_config():
    wf = _load("gmp-poller.yml")
    step = _find_step(wf, lambda s: "ipo_watcher.gmp_source" in s.get("run", ""))
    env = step.get("env", {})
    assert set(env.keys()) == {
        "RESEND_API_KEY", "ALERT_FROM", "ALERT_TO", "IPO_GURU_API_KEY",
        "GMP_MOVEMENT_THRESHOLD", "WATCH_LINK_SECRET", "WATCH_WORKER_URL",
        "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_D1_DATABASE_ID", "CLOUDFLARE_API_TOKEN",
    }
    for value in env.values():
        assert value.startswith("${{ secrets.")
```

Add a new test (watch-requests.yml never had a secret-names test before, since it never needed DB access until now):

```python
def test_watch_requests_workflow_secret_names_match_config():
    wf = _load("watch-requests.yml")
    step = _find_step(wf, lambda s: "ipo_watcher.watch_handler" in s.get("run", ""))
    env = step.get("env", {})
    assert set(env.keys()) == {
        "RESEND_API_KEY", "ALERT_FROM", "ALERT_TO",
        "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_D1_DATABASE_ID", "CLOUDFLARE_API_TOKEN",
    }
    for value in env.values():
        assert value.startswith("${{ secrets.")
```

Replace all three "commits database" tests:

```python
def test_collector_workflow_commits_database_even_after_a_prior_step_fails():
    ...

def test_poller_workflow_commits_database_even_after_a_prior_step_fails():
    ...

def test_watch_requests_workflow_commits_database_even_after_a_prior_step_fails():
    ...
```

with:

```python
def test_collector_workflow_no_longer_commits_a_database_file():
    wf = _load("sebi-collector.yml")
    for job in wf["jobs"].values():
        for step in job["steps"]:
            assert "Commit and push" not in step.get("name", "")


def test_poller_workflow_no_longer_commits_a_database_file():
    wf = _load("gmp-poller.yml")
    for job in wf["jobs"].values():
        for step in job["steps"]:
            assert "Commit and push" not in step.get("name", "")


def test_watch_requests_workflow_no_longer_commits_a_database_file():
    wf = _load("watch-requests.yml")
    for job in wf["jobs"].values():
        for step in job["steps"]:
            assert "Commit and push" not in step.get("name", "")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_workflows.py -k "secret_names or no_longer_commits" -v`
Expected: `FAIL` — the secret-name sets don't match yet, and the "Commit and push" steps still exist.

- [ ] **Step 3: Edit all three workflow files**

In each of `.github/workflows/sebi-collector.yml`, `.github/workflows/gmp-poller.yml`, `.github/workflows/watch-requests.yml`:

1. Add to the run step's `env:` block:
```yaml
          CLOUDFLARE_ACCOUNT_ID: ${{ secrets.CLOUDFLARE_ACCOUNT_ID }}
          CLOUDFLARE_D1_DATABASE_ID: ${{ secrets.CLOUDFLARE_D1_DATABASE_ID }}
          CLOUDFLARE_API_TOKEN: ${{ secrets.CLOUDFLARE_API_TOKEN }}
```
2. Delete the entire `- name: Commit and push database changes` step (the `if: always()` step with `git config`/`git add data/ipo_watcher.db`/`git commit`/`git push`).

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_workflows.py -v`
Expected: all tests `PASS`.

- [ ] **Step 5: Commit**

```bash
git add .github/workflows/sebi-collector.yml .github/workflows/gmp-poller.yml .github/workflows/watch-requests.yml tests/test_workflows.py
```

---

### Task 5: Untrack `data/ipo_watcher.db`

**Files:**
- Modify: `.gitignore`
- Untrack: `data/ipo_watcher.db`

**Interfaces:**
- Consumes: nothing.
- Produces: nothing — repository hygiene only, no code change, no automated test (there is nothing to assert in Python about git's index state that belongs in the pytest suite).

- [ ] **Step 1: Remove the `.gitignore` exception**

In `.gitignore`, the file currently has:

```
data/*
!data/ipo_watcher.db
```

Remove the `!data/ipo_watcher.db` line entirely, leaving plain `data/*` (which already ignores everything under `data/`, including the db file, once it's untracked).

- [ ] **Step 2: Untrack the file from git's index, keeping it on disk**

```bash
git rm --cached data/ipo_watcher.db
```

- [ ] **Step 3: Verify**

Run: `git status --short data/`
Expected: `data/ipo_watcher.db` no longer appears as tracked/staged for deletion-from-tracking in a way that removes the file from disk — confirm separately with `ls data/ipo_watcher.db` that the real file is still present locally (git rm --cached never touches the working-tree copy).

- [ ] **Step 4: Commit**

```bash
git add .gitignore
```

(The `git rm --cached` from Step 2 is itself already staged — no separate `git add` needed for it.)

---

### Task 6: Docs catch-up

**Files:**
- Modify: `CLAUDE.md`, `README.md`, `JOURNAL.md`

**Interfaces:**
- Consumes: nothing.
- Produces: nothing — documentation only.

- [ ] **Step 1: Update `CLAUDE.md`**

- Add a bullet for `ipo_watcher/d1_connection.py` (near the `db.py` bullet) describing: `D1Connection`/`D1Cursor`/`D1Error`, what subset of the sqlite3 interface it implements, and that it's confirmed live (not guessed) against a real D1 database per the design doc's spike findings.
- Update the `db.py` bullet's opening to note `connect()` now picks `D1Connection` or real `sqlite3` based on the three Cloudflare config vars, with local dev/tests always getting `sqlite3`.
- Update the **Config** paragraph: add `CLOUDFLARE_ACCOUNT_ID`/`CLOUDFLARE_D1_DATABASE_ID`/`CLOUDFLARE_API_TOKEN` to the env var list; replace the "committing `data/ipo_watcher.db` back to the repo so it persists across ephemeral runners" claim (no longer true) with a description of D1 as the persistence layer.
- Add `docs/superpowers/specs/2026-12-13-d1-database-migration-design.md` to the design-history trail list.
- Fix the module count at the top of the module-by-module section (currently stale from before several modules were added) to the correct current count.

- [ ] **Step 2: Update `README.md`**

- In the "Deployment: GitHub Actions" section, remove the claim that workflows "commit+push `data/ipo_watcher.db` back if it changed" and replace with: data now lives in Cloudflare D1, no commit step.
- Add `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_D1_DATABASE_ID`, `CLOUDFLARE_API_TOKEN` to the required-repo-secrets list.
- Add one short paragraph noting the one-time data migration that moved existing history from the committed SQLite file into D1, with a pointer to the design doc.

- [ ] **Step 3: Add a `JOURNAL.md` entry**

Dated the day this task is actually executed, covering: why (git pull friction, bad git hygiene for a binary file), the brainstorming conversation's key turns (Turso vs. D1 vs. blob storage; choosing D1 to stay in one Cloudflare account; the live spike that de-risked the "zero changes to db.py" adapter design before committing to it; the freeze-then-cutover sequencing decision), and the implementation itself. Follow `JOURNAL.md`'s established first-person, no-third-party-attribution voice (`.claude/journal-style.md`).

- [ ] **Step 4: Commit**

```bash
git add CLAUDE.md README.md JOURNAL.md
```

---

### Task 7: One-time data migration (hand-off to the user)

**Files:** none (data migration and Cloudflare/GitHub configuration only).

**Interfaces:**
- Consumes: Tasks 1-4's code (not yet live until secrets are added — `db.connect()` still falls back to `sqlite3` until all three `CLOUDFLARE_*` env vars are non-empty).
- Produces: a real, populated D1 database; three new GitHub repo secrets. Nothing for Task 8 to consume except "it's confirmed working."

> This is a hand-off task, not a coding task — Cloudflare account actions, GitHub secret management, and the real data migration all require the user's own credentials and account access, same as the Worker plan's deployment steps. No tests, no commit.

- [ ] **Step 1: Hand off to the user — dump and clean the existing data**

```bash
sqlite3 data/ipo_watcher.db .dump > /tmp/ipo_watcher_dump.sql
```

Then edit `/tmp/ipo_watcher_dump.sql` to remove (per Cloudflare's D1 import docs):
- The leading `BEGIN TRANSACTION;` and trailing `COMMIT;` lines.
- Any `CREATE TABLE _cf_KV (...) WITHOUT ROWID;` line, if present (a SQLite-internal bookkeeping table, not one of this project's own tables).

- [ ] **Step 2: Hand off to the user — create the real D1 database**

```bash
cd worker
npx wrangler d1 create ipo-watcher
```

Note the printed `database_id`. Confirm with `npx wrangler whoami` that this is created under the same Cloudflare account the Worker and GitHub secrets will reference (the account-mismatch pitfall hit during the design spike — verify this explicitly, don't assume).

- [ ] **Step 3: Hand off to the user — import**

```bash
npx wrangler d1 execute ipo-watcher --remote --file=/tmp/ipo_watcher_dump.sql
```

- [ ] **Step 4: Hand off to the user — verify the import landed correctly**

```bash
npx wrangler d1 execute ipo-watcher --remote --command="SELECT COUNT(*) FROM companies"
npx wrangler d1 execute ipo-watcher --remote --command="SELECT COUNT(*) FROM filings"
npx wrangler d1 execute ipo-watcher --remote --command="SELECT COUNT(*) FROM gmp_snapshots"
```

Compare each count against the equivalent query run locally against `data/ipo_watcher.db` with `sqlite3 data/ipo_watcher.db "SELECT COUNT(*) FROM <table>"` — they must match exactly before proceeding.

- [ ] **Step 5: Hand off to the user — create a scoped API token**

Cloudflare dashboard → My Profile → API Tokens → Create Token → Start from scratch → Account policy → account that owns the new D1 database → permission `D1` → `Edit`. Copy the token value.

- [ ] **Step 6: Hand off to the user — add the three GitHub repo secrets**

In the repo's Settings → Secrets and variables → Actions, add:
- `CLOUDFLARE_ACCOUNT_ID` — the account ID confirmed in Step 2.
- `CLOUDFLARE_D1_DATABASE_ID` — the `database_id` printed in Step 2.
- `CLOUDFLARE_API_TOKEN` — the token value from Step 5.

- [ ] **Step 7: Hand off to the user — verify end-to-end via a manual run**

In the repo's Actions tab, manually trigger `workflow_dispatch` on the GMP poller (still enabled even while its schedule is frozen — `workflow_dispatch: {}` was never touched). Confirm the run succeeds and, via `npx wrangler d1 execute ipo-watcher --remote --command="SELECT * FROM gmp_snapshots ORDER BY id DESC LIMIT 5"`, that it wrote a new row to the real D1 database — not to a fresh empty one, and not falling back to a throwaway local sqlite file.

---

### Task 8: Re-enable the two frozen schedules

**Files:**
- Modify: `.github/workflows/sebi-collector.yml`, `.github/workflows/gmp-poller.yml`
- Test: `tests/test_workflows.py`

**Interfaces:**
- Consumes: Task 7's confirmation that the migration succeeded (this task should not start until that hand-off is done and verified).
- Produces: nothing new — restores the original schedules, reverting Task 3's freeze now that it's safe.

- [ ] **Step 1: Write the failing tests**

Revert `tests/test_workflows.py`'s two tests from Task 3 back to their original form (restore `test_collector_workflow_is_valid_yaml_with_expected_schedule` and `test_poller_workflow_is_valid_yaml_with_expected_schedule`, asserting the real cron values, in place of the two `_is_disabled_during_migration_freeze` tests Task 3 added).

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_workflows.py -k expected_schedule -v`
Expected: `FAIL` — `KeyError: 'schedule'` (still commented out).

- [ ] **Step 3: Uncomment both schedules**

In both `.github/workflows/sebi-collector.yml` and `.github/workflows/gmp-poller.yml`, uncomment the `schedule:` block Task 3 commented out (remove the `#` prefixes and the explanatory comment above them), restoring the original cron values exactly as they were.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_workflows.py -v`
Expected: all tests `PASS`.

- [ ] **Step 5: Run the full suite**

Run: `uv run pytest tests/ -v`
Expected: all tests `PASS`.

- [ ] **Step 6: Commit**

```bash
git add .github/workflows/sebi-collector.yml .github/workflows/gmp-poller.yml tests/test_workflows.py
```
