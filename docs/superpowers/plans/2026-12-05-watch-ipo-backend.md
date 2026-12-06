# Watch IPO (Backend) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build everything on the Python/GitHub Actions side of "Watch IPO" — the DB schema, the two new daily/listing-day email types, watch/unwatch links on the three existing alert types, and the `repository_dispatch`-triggered handler that a Cloudflare Worker (separate plan) will call into.

**Architecture:** Follows this codebase's existing shape exactly — new DB tables record state, `gmp_source.poll_gmp_snapshots` detects the listing-day transition the same way it already detects `opens_today`, `run.py` orchestrates sending, `notifier.py` builds the emails, and a new GitHub Actions workflow (triggered by `repository_dispatch`, not cron) handles watch/unwatch requests the same way the other two workflows handle their own schedules — same `ipo-watcher-db-write` concurrency group, same commit-the-DB-back pattern.

**Tech Stack:** Python 3.12, SQLite (stdlib `sqlite3`), `requests`, `pytest`, GitHub Actions. No new Python dependencies.

**Spec:** `docs/superpowers/specs/2026-12-05-watch-ipo-design.md` — read in full before starting; this plan references it by section rather than repeating its reasoning.

**Companion plan:** `docs/superpowers/plans/2026-12-05-watch-ipo-worker.md` (the Cloudflare Worker) is a separate, independently-deployable plan. Task 8 here defines the exact contract (`repository_dispatch` event shape) the Worker plan must produce — the two can be built in either order, but the Worker is useless without this plan's workflow existing to receive its events, and this plan's watch/unwatch links are dead links without the Worker deployed.

## Global Constraints

- `gmp_snapshots` is an already-deployed table — new columns on it (`listing_price`, `listing_gain_percent`) go through `db._ensure_column`, never a bare `SCHEMA` edit (spec's Constraints section).
- The three new tables (`watched_companies`, `watch_digest_notifications`, `listing_day_notifications`) are brand new — a plain `SCHEMA` addition is safe for these.
- Every new notifier builder follows the existing `_send_email` True/False contract and includes `scoring.DISCLAIMER` wherever a GMP% is shown.
- `watch_digest_notifications`/`listing_day_notifications` are recorded only after a successful send (spec's explicit design call), not unconditionally like the older `gmp_notifications` table.
- All timestamps/dates go through `config.IST` — never naive `datetime.now()`/UTC (existing project-wide rule, `CLAUDE.md`).

## Review Focus

- **A watch-link click for a company that's already listed or past its close date** — must send an explanatory email and never add a `watched_companies` row (spec's confirmed design decision), not silently do nothing and not silently watch it anyway. Covered in Task 8.
- **Two entries for the same company in one GMP-poll API response, both satisfying the listing-day condition** — must produce exactly one listing-day email, not two (the `opens_today` bug class from the earlier application-open-alert feature). Covered in Task 2.
- **A company's `listing_price` arrives on a later poll than `is_listed` first turns true** — the listing-day email must wait for `listing_price`, not fire early with nothing, and must not fire a second time once it has the real number. Covered in Task 2.
- **A failed watch-digest send** — the next day's digest must still go out (dedup is per `digest_date`, not permanent), unlike a failed send leaving the company stuck. Covered in Task 6.
- **`send_application_open_alerts`'s signature changes** (gains a `conn` parameter so it can check watch status) — every existing caller and every existing test of it must be updated, not just the new call site. Covered in Task 6.

---

### Task 1: DB layer — new tables, new columns, new functions

**Files:**
- Modify: `ipo_watcher/db.py` (schema, `init_db`, new functions)
- Test: `tests/test_db.py`

**Interfaces:**
- Consumes: nothing new.
- Produces (used by every later task): `db.add_watch(conn, company_id)`, `db.remove_watch(conn, company_id)`, `db.is_watching(conn, company_id) -> bool`, `db.get_watched_company_ids(conn) -> list[int]`, `db.has_sent_watch_digest_today(conn, company_id, digest_date) -> bool`, `db.record_watch_digest_notification(conn, company_id, digest_date)`, `db.has_notified_listing_day(conn, company_id) -> bool`, `db.record_listing_day_notification(conn, company_id)`. `db.record_gmp_snapshot` gains two new optional kwargs, `listing_price=None, listing_gain_percent=None`.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_db.py`:

```python
def test_add_watch_then_is_watching(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    assert db.is_watching(conn, company_id) is False
    db.add_watch(conn, company_id)
    assert db.is_watching(conn, company_id) is True


def test_add_watch_is_idempotent(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, company_id)
    db.add_watch(conn, company_id)  # must not raise
    count = conn.execute(
        "SELECT COUNT(*) AS n FROM watched_companies WHERE company_id = ?", (company_id,)
    ).fetchone()["n"]
    assert count == 1


def test_remove_watch_then_is_watching_false(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, company_id)
    db.remove_watch(conn, company_id)
    assert db.is_watching(conn, company_id) is False


def test_remove_watch_on_never_watched_company_is_a_no_op(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.remove_watch(conn, company_id)  # must not raise
    assert db.is_watching(conn, company_id) is False


def test_get_watched_company_ids_returns_only_watched(conn):
    watched_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    unwatched_id, _ = db._get_or_create_company(conn, "Gaurik Fashions Limited")
    db.add_watch(conn, watched_id)
    assert db.get_watched_company_ids(conn) == [watched_id]
    assert unwatched_id not in db.get_watched_company_ids(conn)


def test_watch_digest_notification_round_trip(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    assert db.has_sent_watch_digest_today(conn, company_id, "2026-12-05") is False
    db.record_watch_digest_notification(conn, company_id, "2026-12-05")
    assert db.has_sent_watch_digest_today(conn, company_id, "2026-12-05") is True
    assert db.has_sent_watch_digest_today(conn, company_id, "2026-12-06") is False


def test_listing_day_notification_round_trip(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    assert db.has_notified_listing_day(conn, company_id) is False
    db.record_listing_day_notification(conn, company_id)
    assert db.has_notified_listing_day(conn, company_id) is True


def test_record_gmp_snapshot_stores_listing_price_and_gain(conn):
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.record_gmp_snapshot(
        conn, company_id, gmp_pct=18.4, is_listed=True,
        listing_price=145.5, listing_gain_percent=21.3,
    )
    row = conn.execute(
        "SELECT listing_price, listing_gain_percent FROM gmp_snapshots WHERE company_id = ?",
        (company_id,),
    ).fetchone()
    assert row["listing_price"] == 145.5
    assert row["listing_gain_percent"] == 21.3


def test_init_db_adds_listing_columns_to_pre_existing_gmp_snapshots_table():
    # Same migration concern as open_date: gmp_snapshots is already
    # deployed, so CREATE TABLE IF NOT EXISTS alone never adds a column
    # to a real, already-existing copy of it.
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
            open_date   TEXT,
            polled_at   TEXT NOT NULL
        )
    """)
    conn.commit()
    db.init_db(conn)
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(gmp_snapshots)")}
    assert "listing_price" in cols
    assert "listing_gain_percent" in cols
    conn.close()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_db.py -k "watch or listing_day or listing_price" -v`
Expected: `FAIL` — `AttributeError: module 'ipo_watcher.db' has no attribute 'add_watch'` (and similarly for each other new function/column as its test runs).

- [ ] **Step 3: Add the three new tables to `SCHEMA`**

In `ipo_watcher/db.py`, append to the `SCHEMA` string (after the existing `application_open_notifications` table):

```sql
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
```

- [ ] **Step 4: Add the `listing_price`/`listing_gain_percent` migration to `init_db`**

In `ipo_watcher/db.py`'s `init_db`, add two more `_ensure_column` calls alongside the existing `open_date` one:

```python
_ensure_column(conn, "gmp_snapshots", "listing_price", "REAL")
_ensure_column(conn, "gmp_snapshots", "listing_gain_percent", "REAL")
```

- [ ] **Step 5: Implement the new functions**

In `ipo_watcher/db.py`, add (near the other `gmp_notifications`/`application_open_notifications` functions, matching their exact style):

```python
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
```

Update `record_gmp_snapshot`'s signature to `record_gmp_snapshot(conn, company_id, gmp_pct, gmp_rupees=None, close_date=None, is_listed=None, open_date=None, listing_price=None, listing_gain_percent=None)`, adding `listing_price, listing_gain_percent` to the `INSERT`'s column list and values tuple.

- [ ] **Step 6: Run tests to verify they pass**

Run: `uv run pytest tests/test_db.py -v`
Expected: all tests `PASS`.

- [ ] **Step 7: Commit**

```bash
git add ipo_watcher/db.py tests/test_db.py
git commit -m "feat: add watched_companies, watch_digest_notifications, listing_day_notifications"
```

---

### Task 2: `gmp_source.py` — listing data + listing-day detection

**Files:**
- Modify: `ipo_watcher/gmp_source.py` (`GmpRow`, `parse_gmp_listing`, `poll_gmp_snapshots`)
- Test: `tests/test_gmp_source.py`

**Interfaces:**
- Consumes: `db.get_watched_company_ids`, `db.has_notified_listing_day`, `db.record_gmp_snapshot(..., listing_price=, listing_gain_percent=)` from Task 1.
- Produces: `GmpRow.listing_price: float | None`, `GmpRow.listing_gain_percent: float | None`. `poll_gmp_snapshots(conn)`'s result dict gains a `"listed_today"` key — list of `{"company_id": int, "company_name": str, "gmp_pct": float, "listing_price": float, "listing_gain_percent": float | None}` dicts (used by Task 6/7).

- [ ] **Step 1: Write the failing parsing tests**

Add to `tests/test_gmp_source.py` (near the existing `open_date` parsing tests):

```python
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_gmp_source.py -k listing_price_and_gain -v`
Expected: `FAIL` — `AttributeError: 'GmpRow' object has no attribute 'listing_price'`.

- [ ] **Step 3: Add the fields and parsing**

In `ipo_watcher/gmp_source.py`, add to `GmpRow`: `listing_price: float | None = None` and `listing_gain_percent: float | None = None`. Add a helper next to `_parse_close_date`:

```python
def _parse_optional_float(value):
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None
```

In `parse_gmp_listing`'s `rows.append(GmpRow(...))` call, add `listing_price=_parse_optional_float(entry.get("listing_price")), listing_gain_percent=_parse_optional_float(entry.get("listing_gain_percent"))`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_gmp_source.py -k listing_price_and_gain -v`
Expected: all three `PASS`.

- [ ] **Step 5: Write the failing detection tests**

Add to `tests/test_gmp_source.py` (near the existing `opens_today` detection tests):

```python
def test_poll_gmp_snapshots_flags_listed_today_for_watched_company_with_price(conn, monkeypatch):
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
```

Also update every existing exact-dict-equality assertion on `poll_gmp_snapshots`'s result in `tests/test_gmp_source.py` to add `"listed_today": []` to the expected dict (same seven spots the `opens_today` key was added to previously — `grep -n '"opens_today": \[\]' tests/test_gmp_source.py` finds all of them).

- [ ] **Step 6: Run tests to verify they fail**

Run: `uv run pytest tests/test_gmp_source.py -k listed_today -v`
Expected: `FAIL` — `KeyError: 'listed_today'` on the new tests, dict-mismatch `AssertionError`s on the updated ones.

- [ ] **Step 7: Implement the detection**

In `ipo_watcher/gmp_source.py`'s `poll_gmp_snapshots`, after the existing `opens_today_company_ids = set()` line, add:

```python
watched_ids = set(db.get_watched_company_ids(conn))
listed_today = []
listed_today_company_ids = set()
```

Inside the per-row loop, after the existing `opens_today` `if` block and before `db.record_gmp_snapshot(...)`, add:

```python
if (
    company_id in watched_ids
    and row.is_listed
    and row.listing_price is not None
    and company_id not in listed_today_company_ids
    and not db.has_notified_listing_day(conn, company_id)
):
    listed_today.append({
        "company_id": company_id, "company_name": row.company_name,
        "gmp_pct": row.gmp_pct, "listing_price": row.listing_price,
        "listing_gain_percent": row.listing_gain_percent,
    })
    listed_today_company_ids.add(company_id)
```

Update the `db.record_gmp_snapshot(...)` call to also pass `listing_price=row.listing_price, listing_gain_percent=row.listing_gain_percent`. Add `"listed_today": listed_today` to the `result` dict (and to all four early-return `failed: True` dicts, as empty lists, matching `opens_today`'s existing precedent there).

- [ ] **Step 8: Run tests to verify they pass**

Run: `uv run pytest tests/test_gmp_source.py -v`
Expected: all tests `PASS`.

- [ ] **Step 9: Commit**

```bash
git add ipo_watcher/gmp_source.py tests/test_gmp_source.py
git commit -m "feat: detect listing-day for watched companies once a real price is available"
```

---

### Task 3: `watch_links.py` — signed watch/unwatch URLs

**Files:**
- Create: `ipo_watcher/watch_links.py`
- Modify: `ipo_watcher/config.py`, `.env.example`
- Test: `tests/test_watch_links.py`, `tests/test_config.py`

**Interfaces:**
- Consumes: `config.WATCH_LINK_SECRET`, `config.WATCH_WORKER_URL` (both added in this task).
- Produces: `watch_links.build_watch_url(company_id) -> str`, `watch_links.build_unwatch_url(company_id) -> str` (used by Task 4).

- [ ] **Step 1: Write the failing config tests**

Add to `tests/test_config.py`:

```python
def test_watch_link_secret_defaults_to_empty_string(monkeypatch):
    monkeypatch.setenv("WATCH_LINK_SECRET", "")
    import importlib
    importlib.reload(config)
    assert config.WATCH_LINK_SECRET == ""


def test_watch_link_secret_reads_real_value(monkeypatch):
    monkeypatch.setenv("WATCH_LINK_SECRET", "test-secret-value")
    import importlib
    importlib.reload(config)
    assert config.WATCH_LINK_SECRET == "test-secret-value"


def test_watch_worker_url_defaults_to_empty_string(monkeypatch):
    monkeypatch.setenv("WATCH_WORKER_URL", "")
    import importlib
    importlib.reload(config)
    assert config.WATCH_WORKER_URL == ""
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_config.py -k watch -v`
Expected: `FAIL` — `AttributeError: module 'ipo_watcher.config' has no attribute 'WATCH_LINK_SECRET'`.

- [ ] **Step 3: Add the two config values**

In `ipo_watcher/config.py`, add after `GMP_MOVEMENT_THRESHOLD`:

```python
WATCH_LINK_SECRET = _env("WATCH_LINK_SECRET")
WATCH_WORKER_URL = _env("WATCH_WORKER_URL")
```

Add to `.env.example` (after the `GMP_MOVEMENT_THRESHOLD` comment line):

```
# WATCH_LINK_SECRET=  # required for the "Watch IPO" feature; generate once,
#   paste the same value into the Cloudflare Worker's secrets too
# WATCH_WORKER_URL=   # the deployed Worker's base URL, e.g.
#   https://ipo-watcher-watch.<subdomain>.workers.dev
```

- [ ] **Step 4: Run config tests to verify they pass**

Run: `uv run pytest tests/test_config.py -v`
Expected: all tests `PASS`.

- [ ] **Step 5: Write the failing watch_links tests**

Create `tests/test_watch_links.py`:

```python
from ipo_watcher import watch_links


def test_build_watch_url_includes_company_id_and_signature(monkeypatch):
    monkeypatch.setattr(watch_links.config, "WATCH_LINK_SECRET", "test-secret")
    monkeypatch.setattr(watch_links.config, "WATCH_WORKER_URL", "https://example.workers.dev")
    url = watch_links.build_watch_url(42)
    assert url.startswith("https://example.workers.dev/watch?company_id=42&sig=")


def test_build_unwatch_url_uses_unwatch_path(monkeypatch):
    monkeypatch.setattr(watch_links.config, "WATCH_LINK_SECRET", "test-secret")
    monkeypatch.setattr(watch_links.config, "WATCH_WORKER_URL", "https://example.workers.dev")
    url = watch_links.build_unwatch_url(42)
    assert url.startswith("https://example.workers.dev/unwatch?company_id=42&sig=")


def test_watch_and_unwatch_signatures_differ_for_the_same_company(monkeypatch):
    monkeypatch.setattr(watch_links.config, "WATCH_LINK_SECRET", "test-secret")
    monkeypatch.setattr(watch_links.config, "WATCH_WORKER_URL", "https://example.workers.dev")
    watch_sig = watch_links.build_watch_url(42).split("sig=")[1]
    unwatch_sig = watch_links.build_unwatch_url(42).split("sig=")[1]
    assert watch_sig != unwatch_sig


def test_different_secrets_produce_different_signatures(monkeypatch):
    monkeypatch.setattr(watch_links.config, "WATCH_WORKER_URL", "https://example.workers.dev")
    monkeypatch.setattr(watch_links.config, "WATCH_LINK_SECRET", "secret-a")
    sig_a = watch_links.build_watch_url(42).split("sig=")[1]
    monkeypatch.setattr(watch_links.config, "WATCH_LINK_SECRET", "secret-b")
    sig_b = watch_links.build_watch_url(42).split("sig=")[1]
    assert sig_a != sig_b
```

- [ ] **Step 6: Run tests to verify they fail**

Run: `uv run pytest tests/test_watch_links.py -v`
Expected: `FAIL` — `ModuleNotFoundError: No module named 'ipo_watcher.watch_links'`.

- [ ] **Step 7: Implement `watch_links.build_watch_url(company_id: int) -> str` and `build_unwatch_url(company_id: int) -> str` in `ipo_watcher/watch_links.py`**

```python
import hashlib
import hmac

from . import config


def _build_url(action, company_id):
    message = f"{action}:{company_id}".encode()
    sig = hmac.new(config.WATCH_LINK_SECRET.encode(), message, hashlib.sha256).hexdigest()[:16]
    return f"{config.WATCH_WORKER_URL}/{action}?company_id={company_id}&sig={sig}"


def build_watch_url(company_id):
    return _build_url("watch", company_id)


def build_unwatch_url(company_id):
    return _build_url("unwatch", company_id)
```

- [ ] **Step 8: Run tests to verify they pass**

Run: `uv run pytest tests/test_watch_links.py -v`
Expected: all tests `PASS`.

- [ ] **Step 9: Commit**

```bash
git add ipo_watcher/config.py ipo_watcher/watch_links.py .env.example tests/test_config.py tests/test_watch_links.py
git commit -m "feat: add signed watch/unwatch URL builder and its config values"
```

---

### Task 4: Watch/unwatch links on the three existing email builders

**Files:**
- Modify: `ipo_watcher/notifier.py` (`build_email_body/html`, `build_gmp_update_body/html`, `build_application_open_body/html`)
- Test: `tests/test_notifier.py`

**Interfaces:**
- Consumes: nothing new (the link itself is passed in as plain strings on each row — this task does not call `watch_links.py` or the DB directly, per the spec's "notifier.py has no DB access and shouldn't need one").
- Produces: each of the three existing row shapes gains two new optional keys a caller may set: `"watch_link_url"` (str) and `"watch_link_text"` (str, e.g. `"Watch this IPO"` or `"Stop watching"`). When absent, nothing is rendered — existing callers/tests that don't set these keys must keep passing unchanged.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_notifier.py` (one pair per existing builder — filing alert, GMP update, application-open):

```python
def test_build_email_body_includes_watch_link_when_present():
    rows = [dict(ROWS[0], watch_link_url="https://w.dev/watch?company_id=1&sig=abc", watch_link_text="Watch this IPO")]
    body = notifier.build_email_body(rows)
    assert "Watch this IPO: https://w.dev/watch?company_id=1&sig=abc" in body


def test_build_email_body_omits_watch_link_when_absent():
    body = notifier.build_email_body(ROWS)
    assert "Watch this IPO" not in body


def test_build_email_html_includes_watch_link_when_present():
    rows = [dict(ROWS[0], watch_link_url="https://w.dev/watch?company_id=1&sig=abc", watch_link_text="Watch this IPO")]
    html_body = notifier.build_email_html(rows)
    assert 'href="https://w.dev/watch?company_id=1&amp;sig=abc"' in html_body
    assert "Watch this IPO" in html_body


def test_build_gmp_update_body_includes_watch_link_when_present():
    rows = [dict(GMP_UPDATE_ROWS[0], watch_link_url="https://w.dev/unwatch?company_id=1&sig=abc", watch_link_text="Stop watching")]
    body = notifier.build_gmp_update_body(rows)
    assert "Stop watching: https://w.dev/unwatch?company_id=1&sig=abc" in body


def test_build_gmp_update_html_includes_watch_link_when_present():
    rows = [dict(GMP_UPDATE_ROWS[0], watch_link_url="https://w.dev/unwatch?company_id=1&sig=abc", watch_link_text="Stop watching")]
    html_body = notifier.build_gmp_update_html(rows)
    assert 'href="https://w.dev/unwatch?company_id=1&amp;sig=abc"' in html_body


def test_build_application_open_body_includes_watch_link_when_present():
    rows = [dict(APPLICATION_OPEN_ROWS[0], watch_link_url="https://w.dev/watch?company_id=1&sig=abc", watch_link_text="Watch this IPO")]
    body = notifier.build_application_open_body(rows)
    assert "Watch this IPO: https://w.dev/watch?company_id=1&sig=abc" in body


def test_build_application_open_html_includes_watch_link_when_present():
    rows = [dict(APPLICATION_OPEN_ROWS[0], watch_link_url="https://w.dev/watch?company_id=1&sig=abc", watch_link_text="Watch this IPO")]
    html_body = notifier.build_application_open_html(rows)
    assert 'href="https://w.dev/watch?company_id=1&amp;sig=abc"' in html_body
```

`ROWS`, `GMP_UPDATE_ROWS`, and `APPLICATION_OPEN_ROWS` are plain lists of
dicts in this file, so `dict(ROWS[0], watch_link_url=..., watch_link_text=...)`
is valid as written above — no row-type adjustment needed.

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_notifier.py -k watch_link -v`
Expected: `FAIL` — each "includes" test fails with the link text/URL missing from the output (the "omits" test should already `PASS`, since the key simply isn't read yet).

- [ ] **Step 3: Add the watch-link fragment to all three builders**

In `ipo_watcher/notifier.py`, add a small shared helper near the top (after `_HTML_WRAPPER`):

```python
def _watch_link_text_fragment(r):
    url = r.get("watch_link_url")
    if not url:
        return ""
    return f"\n{r['watch_link_text']}: {url}"


def _watch_link_html_fragment(r):
    url = r.get("watch_link_url")
    if not url:
        return ""
    return f'<div style="font-size:13px;margin-top:8px;"><a href="{html.escape(url)}" style="color:#2563eb;text-decoration:none;">{html.escape(r["watch_link_text"])}</a></div>'
```

In `build_email_body`, `build_gmp_update_body`, `build_application_open_body`: append `_watch_link_text_fragment(r)` to each row's accumulated lines (e.g. `lines.append(_watch_link_text_fragment(r))` right before the row's trailing blank-line append — a step that produces `""` when absent is harmless joined into `"\n".join(lines)`).

In `build_email_html`, `build_gmp_update_html`, `build_application_open_html`: insert `{_watch_link_html_fragment(r)}` into each row's f-string card, immediately before the card's closing `</div>`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_notifier.py -v`
Expected: all tests `PASS`.

- [ ] **Step 5: Commit**

```bash
git add ipo_watcher/notifier.py tests/test_notifier.py
git commit -m "feat: add watch/unwatch links to the three existing alert emails"
```

---

### Task 5: New notifier builders — listing-day, watch digest, watch-rejected

**Files:**
- Modify: `ipo_watcher/notifier.py`
- Test: `tests/test_notifier.py`

**Interfaces:**
- Consumes: `scoring.DISCLAIMER` (existing).
- Produces: `notifier.send_listing_day_alert(rows) -> bool` (each row: `company_name`, `gmp_pct`, `listing_price`, `listing_gain_percent`), `notifier.send_watch_digest_email(rows) -> bool` (each row: `company_name`, `gmp_pct`, `close_date`, `prediction_text`), `notifier.send_watch_rejected_email(company_name, reason) -> bool`. All three used by Task 6.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_notifier.py`:

```python
LISTING_DAY_ROWS = [
    {"company_name": "Acme Robotics Ltd", "gmp_pct": 18.4, "listing_price": 145.5, "listing_gain_percent": 21.3},
    {"company_name": "Gaurik Fashions Limited", "gmp_pct": 9.0, "listing_price": 50.0, "listing_gain_percent": None},
]


def test_build_listing_day_subject():
    assert notifier.build_listing_day_subject(LISTING_DAY_ROWS) == "IPO Watcher: 2 IPOs listed today"
    assert notifier.build_listing_day_subject(LISTING_DAY_ROWS[:1]) == "IPO Watcher: 1 IPO listed today"


def test_build_listing_day_body_shows_price_and_gain():
    body = notifier.build_listing_day_body(LISTING_DAY_ROWS)
    assert "Acme Robotics Ltd listed today at 145.5 (+21.3%)" in body


def test_build_listing_day_body_falls_back_when_gain_missing():
    body = notifier.build_listing_day_body(LISTING_DAY_ROWS)
    assert "Gaurik Fashions Limited listed today at 50.0 (gain % not yet available)" in body


def test_send_listing_day_alert_returns_true_and_sends_nothing_when_no_rows():
    with patch("ipo_watcher.notifier.requests.post") as mock_post:
        ok = notifier.send_listing_day_alert([])
    assert ok is True
    mock_post.assert_not_called()


WATCH_DIGEST_ROWS = [
    {"company_name": "Acme Robotics Ltd", "gmp_pct": 18.4, "close_date": "2026-12-10", "prediction_text": "GMP-based estimate (not a listing-price prediction): +18.9%\n..."},
]


def test_build_watch_digest_subject():
    assert notifier.build_watch_digest_subject(WATCH_DIGEST_ROWS) == "IPO Watcher: daily watch update for 1 IPO"


def test_build_watch_digest_body_shows_close_date_and_prediction():
    body = notifier.build_watch_digest_body(WATCH_DIGEST_ROWS)
    assert "Acme Robotics Ltd" in body
    assert "2026-12-10" in body
    assert "GMP-based estimate (not a listing-price prediction): +18.9%" in body


def test_send_watch_digest_email_returns_true_and_sends_nothing_when_no_rows():
    with patch("ipo_watcher.notifier.requests.post") as mock_post:
        ok = notifier.send_watch_digest_email([])
    assert ok is True
    mock_post.assert_not_called()


def test_build_watch_rejected_subject_and_body():
    assert notifier.build_watch_rejected_subject("Acme Robotics Ltd") == "IPO Watcher: can't watch Acme Robotics Ltd"
    body = notifier.build_watch_rejected_body("Acme Robotics Ltd", "it's already listed")
    assert body == "Acme Robotics Ltd can't be watched: it's already listed.\n"


def test_send_watch_rejected_email_posts_to_resend(monkeypatch):
    monkeypatch.setattr(notifier.config, "RESEND_API_KEY", "re_test_key", raising=False)
    monkeypatch.setattr(notifier.config, "ALERT_FROM", "onboarding@resend.dev")
    monkeypatch.setattr(notifier.config, "ALERT_TO", "me@example.com")
    fake_response = MagicMock()
    fake_response.raise_for_status = MagicMock()
    with patch("ipo_watcher.notifier.requests.post", return_value=fake_response) as mock_post:
        ok = notifier.send_watch_rejected_email("Acme Robotics Ltd", "it's already listed")
    assert ok is True
    mock_post.assert_called_once()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_notifier.py -k "listing_day or watch_digest or watch_rejected" -v`
Expected: `FAIL` — `AttributeError: module 'ipo_watcher.notifier' has no attribute 'build_listing_day_subject'` (and similarly for each).

- [ ] **Step 3: Implement the three builder trios in `ipo_watcher/notifier.py`**

```python
def build_listing_day_subject(rows):
    count = len(rows)
    noun = "IPO" if count == 1 else "IPOs"
    return f"IPO Watcher: {count} {noun} listed today"


def _listing_day_fragment(r):
    gain = r["listing_gain_percent"]
    gain_text = f" (+{gain:.1f}%)" if gain is not None and gain >= 0 else (f" ({gain:.1f}%)" if gain is not None else " (gain % not yet available)")
    return f"{r['company_name']} listed today at {r['listing_price']:.1f}{gain_text}"


def build_listing_day_body(rows):
    lines = [_listing_day_fragment(r) for r in rows]
    lines.append("")
    lines.append(scoring.DISCLAIMER)
    return "\n".join(lines).strip() + "\n"


def build_listing_day_html(rows):
    cards = [f"""
      <div style="border-bottom:1px solid #e5e7eb;padding:16px 0;">
        <div style="font-size:16px;font-weight:600;color:#111827;margin:0 0 4px;">{html.escape(r['company_name'])}</div>
        <div style="font-size:14px;color:#374151;">{html.escape(_listing_day_fragment(r))}</div>
      </div>""" for r in rows]
    cards.append(f"""
      <div style="font-size:12px;color:#9ca3af;padding-top:12px;">{html.escape(scoring.DISCLAIMER)}</div>""")
    count = len(rows)
    subtitle = f"{count} IPO{'' if count == 1 else 's'} listed today"
    return _HTML_WRAPPER.format(subtitle=subtitle, cards="".join(cards))


def send_listing_day_alert(rows):
    if not rows:
        return True
    return _send_email(build_listing_day_subject(rows), build_listing_day_body(rows), build_listing_day_html(rows))


def build_watch_digest_subject(rows):
    count = len(rows)
    noun = "IPO" if count == 1 else "IPOs"
    return f"IPO Watcher: daily watch update for {count} {noun}"


def build_watch_digest_body(rows):
    lines = []
    for r in rows:
        lines.append(f"{r['company_name']}: closes {r['close_date']}")
        lines.append(r["prediction_text"])
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def build_watch_digest_html(rows):
    cards = [f"""
      <div style="border-bottom:1px solid #e5e7eb;padding:16px 0;">
        <div style="font-size:16px;font-weight:600;color:#111827;margin:0 0 4px;">{html.escape(r['company_name'])}</div>
        <div style="font-size:14px;color:#374151;">Closes {html.escape(r['close_date'])}</div>
        <div style="font-size:14px;color:#047857;margin-top:8px;white-space:pre-line;">{html.escape(r['prediction_text'])}</div>
      </div>""" for r in rows]
    count = len(rows)
    subtitle = f"Daily watch update for {count} IPO{'' if count == 1 else 's'}"
    return _HTML_WRAPPER.format(subtitle=subtitle, cards="".join(cards))


def send_watch_digest_email(rows):
    if not rows:
        return True
    return _send_email(build_watch_digest_subject(rows), build_watch_digest_body(rows), build_watch_digest_html(rows))


def build_watch_rejected_subject(company_name):
    return f"IPO Watcher: can't watch {company_name}"


def build_watch_rejected_body(company_name, reason):
    return f"{company_name} can't be watched: {reason}.\n"


def build_watch_rejected_html(company_name, reason):
    return _HTML_WRAPPER.format(
        subtitle="Watch request couldn't be completed",
        cards=f"""
      <div style="padding:16px 0;">
        <div style="font-size:16px;font-weight:600;color:#111827;">{html.escape(company_name)}</div>
        <div style="font-size:14px;color:#374151;margin-top:4px;">can't be watched: {html.escape(reason)}.</div>
      </div>""",
    )


def send_watch_rejected_email(company_name, reason):
    return _send_email(
        build_watch_rejected_subject(company_name),
        build_watch_rejected_body(company_name, reason),
        build_watch_rejected_html(company_name, reason),
    )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_notifier.py -v`
Expected: all tests `PASS`.

- [ ] **Step 5: Commit**

```bash
git add ipo_watcher/notifier.py tests/test_notifier.py
git commit -m "feat: add listing-day, watch-digest, and watch-rejected email builders"
```

---

### Task 6: `run.py` — wrappers, digest logic, and watch-link wiring

**Files:**
- Modify: `ipo_watcher/run.py` (`send_pending_alert`, `send_gmp_update_alerts`, `send_application_open_alerts`, three new functions)
- Test: `tests/test_run.py`

**Interfaces:**
- Consumes: `db.is_watching`, `db.get_watched_company_ids`, `db.has_sent_watch_digest_today`, `db.record_watch_digest_notification` (Task 1); `watch_links.build_watch_url`, `watch_links.build_unwatch_url` (Task 3); `notifier.send_listing_day_alert`, `notifier.send_watch_digest_email`, `notifier.send_watch_rejected_email` (Task 5).
- Produces: `run.send_listing_day_alerts(rows) -> bool`, `run.send_watch_rejected(company_name, reason) -> bool`, `run.send_watch_digest(conn) -> bool`. **Breaking change**: `run.send_application_open_alerts`'s signature becomes `send_application_open_alerts(conn, rows)` (was `(rows)`) — used by Task 7's `gmp_source.main()` update.

- [ ] **Step 1: Write the failing tests for the three new/changed functions**

Add to `tests/test_run.py`:

```python
def test_send_listing_day_alerts_forwards_to_notifier_and_returns_true():
    rows = [{"company_name": "Acme Robotics Ltd", "gmp_pct": 18.4, "listing_price": 145.5, "listing_gain_percent": 21.3}]
    with patch("ipo_watcher.run.notifier.send_listing_day_alert", return_value=True) as mock_send:
        ok = run.send_listing_day_alerts(rows)
    mock_send.assert_called_once_with(rows)
    assert ok is True


def test_send_watch_rejected_forwards_to_notifier_and_returns_true():
    with patch("ipo_watcher.run.notifier.send_watch_rejected_email", return_value=True) as mock_send:
        ok = run.send_watch_rejected("Acme Robotics Ltd", "it's already listed")
    mock_send.assert_called_once_with("Acme Robotics Ltd", "it's already listed")
    assert ok is True


def test_send_application_open_alerts_attaches_watch_link_when_not_watching(tmp_path):
    conn = db.connect(str(tmp_path / "app_open_watch.db"))
    db.init_db(conn)
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    rows = [{"company_id": company_id, "company_name": "Acme Robotics Ltd", "gmp_pct": 18.4, "open_date": "2026-12-05"}]
    with patch("ipo_watcher.run.notifier.send_application_open_alert", return_value=True) as mock_send:
        run.send_application_open_alerts(conn, rows)
    sent_rows = mock_send.call_args[0][0]
    assert sent_rows[0]["watch_link_text"] == "Watch this IPO"
    assert "/watch?company_id=" in sent_rows[0]["watch_link_url"]
    conn.close()


def test_send_application_open_alerts_attaches_unwatch_link_when_already_watching(tmp_path):
    conn = db.connect(str(tmp_path / "app_open_unwatch.db"))
    db.init_db(conn)
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, company_id)
    rows = [{"company_id": company_id, "company_name": "Acme Robotics Ltd", "gmp_pct": 18.4, "open_date": "2026-12-05"}]
    with patch("ipo_watcher.run.notifier.send_application_open_alert", return_value=True) as mock_send:
        run.send_application_open_alerts(conn, rows)
    sent_rows = mock_send.call_args[0][0]
    assert sent_rows[0]["watch_link_text"] == "Stop watching"
    assert "/unwatch?company_id=" in sent_rows[0]["watch_link_url"]
    conn.close()


def test_send_watch_digest_sends_for_each_watched_unlisted_company(tmp_path):
    conn = db.connect(str(tmp_path / "digest1.db"))
    db.init_db(conn)
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, company_id)
    db.record_gmp_snapshot(conn, company_id, gmp_pct=18.4, close_date="2026-12-10")
    with patch("ipo_watcher.run.notifier.send_watch_digest_email", return_value=True) as mock_send:
        ok = run.send_watch_digest(conn)
    mock_send.assert_called_once()
    rows = mock_send.call_args[0][0]
    assert rows[0]["company_name"] == "Acme Robotics Ltd"
    assert db.has_sent_watch_digest_today(conn, company_id, datetime.datetime.now(config.IST).date().isoformat()) is True
    conn.close()


def test_send_watch_digest_skips_company_with_no_gmp_data_yet(tmp_path):
    conn = db.connect(str(tmp_path / "digest2.db"))
    db.init_db(conn)
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, company_id)
    with patch("ipo_watcher.run.notifier.send_watch_digest_email", return_value=True) as mock_send:
        run.send_watch_digest(conn)
    mock_send.assert_not_called()
    conn.close()


def test_send_watch_digest_skips_once_listed(tmp_path):
    conn = db.connect(str(tmp_path / "digest3.db"))
    db.init_db(conn)
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, company_id)
    db.record_gmp_snapshot(conn, company_id, gmp_pct=18.4, is_listed=True)
    with patch("ipo_watcher.run.notifier.send_watch_digest_email", return_value=True) as mock_send:
        run.send_watch_digest(conn)
    mock_send.assert_not_called()
    conn.close()


def test_send_watch_digest_does_not_record_when_send_fails(tmp_path):
    conn = db.connect(str(tmp_path / "digest4.db"))
    db.init_db(conn)
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, company_id)
    db.record_gmp_snapshot(conn, company_id, gmp_pct=18.4, close_date="2026-12-10")
    with patch("ipo_watcher.run.notifier.send_watch_digest_email", return_value=False):
        ok = run.send_watch_digest(conn)
    assert ok is False
    assert db.has_sent_watch_digest_today(conn, company_id, datetime.datetime.now(config.IST).date().isoformat()) is False
    conn.close()


def test_send_watch_digest_does_not_resend_same_day(tmp_path):
    conn = db.connect(str(tmp_path / "digest5.db"))
    db.init_db(conn)
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, company_id)
    db.record_gmp_snapshot(conn, company_id, gmp_pct=18.4, close_date="2026-12-10")
    today = datetime.datetime.now(config.IST).date().isoformat()
    db.record_watch_digest_notification(conn, company_id, today)
    with patch("ipo_watcher.run.notifier.send_watch_digest_email", return_value=True) as mock_send:
        run.send_watch_digest(conn)
    mock_send.assert_not_called()
    conn.close()
```

No existing `test_send_pending_alert_*`/`test_send_gmp_update_alerts_*` test asserts a full-row dict equality (confirmed: all check individual keys like `row["company_name"] == ...`), so none need changes for the two new keys this task adds.

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_run.py -k "listing_day or watch_rejected or watch_digest or attaches" -v`
Expected: `FAIL` — `AttributeError`/`TypeError` for each new/changed function.

- [ ] **Step 3: Implement the two thin wrappers**

In `ipo_watcher/run.py`, near `send_application_open_alerts`:

```python
def send_listing_day_alerts(rows):
    return notifier.send_listing_day_alert(rows)


def send_watch_rejected(company_name, reason):
    return notifier.send_watch_rejected_email(company_name, reason)
```

- [ ] **Step 4: Update `send_application_open_alerts` to attach watch links and take `conn`**

Replace `send_application_open_alerts(rows)` with:

```python
def send_application_open_alerts(conn, rows):
    for row in rows:
        if db.is_watching(conn, row["company_id"]):
            row["watch_link_text"] = "Stop watching"
            row["watch_link_url"] = watch_links.build_unwatch_url(row["company_id"])
        else:
            row["watch_link_text"] = "Watch this IPO"
            row["watch_link_url"] = watch_links.build_watch_url(row["company_id"])
    return notifier.send_application_open_alert(rows)
```

Add `watch_links` to `run.py`'s existing `from . import config, db, sebi_source, downloader, notifier, scoring` import line.

- [ ] **Step 5: Implement `send_watch_digest(conn) -> bool` in `ipo_watcher/run.py`**

```python
def send_watch_digest(conn):
    today = datetime.datetime.now(config.IST).date().isoformat()
    rows = []
    for company_id in db.get_watched_company_ids(conn):
        is_listed = db.get_latest_is_listed(conn, company_id)
        close_date = db.get_latest_close_date(conn, company_id)
        if is_listed or (close_date is not None and close_date < today):
            continue
        if db.has_sent_watch_digest_today(conn, company_id, today):
            continue
        gmp_pct = db.get_latest_gmp_pct(conn, company_id)
        if gmp_pct is None:
            continue
        company_row = conn.execute("SELECT name FROM companies WHERE id = ?", (company_id,)).fetchone()
        rows.append({
            "company_id": company_id,
            "company_name": company_row["name"],
            "gmp_pct": gmp_pct,
            "close_date": close_date,
            "prediction_text": scoring.format_prediction(scoring.predict_listing_gain(gmp_pct)),
        })
    if not rows:
        return True
    if notifier.send_watch_digest_email(rows):
        for r in rows:
            db.record_watch_digest_notification(conn, r["company_id"], today)
        return True
    return False
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `uv run pytest tests/test_run.py -v`
Expected: all tests `PASS`.

- [ ] **Step 7: Commit**

```bash
git add ipo_watcher/run.py tests/test_run.py
git commit -m "feat: add watch-digest sending and attach watch/unwatch links to application-open alerts"
```

---

### Task 7: Wire watch links into the filing alert and GMP-update alert

**Files:**
- Modify: `ipo_watcher/run.py` (`send_pending_alert`, `send_gmp_update_alerts`)
- Test: `tests/test_run.py`

**Interfaces:**
- Consumes: Task 3's `watch_links`, Task 1's `db.is_watching`.
- Produces: no new public symbols — this task only changes the two existing functions' row-building logic.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_run.py`:

```python
def test_send_pending_alert_attaches_watch_link_for_new_filing(tmp_path):
    conn = db.connect(str(tmp_path / "filing_watch.db"))
    db.init_db(conn)
    db.upsert_filing(
        conn, company_name="New Co", filing_type="DRHP", filing_date="2026-12-05",
        document_url="https://x/1.pdf", source_page_url="https://x/1.html",
    )
    with patch("ipo_watcher.run.notifier.send_alert", return_value=True) as mock_send:
        run.send_pending_alert(conn)
    sent_rows = mock_send.call_args[0][0]
    assert sent_rows[0]["watch_link_text"] == "Watch this IPO"
    assert "/watch?company_id=" in sent_rows[0]["watch_link_url"]
    conn.close()


def test_send_gmp_update_alerts_attaches_unwatch_link_when_watching(tmp_path):
    conn = db.connect(str(tmp_path / "gmp_update_watch.db"))
    db.init_db(conn)
    company_id = _seed_company_with_history(conn, "Acme Robotics Ltd", last_notified_pct=10.0, latest_gmp_pct=16.0)
    db.add_watch(conn, company_id)
    with patch("ipo_watcher.run.notifier.send_gmp_update_alert", return_value=True) as mock_send:
        run.send_gmp_update_alerts(conn)
    rows = mock_send.call_args[0][0]
    assert rows[0]["watch_link_text"] == "Stop watching"
    conn.close()
```

(`_seed_company_with_history` is this file's existing helper for GMP-update tests — reuse it as-is.)

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_run.py -k "attaches_watch_link_for_new_filing or attaches_unwatch_link_when_watching" -v`
Expected: `FAIL` — `KeyError: 'watch_link_text'`.

- [ ] **Step 3: Attach the link in `send_pending_alert`**

In `send_pending_alert`'s per-row loop (where `row["gmp_prediction"]` is set), add:

```python
if db.is_watching(conn, row["company_id"]):
    row["watch_link_text"] = "Stop watching"
    row["watch_link_url"] = watch_links.build_unwatch_url(row["company_id"])
else:
    row["watch_link_text"] = "Watch this IPO"
    row["watch_link_url"] = watch_links.build_watch_url(row["company_id"])
```

- [ ] **Step 4: Attach the link in `send_gmp_update_alerts`**

In `send_gmp_update_alerts`'s per-company loop, where the `rows.append({...})` dict is built, add the same two keys (`watch_link_text`/`watch_link_url`), using the same `db.is_watching(conn, company_id)` check.

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest tests/test_run.py -v`
Expected: all tests `PASS`.

- [ ] **Step 6: Commit**

```bash
git add ipo_watcher/run.py tests/test_run.py
git commit -m "feat: attach watch/unwatch links to the filing alert and GMP-update alert"
```

---

### Task 8: `gmp_source.main()` wiring for `listed_today`/`send_watch_digest`

**Files:**
- Modify: `ipo_watcher/gmp_source.py` (`main`)
- Test: `tests/test_gmp_source.py`

**Interfaces:**
- Consumes: `poll_gmp_snapshots`'s `"listed_today"` key (Task 2), `run.send_listing_day_alerts`, `run.send_watch_digest`, `run.send_application_open_alerts(conn, rows)`'s new signature (Task 6).
- Produces: nothing new — this task only wires `main()`'s call sequence.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_gmp_source.py` (near the existing `opens_today`-related `main()` tests):

```python
def test_main_calls_send_application_open_alerts_with_conn(tmp_path, monkeypatch):
    monkeypatch.setattr(gmp_source.config, "DB_PATH", str(tmp_path / "main_conn.db"))
    poll_result = {
        "matched": 1, "unmatched": 0, "skipped_errors": 0, "failed": False,
        "opens_today": [{"company_id": 1, "company_name": "Acme Robotics Ltd", "gmp_pct": 18.4, "open_date": "2026-12-05"}],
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_gmp_source.py -k "send_application_open_alerts_with_conn or listing_day_alert_and_records or calls_send_watch_digest" -v`
Expected: `FAIL` — `TypeError` (old call signature) on the first, `AssertionError`/`AttributeError` on the other two (`send_watch_digest` doesn't exist as a mockable attribute yet in `main()`'s call graph).

- [ ] **Step 3: Update `gmp_source.main()`**

In `ipo_watcher/gmp_source.py`'s `main()`, change `_run.send_application_open_alerts(opens_today)` to `_run.send_application_open_alerts(conn, opens_today)`. After that block and before the existing `if not _run.send_gmp_update_alerts(conn): ok = False` line, add:

```python
listed_today = poll_result.get("listed_today") or []
if listed_today:
    if _run.send_listing_day_alerts(listed_today):
        for row in listed_today:
            db.record_listing_day_notification(conn, row["company_id"])
    else:
        ok = False
```

After the existing `send_gmp_update_alerts` call, add:

```python
if not _run.send_watch_digest(conn):
    ok = False
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_gmp_source.py -v`
Expected: all tests `PASS`.

- [ ] **Step 5: Commit**

```bash
git add ipo_watcher/gmp_source.py tests/test_gmp_source.py
git commit -m "feat: wire listing-day alerts and watch digest into gmp_source.main()"
```

---

### Task 9: `watch_handler.py` + `watch-requests.yml` workflow

**Files:**
- Create: `ipo_watcher/watch_handler.py`, `.github/workflows/watch-requests.yml`
- Test: `tests/test_watch_handler.py`, `tests/test_workflows.py`

**Interfaces:**
- Consumes: `db.add_watch`, `db.remove_watch`, `db.get_latest_is_listed`, `db.get_latest_close_date` (Task 1); `run.send_watch_rejected` (Task 6).
- Produces: `watch_handler.main(event_type: str, company_id: int) -> None` — the entrypoint the new workflow's `uv run` step calls. This is also the exact contract the companion Worker plan's `repository_dispatch` payload must match (`event_type` ∈ `{"watch-ipo", "unwatch-ipo"}`, `client_payload.company_id` an integer).

- [ ] **Step 1: Write the failing handler tests**

Create `tests/test_watch_handler.py`:

```python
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_watch_handler.py -v`
Expected: `FAIL` — `ModuleNotFoundError: No module named 'ipo_watcher.watch_handler'`.

- [ ] **Step 3: Implement `watch_handler.main(event_type: str, company_id: int) -> None` in `ipo_watcher/watch_handler.py`**

```python
import datetime

from . import config, db, run as _run


def main(event_type, company_id):
    conn = db.connect(config.DB_PATH)
    db.init_db(conn)
    try:
        if event_type == "watch-ipo":
            today = datetime.datetime.now(config.IST).date().isoformat()
            is_listed = db.get_latest_is_listed(conn, company_id)
            close_date = db.get_latest_close_date(conn, company_id)
            if is_listed or (close_date is not None and close_date < today):
                company_row = conn.execute(
                    "SELECT name FROM companies WHERE id = ?", (company_id,)
                ).fetchone()
                reason = "it's already listed" if is_listed else f"its application window closed on {close_date}"
                _run.send_watch_rejected(company_row["name"], reason)
            else:
                db.add_watch(conn, company_id)
        elif event_type == "unwatch-ipo":
            db.remove_watch(conn, company_id)
    finally:
        conn.close()


if __name__ == "__main__":
    import sys
    main(sys.argv[1], int(sys.argv[2]))
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_watch_handler.py -v`
Expected: all tests `PASS`.

- [ ] **Step 5: Write the failing workflow tests**

Add to `tests/test_workflows.py`:

```python
def test_watch_requests_workflow_triggers_on_repository_dispatch():
    wf = _load("watch-requests.yml")
    assert set(wf["on"]["repository_dispatch"]["types"]) == {"watch-ipo", "unwatch-ipo"}


def test_watch_requests_workflow_shares_db_write_concurrency_group():
    wf = _load("watch-requests.yml")
    assert wf["concurrency"]["group"] == "ipo-watcher-db-write"
    assert wf["concurrency"]["queue"] == "max"
    assert wf["concurrency"]["cancel-in-progress"] is False


def test_watch_requests_workflow_runs_watch_handler_with_event_args():
    wf = _load("watch-requests.yml")
    step = _find_step(wf, lambda s: "ipo_watcher.watch_handler" in s.get("run", ""))
    assert "github.event.action" in step["run"]
    assert "github.event.client_payload.company_id" in step["run"]


def test_watch_requests_workflow_commits_database_even_after_a_prior_step_fails():
    wf = _load("watch-requests.yml")
    step = _find_step(wf, lambda s: "Commit and push" in s.get("name", ""))
    assert step.get("if") == "always()"
```

- [ ] **Step 6: Run tests to verify they fail**

Run: `uv run pytest tests/test_workflows.py -k watch_requests -v`
Expected: `FAIL` — `FileNotFoundError` (the workflow file doesn't exist yet).

- [ ] **Step 7: Create `.github/workflows/watch-requests.yml`**

```yaml
name: Watch requests

"on":
  repository_dispatch:
    types: [watch-ipo, unwatch-ipo]

concurrency:
  group: ipo-watcher-db-write
  queue: max
  cancel-in-progress: false

permissions:
  contents: write

jobs:
  handle:
    runs-on: ubuntu-latest
    steps:
      - name: Checkout repository
        uses: actions/checkout@v4
        with:
          ref: main

      - name: Install uv
        uses: astral-sh/setup-uv@v3

      - name: Install dependencies
        run: uv sync --no-dev

      - name: Run the watch handler
        run: uv run --no-dev python -m ipo_watcher.watch_handler "${{ github.event.action }}" "${{ github.event.client_payload.company_id }}"
        env:
          RESEND_API_KEY: ${{ secrets.RESEND_API_KEY }}
          ALERT_FROM: ${{ secrets.ALERT_FROM }}
          ALERT_TO: ${{ secrets.ALERT_TO }}

      - name: Show run log
        if: always()
        run: cat logs/ipo_watcher.log || true

      - name: Commit and push database changes
        if: always()
        run: |
          git config user.name "github-actions[bot]"
          git config user.email "github-actions[bot]@users.noreply.github.com"
          git add data/ipo_watcher.db
          git diff --cached --quiet || git commit -m "chore: update database from a watch/unwatch request"
          git push
```

- [ ] **Step 8: Run tests to verify they pass**

Run: `uv run pytest tests/test_workflows.py -v`
Expected: all tests `PASS`.

- [ ] **Step 9: Run the full suite**

Run: `uv run pytest tests/ -v`
Expected: all tests `PASS`.

- [ ] **Step 10: Commit**

```bash
git add ipo_watcher/watch_handler.py .github/workflows/watch-requests.yml tests/test_watch_handler.py tests/test_workflows.py
git commit -m "feat: add the watch/unwatch repository_dispatch handler and its workflow"
```

---

### Task 10: Docs catch-up

**Files:**
- Modify: `CLAUDE.md`, `README.md`, `JOURNAL.md`

**Interfaces:**
- Consumes: nothing (documentation only).
- Produces: nothing (documentation only).

- [ ] **Step 1: Update `CLAUDE.md`**

Add a bullet (near the `db.py`/`notifier.py`/`run.py` bullets) describing: the three new tables and their purpose, the `listing_price`/`listing_gain_percent` `_ensure_column` migration, `watch_links.py`'s signing scheme, `watch_handler.py`'s `repository_dispatch` entrypoint, and the new `watch-requests.yml` workflow (same style/depth as the existing module bullets). Add `WATCH_LINK_SECRET`/`WATCH_WORKER_URL` to the **Config** paragraph's env var list. Add `docs/superpowers/specs/2026-12-05-watch-ipo-design.md` to the design-history trail list.

- [ ] **Step 2: Update `README.md`**

Add a short paragraph describing the watch-IPO feature (one-click watch/unwatch links in every alert email, daily digest, listing-day email) and that it requires a one-time Cloudflare Worker deploy (link to the companion Worker plan's doc or spec section) plus two new secrets.

- [ ] **Step 3: Add a `JOURNAL.md` entry**

Dated the day this task is actually executed (not a date pre-guessed here), covering: the brainstorming conversation's key turns (why Cloudflare over a GitHub Issue link or email-reply parsing; the prefetch-safety tradeoff; the two mid-design-review answers — reject-with-explanation for stale watches, retry-until-price-available for listing day), and the implementation itself. Follow `JOURNAL.md`'s established first-person, no-third-party-attribution voice (`.claude/journal-style.md`).

- [ ] **Step 4: Commit**

```bash
git add CLAUDE.md README.md JOURNAL.md
git commit -m "docs: catch up CLAUDE.md, README.md, and JOURNAL.md for the Watch IPO feature"
```
