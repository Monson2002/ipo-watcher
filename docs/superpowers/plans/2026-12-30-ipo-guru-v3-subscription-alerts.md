# IPO Guru v3: Drop GMP, Alert on Subscription Thresholds — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Move the poller to IPO Guru API v3 before v2 is retired (last day 15 Jan 2027), remove every GMP feature, and add batched email alerts when an IPO's QIB or Total subscription crosses a fixed level.

**Architecture:** A new `ipo_snapshots` table replaces `gmp_snapshots` as what the code reads and writes. A one-time backfill seeds it from the old table. `gmp_source.py` (name kept) fetches `/api/v3/mainboard-ipos?limit=20`, parses v3 rows and stores a snapshot for every matched entry. `run.send_subscription_threshold_alerts` replaces `send_gmp_update_alerts`. The existing emails lose their GMP lines and show subscription figures. IPO Guru's credit line is added once, in `notifier._send_email`.

**Tech Stack:** Python 3.12, `requests`, sqlite3 / Cloudflare D1 (`D1Connection`), pytest, uv.

**Spec:** `docs/superpowers/specs/2026-12-30-ipo-guru-v3-subscription-alerts-design.md` (approved 2026-12-30; lowest level 50×).

## Global Constraints

- CLAUDE.md: **`git add` only. Never `git commit`/`git push`.** Every task ends at `git add`.
- Exactly **one** HTTP call per poll: `GET https://www.ipoguru.in/api/v3/mainboard-ipos?limit=20`, header `X-API-KEY`. No `months`, no `type`, no `api_key` parameter. Never follow `meta.next_url`. Never call `/usage`.
- Threshold levels: `{"qib": (50.0, 100.0, 200.0), "total": (50.0, 100.0)}`.
- No estimate, score or prediction anywhere in email copy. Emails show figures and "QIB crossed 100×"-style facts only.
- Credit line in every email: text `IPO Data By IPO Guru — https://www.ipoguru.in`; HTML `<a href="https://www.ipoguru.in">IPO Data By IPO Guru</a>`.
- Missing figure → shown as `n/a`. A null figure never crosses a level.
- New tables use `CREATE TABLE IF NOT EXISTS` only. Do not `DROP` or alter `gmp_snapshots`/`gmp_notifications`. Their definitions stay in `SCHEMA`.
- Send-tracking rows are written **only after a successful send** (the existing retry contract).
- Module name `gmp_source.py` stays, along with the workflow's `python -m ipo_watcher.gmp_source` (plan call: avoids churn in the workflow and `test_workflows.py`).
- Pre-existing baseline: 3 failing tests in `tests/test_run.py` (`test_send_watch_digest_*`, a stale hardcoded `close_date`). Task 4 rewrites them. Before Task 4, "all pass" means "only those 3 fail".

## Review Focus

- **A row with a null figure** (fixture: `NDR InvIT Trust`, `retail_times: null`) must store, render as `n/a`, and never trigger an alert on that metric. Pinned in Task 2 and Task 3.
- **An IPO first seen above several levels** (e.g. QIB 227× at cutover) gets one line naming 200×, and 50/100/200 are all recorded after the send. Pinned in Task 3.
- **The morning-after poll** (`status == "closed"`, today > `close_date`) is still eligible and is labelled `(final)`. A listed IPO is never eligible. Pinned in Task 3.
- **An already-listed company outside the 20-row window right after cutover** must still be rejected by watch-rejected (that's what the backfill is for). Pinned in Task 1.
- **`status` null or unknown** (`"withdrawn"`, missing) → `is_listed` is `None`/`False` without crashing, and the IPO is not eligible for threshold alerts or the digest. Pinned in Task 1 and Task 2.

---

### Task 1: `ipo_snapshots` storage, threshold-notification table, backfill

**Files:**
- Modify: `ipo_watcher/db.py` (`SCHEMA`, `init_db`, `get_latest_close_date`, `get_latest_is_listed`; add new functions)
- Test: `tests/test_db.py`. Also `tests/test_run.py` and `tests/test_watch_handler.py` wherever they seed `is_listed`/`close_date` via `record_gmp_snapshot`: switch those seeds to `record_ipo_snapshot`.

**Interfaces:**
- Produces:
  - Table `ipo_snapshots(id INTEGER PK AUTOINCREMENT, company_id INTEGER NOT NULL REFERENCES companies(id), status TEXT, open_date TEXT, close_date TEXT, listing_date TEXT, listing_price REAL, listing_gain_pct REAL, qib_times REAL, nii_times REAL, retail_times REAL, total_times REAL, polled_at TEXT NOT NULL)` + index on `company_id`.
  - Table `subscription_threshold_notifications(id INTEGER PK AUTOINCREMENT, company_id INTEGER NOT NULL REFERENCES companies(id), metric TEXT NOT NULL, level REAL NOT NULL, notified_at TEXT NOT NULL, UNIQUE(company_id, metric, level))`.
  - `record_ipo_snapshot(conn, company_id, *, status=None, open_date=None, close_date=None, listing_date=None, listing_price=None, listing_gain_pct=None, qib_times=None, nii_times=None, retail_times=None, total_times=None) -> None`
  - `get_latest_snapshot(conn, company_id) -> dict | None`: all columns of the newest row (`ORDER BY polled_at DESC, id DESC`).
  - `get_snapshot_company_ids(conn) -> list[int]`: distinct `company_id` in `ipo_snapshots`.
  - `get_latest_is_listed(conn, company_id) -> bool | None`: `None` if there's no row or `status` is NULL, else `status == "listed"`.
  - `get_latest_close_date(conn, company_id) -> str | None`: now reads `ipo_snapshots`.
  - `get_notified_threshold_levels(conn, company_id, metric) -> set[float]`
  - `record_threshold_notifications(conn, company_id, metric, levels) -> None`: `INSERT OR IGNORE` for each level.
  - `_backfill_ipo_snapshots(conn) -> None`, called from `init_db` after `executescript(SCHEMA)`.

- [ ] **Step 1: Write the failing tests** in `tests/test_db.py`:
  - `test_record_ipo_snapshot_and_get_latest_snapshot_returns_newest`: two snapshots for one company → `get_latest_snapshot` returns the second's `qib_times`/`status`.
  - `test_get_latest_is_listed_maps_status`: `"listed"`→`True`, `"open"`→`False`, `"withdrawn"`→`False`, `status=None`→`None`, no row→`None`.
  - `test_threshold_notifications_round_trip_and_ignore_duplicates`: record `[50.0, 100.0]` for `"qib"`, then `[50.0]` again → `get_notified_threshold_levels(conn, cid, "qib") == {50.0, 100.0}`, and `"total"` → `set()`.
  - `test_init_db_backfills_ipo_snapshots_from_latest_gmp_snapshot`: seed `gmp_snapshots` directly with SQL (company A: older row `is_listed=0`, newer row `is_listed=1, close_date="2026-12-01"`; company B: `is_listed=0, open_date="2027-01-05"`), call `init_db` → A's latest snapshot has `status == "listed"` and `close_date == "2026-12-01"`; B's has `status is None` and `open_date == "2027-01-05"`.
  - `test_backfill_runs_only_when_ipo_snapshots_empty`: after one `init_db`, add a `gmp_snapshots` row for a new company and call `init_db` again → that company has no `ipo_snapshots` row.
- [ ] **Step 2:** `uv run pytest tests/test_db.py -v` → the new tests FAIL (`AttributeError: ... record_ipo_snapshot`).
- [ ] **Step 3: Implement** the tables in `SCHEMA` and the functions above. Backfill SQL (latest `gmp_snapshots` row per company; guard first with `SELECT 1 FROM ipo_snapshots LIMIT 1`):

  ```sql
  INSERT INTO ipo_snapshots (company_id, status, open_date, close_date, polled_at)
  SELECT g.company_id, CASE WHEN g.is_listed = 1 THEN 'listed' END, g.open_date, g.close_date, g.polled_at
  FROM gmp_snapshots g
  WHERE g.id = (SELECT g2.id FROM gmp_snapshots g2 WHERE g2.company_id = g.company_id
                ORDER BY g2.polled_at DESC, g2.id DESC LIMIT 1)
  ```
  Leave `record_gmp_snapshot`/`get_latest_gmp_pct`/the `gmp_notifications` functions in place for now. Task 5 deletes them.
- [ ] **Step 4:** Update the `test_run.py`/`test_watch_handler.py` seeds that set listed/close state to use `record_ipo_snapshot(..., status="listed" | "open", close_date=...)`.
- [ ] **Step 5:** `uv run pytest tests/ -v` → all pass except the 3 baseline failures.
- [ ] **Step 6:** `git add ipo_watcher/db.py tests/`

### Task 2: v3 fetch and parse in `gmp_source.py`

**Files:**
- Modify: `ipo_watcher/gmp_source.py`
- Test: `tests/test_gmp_source.py` (rewrite the GMP-shaped fixtures as v3 rows; load `tests/fixtures/ipo_guru_v3_mainboard_ipos.json` where useful)

**Interfaces:**
- Consumes: `db.record_ipo_snapshot`, `db.get_watched_company_ids`, `db.has_notified_application_open`, `db.has_notified_listing_day` (Task 1 / existing).
- Produces:
  - `IPOS_URL = "https://www.ipoguru.in/api/v3/mainboard-ipos?limit=20"` with a `# ponytail:` comment above it: "Free plan max 20 rows ≈ 3 weeks of mainboard IPOs; upgrade path Starter (50 rows) or a second `status=listed` call (quota)."
  - `@dataclass IpoRow`: `company_name: str`, `status: str | None`, `open_date: str | None`, `close_date: str | None`, `listing_date: str | None`, `listing_price: float | None`, `listing_gain_pct: float | None`, `qib_times: float | None`, `nii_times: float | None`, `retail_times: float | None`, `total_times: float | None`. It replaces `GmpRow`.
  - `parse_ipo_listing(response_json) -> list[IpoRow]`. It replaces `parse_gmp_listing`. Skips only non-dict entries and entries without a non-empty string `name`. Dates go through the existing `YYYY-MM-DD` check; numbers through `_parse_optional_float`; `status` is kept only if it's a non-empty string.
  - `_normalize_name` also strips a trailing parenthetical (`r"\s*\([^)]*\)\s*$"`) **before** the suffix strip. So `"Oravel Stays Ltd (OYO)"` and `"Oravel Stays Limited"` both normalize to `"oravel stays"`.
  - `poll_gmp_snapshots(conn) -> dict`: same keys as today. `"opens_today"` rows: `{company_id, company_name, open_date}` (no `gmp_pct`). `"listed_today"` rows: `{company_id, company_name, listing_price, listing_gain_pct, qib_times, total_times}`. The listed test is `row.status == "listed" and row.listing_price is not None`, plus the existing watched / not-yet-notified / per-poll guards. Every matched row → `db.record_ipo_snapshot(...)`.

- [ ] **Step 1: Write the failing tests**:
  - `test_fetch_gmp_listing_uses_v3_mainboard_endpoint`: `args[0] == "https://www.ipoguru.in/api/v3/mainboard-ipos?limit=20"`, header `X-API-KEY` set, `requests.get` called exactly once. Replaces the v2 URL test.
  - `test_parse_ipo_listing_reads_fixture`: on the saved fixture → 20 rows; the `Anjali Labtech` row has `status == "listed"`, `qib_times == 226.58`, `total_times == 103.27`, `listing_price == 807.4`, `listing_gain_pct == 49.8`.
  - `test_parse_ipo_listing_keeps_null_figures`: the `NDR InvIT Trust` row has `retail_times is None` and `qib_times == 1.69`.
  - `test_parse_ipo_listing_skips_non_dict_and_nameless_entries`.
  - `test_parse_ipo_listing_ignores_non_string_status`: `status: 5` → `None`.
  - `test_normalize_name_strips_trailing_parenthetical`: `_normalize_name("Oravel Stays Ltd (OYO)") == _normalize_name("Oravel Stays Limited")`.
  - `test_poll_stores_snapshot_for_every_matched_entry_without_gmp`: two matched companies (no GMP anywhere) → two `ipo_snapshots` rows, `result["matched"] == 2`.
  - Convert the existing opens-today / listed-today poll tests to v3 rows. Listed-today requires `status == "listed"` and a non-null `listing_price`, and its row carries `listing_gain_pct`, `qib_times`, `total_times`.
- [ ] **Step 2:** `uv run pytest tests/test_gmp_source.py -v` → the new tests FAIL.
- [ ] **Step 3: Implement.** Delete `_parse_is_listed`, the `gmp` parsing and `GmpRow`. `fetch_gmp_listing`'s retry and HTTP-error behavior is unchanged.
- [ ] **Step 4:** `uv run pytest tests/ -v`. Notifier/run tests that read `gmp_pct` from opens-today or listed-today rows will fail. Make only the `notifier` application-open/listing-day fragments tolerate the new row shapes here (`_application_open_fragment` → `"{name} opens for bidding today"`; `_listing_day_fragment` reads `listing_gain_pct`). Task 4 does the full email rework. Expected: all pass except the 3 baseline failures.
- [ ] **Step 5:** `git add ipo_watcher/gmp_source.py ipo_watcher/notifier.py tests/`

### Task 3: Subscription threshold alerts

**Files:**
- Modify: `ipo_watcher/run.py` (add `THRESHOLD_LEVELS`, `send_subscription_threshold_alerts`), `ipo_watcher/notifier.py` (add the threshold email and the shared figures fragment), `ipo_watcher/gmp_source.py` (`main()`: call `send_subscription_threshold_alerts` in place of `send_gmp_update_alerts`)
- Test: `tests/test_run.py`, `tests/test_notifier.py`, `tests/test_gmp_source.py` (`main` wiring)

**Interfaces:**
- Consumes: `db.get_snapshot_company_ids`, `db.get_latest_snapshot`, `db.get_notified_threshold_levels`, `db.record_threshold_notifications` (Task 1); `run._attach_watch_link` (existing).
- Produces:
  - `run.THRESHOLD_LEVELS = {"qib": (50.0, 100.0, 200.0), "total": (50.0, 100.0)}`, metric → snapshot column `f"{metric}_times"`.
  - `run.send_subscription_threshold_alerts(conn) -> bool`: `True` when there's nothing to send or the send succeeds.
  - `notifier.subscription_figures_text(r) -> str`: `"QIB 142.3× · NII 61.0× · Retail 18.4× · Total 74.9×"`, `n/a` for `None`, one decimal place. Tasks 3 and 4 both use it.
  - `notifier.send_subscription_threshold_alert(rows) -> bool`. Row keys: `company_name`, `crossed` (list of str, e.g. `["QIB crossed 100×", "Total crossed 50×"]`), `qib_times`, `nii_times`, `retail_times`, `total_times`, `close_date`, `is_final` (bool), and optionally `watch_link_text`/`watch_link_url`.
  - Subject: `f"IPO Watcher: {n} IPO{'s' if n != 1 else ''} crossed a subscription level"`.
  - Text line: `f"{company_name} — {', '.join(crossed)} · {figures} · closes {close_date}{' (final)' if is_final else ''}"`, then the watch link line. The HTML card shows the same content.

Algorithm for `send_subscription_threshold_alerts` (not fully set by the signature):
```
today = IST date
for cid in db.get_snapshot_company_ids(conn):
    s = db.get_latest_snapshot(conn, cid)
    if s["status"] not in ("open", "closed"): continue
    crossed, to_record = [], {}
    for metric, levels in THRESHOLD_LEVELS.items():
        v = s[f"{metric}_times"]
        if v is None: continue
        reached = [l for l in levels if v >= l]
        new = [l for l in reached if l not in db.get_notified_threshold_levels(conn, cid, metric)]
        if new:
            crossed.append(f"{label[metric]} crossed {max(new):g}×")   # label: qib→"QIB", total→"Total"
            to_record[metric] = reached
    if crossed: build row (is_final = close_date is not None and today > close_date), attach watch link, keep (cid, to_record)
send once; only on success: db.record_threshold_notifications(conn, cid, metric, levels) for each kept entry
```

- [ ] **Step 1: Write the failing tests** (`tests/test_run.py`, patch `notifier.send_subscription_threshold_alert` and the IST "today"):
  - `test_threshold_alert_sends_once_for_first_crossing_and_records`: `status="open"`, `qib_times=60.0`, `total_times=20.0` → one row with `crossed == ["QIB crossed 50×"]`; afterwards `get_notified_threshold_levels(conn, cid, "qib") == {50.0}`.
  - `test_threshold_alert_does_not_resend_recorded_level`: the same snapshot polled again → send not called, and the function returns `True`.
  - `test_threshold_alert_first_seen_above_several_levels_names_highest_and_records_all`: `qib_times=227.0`, `total_times=103.0` → `crossed == ["QIB crossed 200×", "Total crossed 100×"]`; recorded qib `{50.0, 100.0, 200.0}`, total `{50.0, 100.0}`.
  - `test_threshold_alert_skips_null_metric`: `qib_times=None`, `total_times=55.0` → `crossed == ["Total crossed 50×"]`.
  - `test_threshold_alert_ineligible_statuses`: `status` in `("listed", "upcoming", None, "withdrawn")` with `qib_times=300.0` → no send.
  - `test_threshold_alert_marks_final_after_close_date`: `status="closed"`, `close_date` = yesterday → row `is_final is True`.
  - `test_threshold_alert_failed_send_records_nothing`: send returns `False` → function returns `False` and no levels are recorded.
  - `tests/test_notifier.py::test_subscription_figures_text_formats_and_handles_none`: `{qib 142.34, nii 61.0, retail None, total 74.9}` → `"QIB 142.3× · NII 61.0× · Retail n/a · Total 74.9×"`.
  - `tests/test_notifier.py::test_threshold_alert_body_contains_crossing_figures_and_final`.
  - `tests/test_gmp_source.py`: `main()` calls `run.send_subscription_threshold_alerts`, and a `False` return makes `main()` return `False`.
- [ ] **Step 2:** Run them → FAIL.
- [ ] **Step 3: Implement.** In `gmp_source.main()`, replace the `send_gmp_update_alerts` call with `send_subscription_threshold_alerts`. Leave `send_gmp_update_alerts` itself in place until Task 5.
- [ ] **Step 4:** `uv run pytest tests/ -v` → all pass except the 3 baseline failures.
- [ ] **Step 5:** `git add ipo_watcher/ tests/`

### Task 4: Existing emails without GMP, plus the credit line

**Files:**
- Modify: `ipo_watcher/run.py` (`send_pending_alert`, `send_watch_digest`; delete `_gmp_prediction_text`), `ipo_watcher/notifier.py` (filing, application-open, listing-day and digest builders; `_send_email`)
- Test: `tests/test_run.py` (rewrite the 3 baseline-failing digest tests with dates relative to the patched "today"), `tests/test_notifier.py`

**Interfaces:**
- Consumes: `notifier.subscription_figures_text` (Task 3); `db.get_latest_snapshot` (Task 1).
- Produces:
  - `notifier.CREDIT_TEXT = "IPO Data By IPO Guru — https://www.ipoguru.in"` and `notifier.CREDIT_HTML = '<a href="https://www.ipoguru.in">IPO Data By IPO Guru</a>'` (in a small grey `<div>`). `_send_email` appends `"\n" + CREDIT_TEXT` to the text body and inserts the HTML credit before the first `</body>` (or appends it if there is none).
  - Filing email: rows no longer carry `gmp_prediction`. Remove the line from text and HTML. `send_pending_alert` no longer calls `record_gmp_notification`.
  - Application-open email: no GMP and no `scoring.DISCLAIMER`.
  - Listing-day email: `f"{name} listed today at {listing_price:.1f} ({gain:+.1f}%)"` (or `"(gain % not yet available)"`), plus a second line `f"Final subscription: QIB {qib}× · Total {total}×"` (`n/a` for None). No `scoring.DISCLAIMER`.
  - `send_watch_digest(conn) -> bool`: eligible = watched, latest snapshot `status in ("upcoming", "open")`, and not already sent today. Row keys: `company_id`, `company_name`, `status`, `close_date`, `days_to_close`, `qib_times`, `nii_times`, `retail_times`, `total_times` (+ watch link). The digest line is `subscription_figures_text(r)`, or `"Subscription not yet available"` when `status == "upcoming"` or all four are None.

- [ ] **Step 1: Write the failing tests:**
  - `test_send_email_appends_credit_line`: patch `requests.post`; posted `text` ends with `CREDIT_TEXT`; posted `html` contains `'href="https://www.ipoguru.in"'` before `</body>`.
  - `test_filing_email_has_no_gmp_line`: body/html don't contain `"GMP"`.
  - `test_application_open_email_has_no_gmp_or_disclaimer`.
  - `test_listing_day_body_shows_gain_and_final_subscription`: `{listing_price 807.4, listing_gain_pct 49.8, qib_times 226.58, total_times 103.27}` → contains `"807.4 (+49.8%)"` and `"QIB 226.6× · Total 103.3×"`.
  - `test_send_watch_digest_includes_only_upcoming_and_open`: watched companies with latest status `open`, `upcoming`, `closed`, `listed`, `drhp`, and one with no snapshot → rows only for `open` and `upcoming`; the `upcoming` row renders `"Subscription not yet available"`.
  - Rewrite the 3 baseline digest tests (sends per company, attaches unwatch link, doesn't record on failed send) against the new eligibility, with dates computed from the patched today.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** `uv run pytest tests/ -v` → **all pass** (the baseline failures are now gone).
- [ ] **Step 5:** `git add ipo_watcher/ tests/`

### Task 5: Remove GMP code, config and docs

**Files:**
- Delete: `ipo_watcher/scoring.py`, `tests/test_scoring.py`
- Modify: `ipo_watcher/run.py` (delete `send_gmp_update_alerts`, drop the `scoring` import), `ipo_watcher/notifier.py` (delete the `build_gmp_update_*`/`_gmp_movement_fragment`/`send_gmp_update_alert` functions, drop the `scoring` import), `ipo_watcher/db.py` (delete `record_gmp_snapshot`, `get_latest_gmp_pct`, `record_gmp_notification`, `get_last_notified_gmp_pct`, `get_notified_company_ids`; delete the `listing_price`/`listing_gain_percent` `_ensure_column` calls but **keep** `_ensure_column(conn, "gmp_snapshots", "open_date", "TEXT")`, because the backfill SQL reads `gmp_snapshots.open_date`), `ipo_watcher/config.py` (remove `GMP_MOVEMENT_THRESHOLD`), `.github/workflows/gmp-poller.yml` (remove the `GMP_MOVEMENT_THRESHOLD` env line), `.env.example`, `README.md` (GMP/scoring/threshold mentions → subscription alerts, the 300/month quota, the credit line), `CLAUDE.md` (`gmp_source.py`/`scoring.py`/`run.py`/`db.py` bullets, the scope note, the GMP design-trail paragraph: add this spec and mark the GMP features as removed 2026-12-30)
- Test: `tests/test_config.py` (remove the two `GMP_MOVEMENT_THRESHOLD` tests), `tests/test_workflows.py` (drop `GMP_MOVEMENT_THRESHOLD` from the expected env set), and remove any remaining tests for the deleted functions.

- [ ] **Step 1:** `grep -rn "gmp_pct\|scoring\|GMP_MOVEMENT_THRESHOLD\|send_gmp_update\|get_latest_gmp_pct\|record_gmp" ipo_watcher tests .github README.md .env.example` → every hit is in the files listed above.
- [ ] **Step 2:** Make the deletions and edits.
- [ ] **Step 3:** Re-run the Step 1 grep → no hits except `SCHEMA`'s `gmp_snapshots`/`gmp_notifications` definitions, `_ensure_column(... "gmp_snapshots", "open_date" ...)` and the backfill SQL.
- [ ] **Step 4:** `uv run pytest tests/ -v` → all pass.
- [ ] **Step 5:** `git add -A ipo_watcher tests .github README.md .env.example CLAUDE.md` and stop. The user commits and pushes.
- [ ] **Step 6 (user, after deploy, before 15 Jan 2027):** run the `gmp-poller` workflow manually once. The log should show `GMP poll: N matched` with N > 0, and production D1 should have rows in `ipo_snapshots` (backfilled, then polled). The first poll may send one batched threshold email for IPOs already past 50×. That's expected.
