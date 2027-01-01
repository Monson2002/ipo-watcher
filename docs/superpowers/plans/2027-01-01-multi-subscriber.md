# Multiple Subscribers via Brevo — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Send ipo-watcher's alerts to a list of friends and family the owner manages, each with their own watch list and unsubscribe link, delivered through Brevo's free plan.

**Architecture:**
- A `subscribers` table in D1 holds the recipients. Three new per-subscriber tables replace the single-user watch, digest and listing-day tables.
- `notifier` sends one Brevo call per recipient and returns a three-way outcome.
- `run.py` fans each broadcast out to every active subscriber, attaching that person's signed links.
- The Cloudflare Worker verifies a 3-part signature (action, company, subscriber) and passes `subscriber_id` through `repository_dispatch` to `watch_handler`.
- A local CLI (`python -m ipo_watcher.subscribers`) adds and removes people and sends the welcome email.

**Tech Stack:** Python 3.12 + `requests` (already a dependency), pytest, Cloudflare D1 via the existing `D1Connection`, Brevo transactional API, Cloudflare Worker (JS, tested with `node --test`, Node ≥ 22), GitHub Actions.

**Spec:** `docs/superpowers/specs/2027-01-01-multi-subscriber-design.md`

## Global Constraints

- **Never `git commit` or `git push`.** Every "Commit" step here means `git add` the listed files and stop (CLAUDE.md). Use `uv`, never `pip`/`requirements.txt`.
- **Running tests.** In this sandbox, run them as `.venv/bin/python -m pytest -p no:cacheprovider -q tests/...`, because uv's cache is read-only here. `uv run pytest` is equivalent elsewhere.
- **No subscriber email address may appear in** a log line, a workflow input, a `repository_dispatch` payload, an Actions log or a committed file. Only the integer `subscriber_id` travels. The repo is public.
- **Brevo:**
  - Endpoint: `POST https://api.brevo.com/v3/smtp/email`, header `api-key: <BREVO_API_KEY>`.
  - Body: `sender: {"name": "IPO Watcher", "email": ALERT_FROM}`, `to: [{"email": to_email}]`, `subject`, `textContent`, `htmlContent`, plus `headers` when there is an unsubscribe URL.
  - Timeout: 30s.
- **Send outcomes** are `notifier.SENT = "sent"`, `notifier.PERMANENT = "permanent"`, `notifier.TRANSIENT = "transient"`:
  - `PERMANENT`: an HTTP 4xx other than 429.
  - `TRANSIENT`: 429, 5xx, a connection error or timeout, or `BREVO_API_KEY`/`ALERT_FROM` empty (in that case no network call is made).
  - **Callers compare against these constants, never truthiness.** All three are truthy strings.
- **Broadcast rule** (filings, opens-today, threshold):
  - Record the global marker unless some recipient's outcome was `TRANSIENT`. `PERMANENT` is logged with the subscriber id only and counts as done.
  - Zero active subscribers means send nothing and record nothing, and log `"No active subscribers; not sending"`.
- **Per-person rule** (digest, listing-day): record per subscriber when the outcome is `SENT` or `PERMANENT`.
- **Signatures:**
  - HMAC-SHA256 with `WATCH_LINK_SECRET`, first 16 hex characters.
  - Watch/unwatch message: `f"{action}:{company_id}:{subscriber_id}"`. Unsubscribe message: `f"unsubscribe:{subscriber_id}"`. Legacy 2-part `f"{action}:{company_id}"` links stay valid, for the owner.
  - Pinned vectors (secret `test-secret`), which both Python and JS tests assert: `watch:42:7` → `6f93b0a5214a3abf`, `unsubscribe:7` → `abcfe65238ceb9d2`, `watch:42` → `654b0dd06cb2514f`.
- **The owner** is the subscriber whose `email == config.ALERT_TO.strip().lower()`. Never `MIN(id)`, never id 1.
- **Footers.** Every email still ends with the credit line `IPO Data By IPO Guru — https://www.ipoguru.in`. When an unsubscribe URL is given, the email also has a `Stop these emails: <url>` footer and the headers `List-Unsubscribe: <url>` and `List-Unsubscribe-Post: List-Unsubscribe=One-Click`.
- **New tables** use `CREATE TABLE IF NOT EXISTS` in `db.SCHEMA`. Old `watched_companies`, `watch_digest_notifications` and `listing_day_notifications` stay in `SCHEMA` (frozen, read only by the one-time migration).

## Review Focus

1. **A send helper returning `"transient"` treated as success by an `if send(...):` check.** Expected: the marker is not recorded. Pinned by `test_broadcast_transient_failure_records_nothing` (Task 2).
2. **One subscriber with a bad address (`PERMANENT`) alongside healthy ones.** Expected: the healthy ones get it once, and the marker is recorded so no repeats follow. Pinned by `test_broadcast_permanent_failure_still_records` (Task 2).
3. **An unsubscribed (inactive) person who still has watches.** Expected: no broadcast, digest or listing-day email to them. Pinned by `test_inactive_subscriber_gets_nothing` (Task 2).
4. **A legacy link click (no `subscriber_id`) when `ALERT_TO` is unset or the owner row is missing.** Expected: a logged no-op, no crash. Pinned by `test_legacy_watch_without_owner_is_noop` (Task 2).
5. **A friend added before the owner row exists, or `init_db` run many times.** Expected: the owner is still found by `ALERT_TO`, and watches are migrated exactly once. Pinned by `test_owner_seed_is_idempotent_and_found_by_email` (Task 2).

---

### Task 1: Switch email sending from Resend to Brevo

**Files:**
- Modify: `ipo_watcher/config.py`, `ipo_watcher/notifier.py`, `ipo_watcher/run.py`, `ipo_watcher/gmp_source.py`, `ipo_watcher/watch_handler.py`
- Modify: `.github/workflows/sebi-collector.yml`, `.github/workflows/gmp-poller.yml`, `.github/workflows/watch-requests.yml`, `.env.example`
- Test: `tests/test_notifier.py`, `tests/test_config.py`, `tests/test_workflows.py`, plus any `tests/test_run.py`/`test_gmp_source.py`/`test_watch_handler.py` assertion that mocks a send returning `True`/`False`

**Interfaces:**
- Produces:
  - `notifier.SENT`, `notifier.PERMANENT`, `notifier.TRANSIENT`.
  - `notifier._send_email(to_email, subject, text_body, html_body, unsubscribe_url=None) -> str`.
  - Every public sender takes `to_email` first and `unsubscribe_url=None` last, and returns an outcome. Empty `rows` returns `SENT` without a call. The senders are `send_alert(to_email, rows, unsubscribe_url=None)`, `send_application_open_alert(...)`, `send_listing_day_alert(...)`, `send_watch_digest_email(...)`, `send_subscription_threshold_alert(...)` and `send_watch_rejected_email(to_email, company_name, reason, unsubscribe_url=None)`.
  - `config.BREVO_API_KEY`. `config.RESEND_API_KEY` is removed. `config.ALERT_FROM` defaults to `""`.
- **Interim** (replaced in Task 2): callers in `run.py`/`gmp_source.py`/`watch_handler.py` pass `config.ALERT_TO` as `to_email` and treat `outcome != notifier.TRANSIENT` as success.

- [ ] **Step 1: Write the failing tests** in `tests/test_notifier.py`. Replace the Resend tests (`test_send_alert_returns_true_and_posts_to_resend` and its siblings) with the tests below. All of them monkeypatch `notifier.config.BREVO_API_KEY="xkeysib-test"` and `ALERT_FROM="owner@gmail.com"`, and patch `notifier.requests.post`.
  - `test_send_email_posts_to_brevo`: calls `_send_email("a@x.com", "S", "t", "<html><body>h</body></html>")`. Asserts `post` was called with url `"https://api.brevo.com/v3/smtp/email"`, `headers["api-key"] == "xkeysib-test"`, `json["sender"] == {"name": "IPO Watcher", "email": "owner@gmail.com"}`, `json["to"] == [{"email": "a@x.com"}]`, `json["subject"] == "S"`, and `CREDIT_TEXT in json["textContent"]`. The return value is `notifier.SENT` when the mock response has `status_code=201`.
  - `test_send_email_4xx_is_permanent`: `raise_for_status` raises `HTTPError` with `response.status_code=400`, and the return is `PERMANENT`.
  - `test_send_email_429_is_transient`, `test_send_email_5xx_is_transient` (503) and `test_send_email_connection_error_is_transient` (`post` raises `requests.ConnectionError`) all return `TRANSIENT`.
  - `test_send_email_missing_key_is_transient_without_network`: with `BREVO_API_KEY=""`, the return is `TRANSIENT` and `post.assert_not_called()`. The same holds with `ALERT_FROM=""`.
  - `test_send_email_failure_log_never_contains_recipient`: makes a 400 whose `response.text` and `.json()["message"]` contain `"a@x.com"`, and asserts `"a@x.com" not in caplog.text`.
  - `test_send_email_adds_unsubscribe_footer_and_headers`: with `unsubscribe_url="https://w.dev/unsubscribe?subscriber_id=7&sig=x"`, it asserts:
    - `json["headers"] == {"List-Unsubscribe": "<https://w.dev/unsubscribe?subscriber_id=7&sig=x>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}`;
    - `"Stop these emails: https://w.dev/unsubscribe?subscriber_id=7&sig=x" in json["textContent"]`;
    - the html contains that URL, HTML-escaped.

    Without a URL, the json has no `"headers"` key.
  - `test_send_alert_empty_rows_returns_sent_without_post`.
  - Update `test_send_email_appends_credit_line` and `test_send_watch_rejected_email_posts_to_resend`/`test_send_application_open_alert_posts_to_resend` to the new signatures and the Brevo URL, and rename them `..._posts_to_brevo`.
  - In `tests/test_config.py`: replace `test_alert_from_defaults_to_resend_onboarding_address` with `test_alert_from_defaults_to_empty` (`config.ALERT_FROM == ""`), and add `test_brevo_api_key_read_from_env`.
  - In `tests/test_workflows.py`: in the three `*_secret_names_match_config` tests, replace `"RESEND_API_KEY"` with `"BREVO_API_KEY"`, and add an assertion that `"RESEND_API_KEY"` is absent from every workflow's env.

- [ ] **Step 2: Run them, expect failures.** Run `.venv/bin/python -m pytest -p no:cacheprovider -q tests/test_notifier.py tests/test_config.py tests/test_workflows.py`. Expected: FAIL (`AttributeError: SENT`, wrong URL, or `RESEND_API_KEY` still present).

- [ ] **Step 3: Implement.**
  - `config.py`: `BREVO_API_KEY = _env("BREVO_API_KEY")`; delete `RESEND_API_KEY`; `ALERT_FROM = _env("ALERT_FROM")`.
  - `notifier._send_email`:
    - appends the unsubscribe footer (when given), then the credit line, to the text and html, keeping the existing `</body>` insertion logic;
    - posts to Brevo;
    - classifies the outcome per Global Constraints;
    - on failure, logs `"Brevo send failed: status=%s code=%s"` with Brevo's JSON `code` when parseable. It logs no message text and no addresses.
  - Update every `send_*` signature and docstring, and the interim callers (see Interfaces).
  - The three workflows: replace the `RESEND_API_KEY: ${{ secrets.RESEND_API_KEY }}` env line with `BREVO_API_KEY: ${{ secrets.BREVO_API_KEY }}`.
  - `.env.example`: keep the owner's working-copy lines except `SMTP_*` and `RESEND_API_KEY`, add `BREVO_API_KEY=`, and restore HEAD's comment blocks, reworded for Brevo. The `ALERT_FROM` comment: "your Gmail address, verified as a sender in Brevo (Senders & IPs → Senders)". The `ALERT_TO` comment: "your own email; identifies you as the owner subscriber". The optional-overrides and watch-feature comment blocks are restored from HEAD unchanged. Values stay empty.
  - Fix any existing `test_run.py`/`test_gmp_source.py`/`test_watch_handler.py` mock that returns `True`/`False` from a sender so it returns `notifier.SENT`/`notifier.TRANSIENT` instead.

- [ ] **Step 4: Run the full suite.** Run `.venv/bin/python -m pytest -p no:cacheprovider -q tests`. Expected: all pass.

- [ ] **Step 5: Stage.** `git add ipo_watcher/config.py ipo_watcher/notifier.py ipo_watcher/run.py ipo_watcher/gmp_source.py ipo_watcher/watch_handler.py .github/workflows/*.yml .env.example tests/`

---

### Task 2: Subscribers, per-subscriber watches and fan-out

**Files:**
- Modify: `ipo_watcher/db.py`, `ipo_watcher/watch_links.py`, `ipo_watcher/run.py`, `ipo_watcher/gmp_source.py`, `ipo_watcher/watch_handler.py`
- Test: `tests/test_db.py`, `tests/test_watch_links.py`, `tests/test_run.py`, `tests/test_gmp_source.py`, `tests/test_watch_handler.py`

**Interfaces:**
- Consumes: Task 1's outcome constants and sender signatures.
- Produces (later tasks rely on these exact names):
  - **Schema:**
    - `subscribers(id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL UNIQUE, name TEXT, active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, unsubscribed_at TEXT)`;
    - `subscriber_watches(id, subscriber_id, company_id, watched_at, UNIQUE(subscriber_id, company_id))`;
    - `subscriber_watch_digest_notifications(id, subscriber_id, company_id, digest_date, notified_at, UNIQUE(subscriber_id, company_id, digest_date))`;
    - `subscriber_listing_day_notifications(id, subscriber_id, company_id, notified_at, UNIQUE(subscriber_id, company_id))`.

    Foreign keys are on `subscribers(id)` and `companies(id)`.
  - **`db` subscriber functions:**
    - `add_subscriber(conn, name, email) -> tuple[int, str]`. The status is `"added"`, `"reactivated"` (it was inactive: sets `active=1`, clears `unsubscribed_at`, updates the name) or `"updated"` (it was active: only updates the name). The email is lower-cased and trimmed.
    - `get_subscriber(conn, subscriber_id) -> row | None`; `get_subscriber_by_email(conn, email) -> row | None`; `get_owner(conn) -> row | None` (by `config.ALERT_TO`, `None` if that's empty).
    - `get_active_subscribers(conn) -> list[row]`, ordered by id; `list_subscribers(conn) -> list[row]`, all rows.
    - `deactivate_subscriber(conn, subscriber_id) -> None`: sets `active=0` and `unsubscribed_at=_now_iso()`.
  - **Watch functions** (the same names gain `subscriber_id` and now use the new tables):
    - `add_watch(conn, subscriber_id, company_id)`, `remove_watch(conn, subscriber_id, company_id)`, `is_watching(conn, subscriber_id, company_id) -> bool`;
    - `get_watched_company_ids(conn, subscriber_id) -> list[int]`;
    - `has_sent_watch_digest_today(conn, subscriber_id, company_id, digest_date)`, `record_watch_digest_notification(conn, subscriber_id, company_id, digest_date)`;
    - `has_notified_listing_day(conn, subscriber_id, company_id)`, `record_listing_day_notification(conn, subscriber_id, company_id)`;
    - `has_pending_listing_day_watcher(conn, company_id) -> bool`: true if some **active** subscriber watches the company and hasn't been sent its listing-day email.
  - **`db._seed_owner(conn)`**, called from `init_db` after `_backfill_ipo_snapshots`. It runs `INSERT OR IGNORE` for the owner (name `"Owner"`). Only when `cursor.rowcount == 1` does it copy `watched_companies`, `watch_digest_notifications` and `listing_day_notifications` into the new tables for the owner's id, using `INSERT OR IGNORE ... SELECT`. It does nothing if `config.ALERT_TO` is empty.
  - **`watch_links`:** `build_watch_url(company_id, subscriber_id)`, `build_unwatch_url(company_id, subscriber_id)` and `build_unsubscribe_url(subscriber_id)`. Each returns `str | None`, and `None` if the secret or the Worker URL is unset. URL shapes:
    - `{base}/{action}?company_id={c}&subscriber_id={s}&sig={sig}`;
    - `{base}/unsubscribe?subscriber_id={s}&sig={sig}`.
  - **`run`:**
    - `_attach_watch_link(conn, row, company_id, subscriber_id)`.
    - `_broadcast(conn, rows, send_fn) -> bool`. It copies the rows per active subscriber, attaches that subscriber's links (each row must carry `company_id`), calls `send_fn(sub["email"], personal_rows, watch_links.build_unsubscribe_url(sub["id"]))`, and returns whether the marker should be recorded (the Global Constraints broadcast rule, including `False` for zero subscribers).
    - `send_pending_alert(conn)`, `send_application_open_alerts(conn, rows) -> bool` and `send_subscription_threshold_alerts(conn)` route through `_broadcast`. Threshold rows now carry `company_id`.
    - `send_listing_day_alerts(conn, rows) -> bool`. For each active subscriber, it takes the rows they watch and haven't been sent, sends, and records per subscriber on `SENT`/`PERMANENT`. It returns `False` if any outcome was `TRANSIENT`.
    - `send_watch_digest(conn) -> bool`: the existing row-building logic, run per active subscriber over `get_watched_company_ids(conn, sub["id"])`, with per-subscriber dedup and recording.
    - `send_watch_rejected(conn, subscriber, company_name, reason) -> str`: sends to `subscriber["email"]` with their unsubscribe URL.
  - **`gmp_source.poll_gmp_snapshots`:** the listing-day condition uses `db.has_pending_listing_day_watcher(conn, company_id)` instead of `watched_ids`/`has_notified_listing_day`. `main()` calls `_run.send_listing_day_alerts(conn, listed_today)` and no longer records listing-day notifications itself.
  - **`watch_handler.main(event_type, company_id, subscriber_id=None)`:**
    - The subscriber is `get_subscriber(conn, subscriber_id)`, or `get_owner(conn)` when `subscriber_id is None`.
    - `"unsubscribe"` deactivates the subscriber if found (idempotent) and ignores `company_id`.
    - For watch/unwatch, an unknown or inactive subscriber means logging `"Ignoring %s for unknown or inactive subscriber %s"` with the id only, and returning.
    - `"watch-ipo"` keeps the listed/closed rejection, calling `_run.send_watch_rejected(conn, sub, name, reason)`.
    - The `__main__` block takes `argv[1]` as the event, `argv[2]` as the company id (`int`, or `None` if empty), and `argv[3]` when present and non-empty as the subscriber id (`int`, else `None`).

- [ ] **Step 1: Write the failing tests.** Update existing tests that call the old watch signatures so they set `config.ALERT_TO` via monkeypatch and pass the owner's id. Then add:
  - **`tests/test_db.py`:**
    - `test_owner_seed_is_idempotent_and_found_by_email`:
      1. Create `watched_companies` and `listing_day_notifications` rows for company A.
      2. Call `add_subscriber(conn, "Friend", "f@x.com")` **before** setting `ALERT_TO`.
      3. Set `ALERT_TO=" Owner@X.com "`, then call `init_db` three times.

      Asserts: `get_owner(conn)["email"] == "owner@x.com"`; `get_owner(conn)["id"] != get_subscriber_by_email(conn, "f@x.com")["id"]`; `get_watched_company_ids(conn, owner_id) == [A]`; `has_notified_listing_day(conn, owner_id, A)`; and the `subscriber_watches` row count is 1.
    - `test_seed_skipped_when_alert_to_empty`: no subscribers, and `get_owner` returns `None`.
    - `test_add_subscriber_added_updated_reactivated`: the first call returns `(id, "added")`. The same email with different case returns `(id, "updated")` with the new name. After `deactivate_subscriber`, it returns `(id, "reactivated")` with `active == 1` and `unsubscribed_at` cleared.
    - `test_has_pending_listing_day_watcher_ignores_inactive_and_notified`.
  - **`tests/test_watch_links.py`:**
    - Replace the 2-argument calls with `(42, 7)`.
    - `test_watch_signature_matches_pinned_vector`: with secret `test-secret`, `build_watch_url(42, 7)` ends with `"company_id=42&subscriber_id=7&sig=6f93b0a5214a3abf"`.
    - `test_unsubscribe_url_matches_pinned_vector`: it ends with `"/unsubscribe?subscriber_id=7&sig=abcfe65238ceb9d2"`.
    - `test_unsubscribe_url_none_when_config_missing`.
  - **`tests/test_run.py`** (a subscribers fixture: owner plus friend, both active; patch the senders):
    - `test_broadcast_sends_each_active_subscriber_their_own_links`: `send_pending_alert` calls `notifier.send_alert` twice, once per email. Each call's rows carry a `watch_link_url` containing that subscriber's `subscriber_id=`, and each call's `unsubscribe_url` matches that subscriber. The filings are marked notified.
    - `test_broadcast_transient_failure_records_nothing`: the friend's send returns `TRANSIENT`, so `get_unnotified_filings` still returns the rows.
    - `test_broadcast_permanent_failure_still_records`: the friend's send returns `PERMANENT`, so the filings are marked notified, and `"@"` doesn't appear in the log record for that failure.
    - `test_broadcast_with_no_active_subscribers_records_nothing`.
    - `test_threshold_levels_not_recorded_on_transient`.
    - `test_watch_digest_is_per_subscriber`: the owner watches A and the friend watches B, so each receives only their own company, and the records are per subscriber (the owner's record for A doesn't block the friend from later watching A).
    - `test_listing_day_alert_goes_only_to_watchers_and_records_per_subscriber`.
    - `test_inactive_subscriber_gets_nothing`: the friend watches A and is deactivated. None of the senders is called with the friend's email across `send_pending_alert`, `send_watch_digest` and `send_listing_day_alerts`.
  - **`tests/test_gmp_source.py`:** update the listed-today tests to use subscriber watches, and add `test_poll_does_not_flag_listed_today_when_only_inactive_subscriber_watches`.
  - **`tests/test_watch_handler.py`:**
    - Update the existing tests to pass `subscriber_id`.
    - `test_watch_ipo_is_per_subscriber`: the friend's watch doesn't make the owner watching.
    - `test_legacy_watch_without_subscriber_id_uses_owner`.
    - `test_legacy_watch_without_owner_is_noop`: `ALERT_TO=""`, no crash, and no rows.
    - `test_unsubscribe_deactivates_and_is_idempotent`.
    - `test_watch_for_inactive_subscriber_is_ignored`.
    - `test_rejection_email_goes_to_clicking_subscriber`: `send_watch_rejected` is called with the friend's row.

- [ ] **Step 2: Run them, expect failures.** Run `.venv/bin/python -m pytest -p no:cacheprovider -q tests`. Expected: the new tests FAIL (missing tables or functions, wrong signatures).

- [ ] **Step 3: Implement** the Interfaces above. Mark `_broadcast` with `# ponytail: a transient failure re-sends the whole batch to everyone; per-(subscriber, item) tracking if duplicates ever matter`. Remove the interim `config.ALERT_TO` sends from Task 1.

- [ ] **Step 4: Run the full suite.** Run `.venv/bin/python -m pytest -p no:cacheprovider -q tests`. Expected: all pass.

- [ ] **Step 5: Stage.** `git add ipo_watcher/ tests/`

---

### Task 3: Subscriber management CLI and welcome email

**Files:**
- Create: `ipo_watcher/subscribers.py`
- Modify: `ipo_watcher/notifier.py`
- Test: `tests/test_subscribers.py`, `tests/test_notifier.py`

**Interfaces:**
- Consumes: Task 2's `db.add_subscriber`, `get_subscriber_by_email`, `deactivate_subscriber`, `list_subscribers`, `get_owner`, and `watch_links.build_unsubscribe_url`; Task 1's `_send_email` outcomes.
- Produces:
  - `notifier.send_welcome_email(to_email, name, owner_name, unsubscribe_url=None) -> str`.
  - `subscribers.main(argv: list[str]) -> int`, the exit code. Commands: `add <name> <email>`, `remove <email>`, `list`.

- [ ] **Step 1: Write the failing tests.**
  - **`tests/test_notifier.py`: `test_welcome_email_content`.** It captures `_send_email` args for `send_welcome_email("f@x.com", "Priya", "Monson", "https://w/u")` and checks:
    - the subject is `"IPO Watcher: Monson added you to IPO alerts"`;
    - the text mentions `"Hi Priya"`, `"new SEBI filings"`, `"opens for bidding"`, `"QIB"`, `"Watch this IPO"`, `"spam"` and `"not spam"`;
    - the html contains the same key phrases;
    - `unsubscribe_url` is passed through.
  - **`tests/test_subscribers.py`** (tmp sqlite DB via `config.DB_PATH`, `ALERT_TO="owner@x.com"`, `send_welcome_email` patched to return `SENT`):
    - `test_add_creates_subscriber_and_sends_welcome`: exit code 0; stdout contains `"added #"`; the welcome is sent to `"f@x.com"` with `owner_name` equal to the owner row's name.
    - `test_add_rejects_invalid_email`: `"not-an-email"` exits 2, with no row and no send.
    - `test_add_refuses_without_alert_to`: `ALERT_TO=""` exits 2 and stderr mentions `ALERT_TO`.
    - `test_add_existing_active_updates_name_without_welcome`: stdout contains `"updated #"` and the welcome is not called. This is how the owner renames themselves from `"Owner"`.
    - `test_add_reactivates_and_sends_welcome`: stdout contains `"reactivated #"`.
    - `test_add_reports_welcome_failure_but_keeps_subscriber`: the welcome returns `TRANSIENT`, the exit code is 0, stdout contains `"(welcome email failed: transient)"`, and the row exists.
    - `test_remove_deactivates`: stdout contains `"removed #"`. For an unknown email, the exit code is 1.
    - `test_list_prints_id_name_email_active`.

- [ ] **Step 2: Run them, expect failures.** Run `.venv/bin/python -m pytest -p no:cacheprovider -q tests/test_subscribers.py tests/test_notifier.py`. Expected: FAIL (module missing).

- [ ] **Step 3: Implement.**
  - `subscribers.py`: `main` uses `argparse` subcommands, with email check `re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email)`. It opens the DB the way `run.main` does (`db.connect(config.DB_PATH)` then `db.init_db`, so the owner is seeded first), and closes it in `finally`. It ends with `if __name__ == "__main__": sys.exit(main(sys.argv[1:]))`.
  - The welcome email uses the existing `_HTML_WRAPPER` card style.

- [ ] **Step 4: Run the full suite.** Run `.venv/bin/python -m pytest -p no:cacheprovider -q tests`. Expected: all pass.

- [ ] **Step 5: Stage.** `git add ipo_watcher/subscribers.py ipo_watcher/notifier.py tests/test_subscribers.py tests/test_notifier.py`

---

### Task 4: Worker, watch-requests workflow and docs

**Files:**
- Modify: `worker/src/index.js`, `.github/workflows/watch-requests.yml`, `README.md`, `CLAUDE.md`
- Create: `worker/test/index.test.js`
- Test: `tests/test_workflows.py`, `worker/test/index.test.js`

**Interfaces:**
- Consumes: the Task 2 link shapes and signature messages, the `watch_handler` argv contract, and the event type `"unsubscribe"`.
- Produces: the Worker routes below.
  - **`GET`/`POST /watch` and `/unwatch`**: `company_id` is digits and required. `subscriber_id` is digits and optional; it's part of the signed message when present, and the 2-part legacy message is used when absent. The dispatch is `event_type` `watch-ipo`/`unwatch-ipo`, with `client_payload` `{company_id, subscriber_id?}` holding numbers.
  - **`GET /unsubscribe`** (valid signature): returns a 200 HTML page with `<form method="post">` and a `Stop these emails` button. It does **not** dispatch.
  - **`POST /unsubscribe`** (valid signature, including Gmail's one-click POST with body `List-Unsubscribe=One-Click`): dispatches `event_type: "unsubscribe"`, `client_payload: {subscriber_id}`, and returns 200 `"You've been unsubscribed from IPO Watcher. Ask the person who added you if you want back in."`.
  - A bad or missing signature or a non-digit id returns 400/403 `"Invalid or expired link."`, as today. An unknown path returns 404. A failed dispatch returns 502.

- [ ] **Step 1: Write the failing tests.**
  - **`worker/test/index.test.js`** uses `node:test` and `node:assert`, imports `worker from "../src/index.js"`, and stubs `globalThis.fetch` to capture the dispatch and return `new Response(null, {status: 204})`. The env is `{WATCH_LINK_SECRET: "test-secret", GITHUB_DISPATCH_TOKEN: "t"}`. Tests:
    - `watch with subscriber_id dispatches both ids`: `GET /watch?company_id=42&subscriber_id=7&sig=6f93b0a5214a3abf` returns 200, and the dispatch body is `{event_type:"watch-ipo", client_payload:{company_id:42, subscriber_id:7}}`.
    - `legacy watch link still works`: `GET /watch?company_id=42&sig=654b0dd06cb2514f` returns 200, and the payload has no `subscriber_id` key.
    - `tampered subscriber_id is rejected`: the sig for `watch:42:7` with `subscriber_id=8` returns 403, with no dispatch.
    - `GET unsubscribe shows confirm and does not dispatch`: `GET /unsubscribe?subscriber_id=7&sig=abcfe65238ceb9d2` returns 200, the body includes `method="post"`, and no fetch happens.
    - `POST unsubscribe dispatches`: the same URL via POST with body `List-Unsubscribe=One-Click` dispatches `{event_type:"unsubscribe", client_payload:{subscriber_id:7}}`.
    - `unknown path 404`.
  - **`tests/test_workflows.py`:**
    - `test_watch_requests_workflow_triggers_on_unsubscribe`: `"unsubscribe"` is in `on.repository_dispatch.types`.
    - `test_watch_requests_workflow_passes_payload_via_env_not_inline`: the run step's `run` string contains no `${{`, and it references `"$SUBSCRIBER_ID"`. The step's `env` maps `EVENT_ACTION`, `COMPANY_ID` and `SUBSCRIBER_ID` to `${{ github.event.action }}`, `${{ github.event.client_payload.company_id }}` and `${{ github.event.client_payload.subscriber_id }}`.
    - Update `test_watch_requests_workflow_runs_watch_handler_with_event_args` accordingly. Its secret-name check must exclude the three payload env vars.

- [ ] **Step 2: Run them, expect failures.** Run `node --test worker/test/` and `.venv/bin/python -m pytest -p no:cacheprovider -q tests/test_workflows.py`. Expected: FAIL.

- [ ] **Step 3: Implement.**
  - `index.js`: generalize `computeSignature(message, secret)`.
  - `watch-requests.yml`: `types: [watch-ipo, unwatch-ipo, unsubscribe]`; the run line is `uv run --no-dev python -m ipo_watcher.watch_handler "$EVENT_ACTION" "$COMPANY_ID" "$SUBSCRIBER_ID"`, with the three payload vars under the step's `env:` alongside the secrets.
  - **Docs:**
    - `README.md`: replace the Resend setup section with Brevo. Covering: create a free account, verify your Gmail under Senders, create an API key, and set `BREVO_API_KEY`/`ALERT_FROM`/`ALERT_TO`. Add an "Adding friends and family" section: `uv run python -m ipo_watcher.subscribers add "Name" email` / `remove` / `list`, run locally with the D1 variables in `.env`; first run `add "Your Name" <ALERT_TO>` to set your display name. Add the spam-folder note, the "don't add anyone until IPO Guru confirms" note pointing to the spec's Risks, the required secrets list (`BREVO_API_KEY` replaces `RESEND_API_KEY`), and `wrangler deploy` for the Worker.
    - `CLAUDE.md`: update the `notifier.py` bullet (Brevo, three-way outcome, why Resend was dropped), the `db.py` table list (the four new tables; the old watch tables are frozen), the `watch_links.py` 3-part signing, the `watch_handler.py` subscriber/unsubscribe behaviour, the new `subscribers.py` module (module count is now eleven), the Config paragraph (`BREVO_API_KEY`; `ALERT_TO` identifies the owner), and a line in Design history pointing to the 2027-01-01 spec. Add the public-repo privacy rule: no subscriber email in workflow inputs, logs or dispatch payloads.

- [ ] **Step 4: Run all tests.** Run `node --test worker/test/` and `.venv/bin/python -m pytest -p no:cacheprovider -q tests`. Expected: all pass.

- [ ] **Step 5: Stage.** `git add worker/src/index.js worker/test/index.test.js .github/workflows/watch-requests.yml README.md CLAUDE.md tests/test_workflows.py`
