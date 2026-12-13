# Migrate off the git-committed SQLite file to Cloudflare D1

## Intent and why

`data/ipo_watcher.db` is committed to git and re-committed by every workflow
run (`sebi-collector.yml`, `gmp-poller.yml`, `watch-requests.yml`) as the
project's only persistence mechanism — a deliberate "no server to maintain"
trick from the original design. It has an unintended cost: the user has to
`git pull` locally after every scheduled run to stay in sync, and a binary
SQLite file committed from three different workflows is unusual git hygiene
by any normal standard. The user asked directly to stop tracking the DB file
in git and asked for alternatives.

## Goals

- No database file committed to git, ever again, from any of the three
  workflows.
- The user never has to `git pull` to see fresh data — it lives somewhere
  queryable directly.
- Keep `ipo_watcher/db.py`'s public interface — all ~25 functions and every
  call site in `run.py`/`gmp_source.py`/`watch_handler.py` — byte-for-byte
  unchanged.
- Keep the full pytest suite (currently 270 tests) running exactly as it
  does today: fast, offline, no new dependencies, no behavior change.

## Non-goals

- Changing the watch/unwatch `repository_dispatch` architecture (the Worker
  could in principle write to D1 directly via a binding and skip
  `repository_dispatch` entirely — out of scope here; a possible future
  simplification, not part of this change).
- Performance tuning beyond matching current behavior.
- Migrating local dev/tests onto D1 — confirmed with the user: tests keep
  using local SQLite.

## Anti-goals

- A migration that silently drops or corrupts any row of real production
  data (companies, filings, GMP history, notification records, watch
  state).
- A design that requires touching `db.py`'s 25 functions or any of their
  callers — that defeats the entire point of doing this cleanly.

## Constraints

- Must work from GitHub Actions (Python, `uv run`), which cannot use a
  Cloudflare Workers binding (those only exist inside a Worker's runtime) —
  must call D1 over its REST API instead.
- The existing Cloudflare Worker (`worker/src/index.js`) is untouched by
  this change; it never talks to the database today and still won't.
- `db.py`'s every function already follows one exact pattern:
  `conn.execute(sql, params).fetchone()/.fetchall()`, `conn.executemany()`,
  `conn.executescript()`, dict-style `row["col"]` access, and an explicit
  `conn.commit()` after each write. Any replacement connection object must
  support exactly this surface.
- Free tier: D1's Workers Free plan caps database size at 500 MB (10 GB on
  Paid) and query result size at 50 MB — both are non-issues at this
  project's real data volume.

## Approaches considered

**1. Turso (libSQL)** — hosted, SQLite-wire-compatible. Smaller adapter
code than D1 (a near-drop-in Python client), but a new third-party vendor
account. Dropped per the user's explicit preference to stay inside the
Cloudflare account they already use for the Worker.

**2. Cloudflare D1** — same account as the existing Worker. No native
Python client; GitHub Actions calls D1's REST query API directly. More
adapter code than Turso would have needed, but one less vendor, and the
user picked this explicitly. **Chosen.**

**3. Keep SQLite, swap git for R2/S3 blob storage** — smallest conceptual
change, but every workflow still has to download-before-write and
upload-after, which is the same coordination problem git already has today
(two workflows racing). Dropped: doesn't actually remove the complexity,
just relocates it.

Within D1, two ways to wire it into `db.py`:

**A. A new adapter class** (`D1Connection`, in a new
`ipo_watcher/d1_connection.py`) implementing exactly the interface
`db.py` already calls — `execute`, `executemany`, `executescript`,
`commit`, dict-style rows — backed by HTTP calls to D1's REST API.
`db.connect()` picks this or real `sqlite3` based on whether Cloudflare
config is set. **Chosen** — confirmed via a live spike against a real D1
database (see "Spike findings" below) that D1's REST API supports every
behavior `db.py` depends on, so this adapter can be a true drop-in with
zero changes above it.

**B. Rewrite `db.py`'s functions to D1's native call shape** — touches
all 25 functions and every caller, for no benefit over A (identical SQL
either way). Dropped.

## Spike findings (verified live against a real D1 database, not guessed)

- `POST /accounts/{account_id}/d1/database/{database_id}/query` accepts a
  `sql` string that **can contain multiple semicolon-separated statements
  in one call** — confirmed: sending `CREATE TABLE ...; CREATE INDEX ...;`
  in one request returned `result: [ {...}, {...} ]`, one entry per
  statement. This means `executescript()` for the schema is a single HTTP
  call, no manual statement-splitting needed.
- `PRAGMA table_info(tablename)` works over this endpoint and returns the
  identical shape SQLite's Python driver does (`cid`, `name`, `type`,
  `notnull`, `dflt_value`, `pk`) — confirmed live. `_ensure_column`'s logic
  needs no changes.
- Real JSON numbers work as bound parameters (confirmed `18.4` sent and
  read back as a number, not a string, despite the API's documented schema
  saying `params` is "array of string") — no float-to-string conversion
  needed anywhere in `db.py`'s call sites.
- An ordinary multi-column `SELECT` (not just `PRAGMA table_info`) also
  comes back as an array of objects keyed by column name — confirmed via
  the same spike's Test D (`SELECT * FROM spike_test` →
  `results: [{"id":1,"name":"Acme","amount":18.4}]`). This is the
  behavior `db.py`'s dict-style `row["col"]` access depends on everywhere
  (e.g. `get_latest_gmp_pct`, `get_unnotified_filings`), not just in the
  one PRAGMA call site.
- `result[i].meta.last_row_id` and `result[i].meta.changes` map directly
  onto `cur.lastrowid` and `cur.rowcount`.
- Foreign keys are enforced by default in D1 (not configurable, not
  optional) — the existing `conn.execute("PRAGMA foreign_keys = ON")` in
  `db.connect()` becomes a no-op for the D1 backend.
- Not tested in the spike (left to the builder, low-risk): `executemany`'s
  exact call shape (D1's REST API documents a `batch` array of
  `{sql, params}` objects for this; a simple per-tuple loop of individual
  `/query` calls is an acceptable fallback given `mark_notified` — the only
  caller — handles at most a handful of filing ids per run).

## What's decided

- **Backend selection**: `ipo_watcher/config.py` gains
  `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_D1_DATABASE_ID`,
  `CLOUDFLARE_API_TOKEN` (all optional, default `""`, same
  empty-string-means-unset pattern as every other config var).
  `db.connect()` uses the D1 adapter when all three are set, otherwise
  real `sqlite3` — so local dev and the pytest suite (which never set
  these) are completely unaffected, and only GitHub Actions (which will
  have them as repo secrets) uses D1.
- **New file**: `ipo_watcher/d1_connection.py` — the `D1Connection`
  adapter class, isolated from `db.py` entirely. Uses `requests`
  (`requests==2.32.3`, already a direct project dependency used in
  `downloader.py`/`sebi_source.py`/`gmp_source.py`/`notifier.py` — no new
  dependency needed), sending `Authorization: Bearer {CLOUDFLARE_API_TOKEN}`
  on every call to
  `https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}/d1/database/{CLOUDFLARE_D1_DATABASE_ID}/query`.
  `connect(db_path)` keeps its existing signature; the D1 branch simply
  ignores `db_path`. `D1Connection.commit()` is a no-op — D1's REST API
  applies each HTTP call immediately (no cross-call transaction to
  commit), and every `db.py` function already does one `execute`/
  `executemany` immediately followed by `commit()`, so there's no case
  needing atomicity across multiple round trips.
- **Git**: `data/ipo_watcher.db` is removed from git tracking
  (`git rm --cached`), and the `.gitignore` exception line
  (`!data/ipo_watcher.db`) is removed. A final local copy stays on the
  user's machine as a backup, untracked.
- **Workflows**: the "Commit and push database changes" step is deleted
  entirely from all three workflow files (`sebi-collector.yml`,
  `gmp-poller.yml`, `watch-requests.yml`) — there's no file to commit
  anymore. All three gain the three new Cloudflare secrets in their run
  step's `env:` block.
- **Concurrency group**: `ipo-watcher-db-write` stays in all three
  workflows unchanged. Cloudflare's own D1 documentation states each
  database is single-threaded and processes one query at a time, so D1
  serializes concurrent writes safely on its own regardless of this
  group — it's now a harmless, zero-cost safety net rather than a load-
  bearing requirement. Removing it is a possible future cleanup, not part
  of this change. (`permissions: contents: write` in each workflow, which
  exists only to support the git commit/push step, is similarly left
  as-is — harmless either way, tightening it is an optional future
  cleanup.)
- **One-time data migration** (hand-off to the user, same pattern as the
  Worker's Cloudflare account steps): dump the real `data/ipo_watcher.db`
  to a `.sql` file (`sqlite3 data/ipo_watcher.db .dump`), strip the
  transaction-wrapper lines D1's docs say to remove, create the real D1
  database (`wrangler d1 create ipo-watcher`), import
  (`wrangler d1 execute ipo-watcher --remote --file=...`), then create a
  Cloudflare API token scoped to **the account the real D1 database and
  Worker actually live in** (same account-mismatch pitfall hit during the
  spike — confirm with `wrangler whoami` first), and add
  `CLOUDFLARE_ACCOUNT_ID`/`CLOUDFLARE_D1_DATABASE_ID`/
  `CLOUDFLARE_API_TOKEN` as the three new GitHub repo secrets, used by all
  three workflows.
- **Error handling**: on a D1 API error (`success: false`) or an HTTP/
  network failure, `D1Connection` raises an exception, using the raw
  response body as the message (the spike didn't exercise an actual
  failure case, so the exact error JSON shape isn't pinned — parsing
  whatever comes back is sufficient) — matching the existing behavior
  where an unhandled DB error propagates out of `main()` and fails the
  workflow run, exactly as a `sqlite3` error would today. No new retry
  logic.

## What's left to the builder

- The exact `executemany` implementation (D1's REST API documents a
  `batch` array of `{sql, params}` objects; a simple per-tuple loop of
  individual `/query` calls is an equally acceptable fallback —
  `mark_notified` is the only caller and handles small batches).
- HTTP timeout value for calls to D1's API (match the project's existing
  convention — `notifier.py` uses `timeout=30` for Resend).
- The exact `.sql` dump cleanup steps for the one-time import (documented
  in Cloudflare's own D1 import guide: remove `BEGIN TRANSACTION`/`COMMIT`
  and any `CREATE TABLE _cf_KV (...) WITHOUT ROWID` line if present).

## Migration cutover sequencing (decided)

**Freeze then cut over.** All three workflows are temporarily disabled
(comment out or remove their `schedule:` triggers, keep `workflow_dispatch`
for manual testing) before the one-time dump/import runs. Once the data has
landed in D1 and the `D1Connection`/config code is merged, the three
Cloudflare secrets are added and the workflows' schedules are re-enabled —
one coordinated cutover, zero risk of a scheduled run silently forking onto
a fresh, empty D1 database while the import is still in progress.
