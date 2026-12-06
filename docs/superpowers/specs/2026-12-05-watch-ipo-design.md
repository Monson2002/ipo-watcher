     # Watch IPO — Design

> Written up per `docs/superpowers/brainstorming`'s full process (this is
> architectural: new inbound channel, new external service, new DB
> tables, changes across every existing alert type). Approved
> conversationally section-by-section before being written down here —
> see the conversation this spec came from for the full back-and-forth;
> this doc is the result, not a transcript.

## Intent and why

Today, a user who gets a filing alert has no way to say "I care about
this one specifically." They either get the generic alerts everyone
gets (GMP moved ≥3pp, application window opens) or nothing. "Watch IPO"
lets them flag a company from inside the email itself, after which they
get a daily status email for it until its application window closes,
and a one-time email the day it actually lists, with the real listing
price — a tighter, opt-in relationship with specific IPOs instead of
the ambient always-on alerts.

## Goals

- A one-click "Watch this IPO" link in every alert email (filing alert,
  GMP-update alert, application-open alert), hidden once a company is
  already watched.
- A matching one-click "Stop watching" link, shown in its place.
- Daily digest email per watched company (GMP%, days to close) until
  its application window closes — genuinely daily, not "whenever GMP
  moves."
- A one-time listing-day email for watched companies, with the real
  listing price and listing gain %, once IPO Guru reports `is_listed`.
- All of this with **zero new infrastructure to maintain** beyond one
  free Cloudflare Worker the user deploys once.

## Non-goals

- Watching via anything other than clicking a link in an email (no web
  UI, no CLI command to watch a company).
- Un-sending or editing emails already sent.
- Any change to the *existing* "GMP moved ≥3pp" alert's behavior for
  companies that are **not** watched — it keeps firing exactly as today.
- A general-purpose user-preferences system. This is one feature, one
  table, one flip (watching or not) per company.

## Anti-goals (would make this a failure even if it "works")

- A false "watch" (triggered by an email security scanner prefetching
  the link, not the user clicking it) being expensive or hard to undo.
  It must be a non-event: a couple of unwanted daily emails, fixed in
  one more click.
- Any new credential living in a less secure place than it needs to
  (the GitHub token that lets the Worker mark a company watched must
  never be able to do anything else to the repo).
- Silent failure. If the Worker can't reach GitHub, or the GitHub token
  has expired, the user should see an error page, not a confirmation
  page for something that didn't happen.

## Constraints

- No new server for *this project's own code* to run — `ipo-watcher`
  stays "SQLite + GitHub Actions + Resend, no server to maintain"
  (`CLAUDE.md`). The one piece of new infrastructure (Cloudflare
  Workers) runs on Cloudflare's platform, not this project's.
- Must stay genuinely free at this project's traffic (a handful of
  clicks a day, nowhere near Workers' 100k free requests/day).
- `gmp_snapshots` is already a deployed table (since 2026-10-25) — any
  new column on it needs `db._ensure_column`, not a bare `SCHEMA` edit
  (learned the hard way in the application-open-alert work; see
  `CLAUDE.md`'s note on this).
- A plain email link is always a GET request — there is no way to make
  "click a link" require a second confirming action from *inside the
  email itself* (that's exactly what led to this design, see Approaches
  below).

## Approaches considered (for "how does the click register")

Three were compared in conversation; recapping the decision for the
written record:

1. **GitHub Issue link** (`.../issues/new?title=...`) — zero new
   infrastructure or credentials, but requires a second click (pressing
   "Submit new issue" on GitHub's own page). **Rejected**: the user
   wants a genuine one-click-in-the-email experience, not a redirect to
   a form.
2. **Cloudflare Worker webhook** — a GET to a small serverless function
   that calls GitHub's `repository_dispatch` API directly, no
   confirmation page. True one-click. Real cost: email security
   scanners (Outlook Safe Links, Gmail's link proxy, corporate malware
   scanners) prefetch every link in an email, which would be
   indistinguishable from a real click — a false-positive watch is a
   real, accepted possibility, mitigated by making it cheap and
   reversible (see Anti-goals). New infrastructure: one Cloudflare
   account (free), one Worker, two secrets stored there. **Selected.**
3. **Email-reply parsing** (`mailto:` link + an inbox poller) — same
   two-click UX as option 1 (compose, then still have to hit Send), for
   the added cost of giving this project read access to the user's
   actual personal inbox (IMAP/Gmail API credentials) — the largest
   trust surface of the three, for no UX gain. **Rejected.**

## Architecture

```
Email (Resend)
  │ signed link: https://<worker>.workers.dev/watch?company_id=42&sig=...
  ▼
Cloudflare Worker (free tier)
  │ verifies sig, then POSTs
  ▼
GitHub repository_dispatch API (event_type: watch-ipo / unwatch-ipo)
  │ triggers
  ▼
.github/workflows/watch-requests.yml
  │ runs ipo_watcher.watch_handler, which updates
  ▼
watched_companies table → committed back to data/ipo_watcher.db
```

Everything downstream of the Worker reuses this project's existing
shape exactly: a GitHub Actions workflow, in the same
`ipo-watcher-db-write` concurrency group as the other two workflows, that
runs a small Python entrypoint and commits the DB.

## Data model (`db.py`)

Two new tables, both brand-new (not existing tables, so a plain `SCHEMA`
addition is safe — no `_ensure_column` needed for these):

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

`gmp_snapshots` gains two more nullable columns — **this one is an
existing deployed table**, so this needs
`db._ensure_column(conn, "gmp_snapshots", "listing_price", "REAL")` and
the same for `listing_gain_percent`, exactly like `open_date`'s
precedent:

```sql
-- added via _ensure_column, not a bare SCHEMA edit:
listing_price        REAL
listing_gain_percent REAL
```

New `db.py` functions (all following this file's existing
naming/signature conventions): `add_watch(conn, company_id)` (`INSERT
OR IGNORE`, idempotent against a double-click), `remove_watch(conn,
company_id)` (plain `DELETE`, idempotent if never watched),
`is_watching(conn, company_id) -> bool`, `get_watched_company_ids(conn)
-> list[int]`, `has_sent_watch_digest_today(conn, company_id, date) ->
bool`, `record_watch_digest_notification(conn, company_id, date)`,
`has_notified_listing_day(conn, company_id) -> bool`,
`record_listing_day_notification(conn, company_id)`. `record_gmp_snapshot`
gains two more optional kwargs, `listing_price=None,
listing_gain_percent=None`, written straight through to the new columns.

## `gmp_source.py` changes

`GmpRow` gains `listing_price: float | None = None` and
`listing_gain_percent: float | None = None`, parsed from `entry["listing_price"]`
and `entry["listing_gain_percent"]` — both confirmed present under these
exact key names in IPO Guru's real v2 response during the 2026-10-25 v2
migration (see `CLAUDE.md`'s design-history note listing them among the
"fifteen fields this project has no use for" at the time; they're no
longer unused as of this feature). Parsed the same defensive way as
`gmp_rupees` (try/except float coercion, `None` on anything malformed
or missing).

`poll_gmp_snapshots` gains a second detection alongside the existing
`opens_today` one, restricted to watched companies:

```python
watched_ids = set(db.get_watched_company_ids(conn))
...
listed_today = []
listed_today_company_ids = set()
for row in rows:
    ...
    if (
        company_id in watched_ids
        and row.is_listed
        and row.listing_price is not None  # retry until the real price exists
        and company_id not in listed_today_company_ids
        and not db.has_notified_listing_day(conn, company_id)
    ):
        listed_today.append({
            "company_id": company_id, "company_name": row.company_name,
            "gmp_pct": row.gmp_pct, "listing_price": row.listing_price,
            "listing_gain_percent": row.listing_gain_percent,
        })
        listed_today_company_ids.add(company_id)
    db.record_gmp_snapshot(..., listing_price=row.listing_price, listing_gain_percent=row.listing_gain_percent)
```

**Design decision, confirmed:** the listing-day email retries until a
real price is available, rather than firing once on the `is_listed`
transition with a placeholder. `is_listed` and `listing_price` can
become true/non-null on different polls (IPO Guru doesn't necessarily
populate the price the instant a stock lists) — gating the send on
`row.listing_price is not None` means every poll keeps checking,
silently, until both are true, then sends exactly once and never
again (`has_notified_listing_day` is still the only dedup needed —
no separate "transition" tracking required, since the gate itself
only becomes true once, durably). `listed_today_company_ids` still
guards against two entries for the same company in one poll response,
same reasoning as `opens_today`'s per-poll set. **Accepted limitation**,
same category as the application-open alert's "no GMP data yet" caveat:
if IPO Guru never populates `listing_price` for some IPO, that company
never gets a listing-day email at all — no code can fix a permanent gap
in upstream data.

`poll_gmp_snapshots`'s result dict gains a `"listed_today"` key (empty
list when nothing transitioned this poll).

## `run.py` changes

- `send_listing_day_alerts(rows)` — thin wrapper to
  `notifier.send_listing_day_alert(rows)`, matching
  `send_application_open_alerts`'s existing pattern exactly.
- `send_watch_rejected(company_name, reason)` — thin wrapper to
  `notifier.send_watch_rejected_email(company_name, reason)`, called
  from `watch_handler.py` (see below) when a watch request comes in for
  an already-listed or already-closed company.
- `send_watch_digest(conn)` — new, modeled on `send_gmp_update_alerts`'s
  shape:

```python
def send_watch_digest(conn):
    today = datetime.datetime.now(config.IST).date().isoformat()
    rows = []
    for company_id in db.get_watched_company_ids(conn):
        is_listed = db.get_latest_is_listed(conn, company_id)
        close_date = db.get_latest_close_date(conn, company_id)
        if is_listed or (close_date is not None and close_date < today):
            continue  # done watching; listing-day alert or silence takes over
        if db.has_sent_watch_digest_today(conn, company_id, today):
            continue
        gmp_pct = db.get_latest_gmp_pct(conn, company_id)
        if gmp_pct is None:
            continue  # nothing to report yet; try again next poll
        company_row = conn.execute("SELECT name FROM companies WHERE id = ?", (company_id,)).fetchone()
        rows.append({
            "company_name": company_row["name"], "gmp_pct": gmp_pct,
            "close_date": close_date,
            "prediction_text": scoring.format_prediction(scoring.predict_listing_gain(gmp_pct)),
        })
    if rows:
        ok = notifier.send_watch_digest_email(rows)
        if ok:
            for r in rows:
                # looked up again by name would be wrong on a collision;
                # keep company_id alongside gmp_pct in the row dict instead
                ...
            return True
        return False
    return True
```

(The builder should carry `company_id` through each row dict so the
post-send recording loop doesn't need a second name-based lookup —
noted here, not fully spelled out in this pseudocode.)

**Design call (mine): record `watch_digest_notifications` only after a
successful send**, not unconditionally like the older `gmp_notifications`
baseline does. This matches the two most recently hardened tables in
this codebase (`application_open_notifications`,
`listing_day_notifications`) rather than the older pattern — a failed
digest send is naturally self-healing the next day regardless (the
digest date just advances), so there's no reason to risk a company
going permanently unnotified over one bad send.

**Design call (mine): call `send_watch_digest` unconditionally on every
poll**, not just "the first of the day" — the earlier conversation said
"the first of the 10 daily runs," but the actual mechanism is simpler
and more robust than picking a specific run: `has_sent_watch_digest_today`
is itself the gate. Whichever poll happens to run first on a given day
sends it; every later poll that same day is a no-op. This also means a
skipped/failed early-morning run doesn't lose the digest for the day —
a later poll just picks it up.

`gmp_source.main()` gains the `listed_today`/`send_watch_digest` wiring,
in the same shape as the existing `opens_today` block:

```python
listed_today = poll_result.get("listed_today") or []
if listed_today:
    if _run.send_listing_day_alerts(listed_today):
        for row in listed_today:
            db.record_listing_day_notification(conn, row["company_id"])
    else:
        ok = False
if not _run.send_watch_digest(conn):
    ok = False
```

## `notifier.py` changes

Two more builder trios, matching the existing three exactly in style
(plain text + HTML, `_send_email`'s shared True/False contract,
`scoring.DISCLAIMER` included anywhere GMP% is shown):

- `build_listing_day_subject/body/html`, `send_listing_day_alert(rows)`.
  Each row: `company_name`, `gmp_pct` (last pre-listing GMP%),
  `listing_price`, `listing_gain_percent`. `listing_price` is never
  `None` here (the detection logic gates the send on it being
  available), but `listing_gain_percent` could independently still be
  missing — rendered as "gain % not yet available" in that one case,
  same fallback-text pattern the application-open work established for
  optional fields.
- `build_watch_digest_subject/body/html`, `send_watch_digest_email(rows)`.
  Each row: `company_name`, `gmp_pct`, `close_date`, `prediction_text`.
  Subtitle/subject along the lines of "Daily watch update: N IPO(s)."
- `send_watch_rejected_email(company_name, reason)` — a single-company
  email (no `rows` list, no HTML card loop, since it's always exactly
  one company), subject like "IPO Watcher: can't watch {company_name}",
  body "{company_name} can't be watched: {reason}." Still goes through
  `_send_email` like every other builder here.

**Watch/unwatch links across the three existing builders.** Each row
passed into `build_email_html`/`build_gmp_update_html`/
`build_application_open_html` gains a `watch_link_html` fragment
(pre-rendered by the caller in `run.py`, not computed inside `notifier.py`,
since `notifier.py` has no DB access and shouldn't need one) — either a
"👁 Watch this IPO" link or a "🔕 Stop watching" link, built from a new
small module:

```python
# ipo_watcher/watch_links.py
def build_watch_url(company_id): ...   # action="watch"
def build_unwatch_url(company_id): ...  # action="unwatch"
```

using `hmac.new(config.WATCH_LINK_SECRET.encode(), f"{action}:{company_id}".encode(), hashlib.sha256).hexdigest()`
(truncated, e.g. first 16 hex chars, to keep the URL short) as the `sig`
query param, and `config.WATCH_WORKER_URL` as the base. `run.py`'s three
alert-building call sites each check `db.is_watching(conn, company_id)`
per row and attach the appropriate link before handing rows to
`notifier`.

## Cloudflare Worker (deployed by the user, not by this repo's CI)

Two routes, `GET /watch` and `GET /unwatch`, each taking `company_id`
and `sig` query params:

1. Recompute the expected `sig` the same way `watch_links.py` does,
   using a `WATCH_LINK_SECRET` stored as a Worker secret (identical
   value to `config.py`'s copy — the user sets this once in both
   places).
2. If it doesn't match: return a plain "Invalid or expired link" page,
   do nothing else.
3. If it matches: `POST` to
   `https://api.github.com/repos/Monson2002/ipo-watcher/dispatches`
   with `Authorization: Bearer <GITHUB_DISPATCH_TOKEN>` (a second Worker
   secret — a fine-grained GitHub PAT scoped to just this repo, with
   only the permissions `repository_dispatch` needs), body
   `{"event_type": "watch-ipo" | "unwatch-ipo", "client_payload":
   {"company_id": <id>}}`.
4. If that call fails (bad/expired token, GitHub outage): return a
   plain error page — **never** a success page for something that
   didn't happen (see Anti-goals).
5. If it succeeds: return a small confirmation page ("You're now
   watching..." / "You've stopped watching...").

This token (`GITHUB_DISPATCH_TOKEN`) lives **only** in Cloudflare — it
is never a GitHub Secret, since GitHub Actions itself doesn't need it
(it already trusts its own events natively); it exists solely so the
Worker, an outside caller, can tell GitHub "fire this event."

## New GitHub Actions workflow

`.github/workflows/watch-requests.yml`, triggered by
`repository_dispatch` for `watch-ipo`/`unwatch-ipo`, same
`ipo-watcher-db-write` concurrency group as the other two workflows (so
it never races the collector or poller's own DB commits), running a new
small entrypoint:

```python
# ipo_watcher/watch_handler.py
def main(event_type, company_id):
    from . import run as _run

    conn = db.connect(config.DB_PATH)
    db.init_db(conn)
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
    conn.close()
```

**Design decision, confirmed:** clicking "Watch" on a company that's
already listed or past its application close date (a stale email, or a
scanner-prefetch on an old alert) is **not** a silent no-op — it sends
one explanatory email instead ("Can't watch X: it's already listed" /
"...its application window closed on <date>"), via a new
`run.send_watch_rejected(company_name, reason)` wrapper →
`notifier.send_watch_rejected_email(company_name, reason)` (a single-row
email, not a batched-`rows` builder like the others, since this is
always exactly one company per click). No row is ever added to
`watched_companies` in this case. `unwatch-ipo` needs no equivalent
check — removing a row that was never added (or belongs to an
already-resolved company) is already a harmless no-op.

reading `github.event.action` (which equals the `event_type` string
sent) and `github.event.client_payload.company_id` as CLI args, then
committing `data/ipo_watcher.db` with `if: always()`, matching the other
two workflows' commit step exactly.

## New config (`config.py` / `.env.example`)

- `WATCH_LINK_SECRET` — required once this feature ships; a random
  string the user generates once and pastes into both `.env`/GitHub
  Secrets *and* the Cloudflare Worker's secrets.
- `WATCH_WORKER_URL` — the deployed Worker's base URL (e.g.
  `https://ipo-watcher-watch.<subdomain>.workers.dev`), not a secret,
  just not knowable until after the one-time Cloudflare deploy.

## What's left to the builder

- Exact copy/wording for the daily digest and listing-day email bodies
  (follow the existing three builders' tone and structure; no new
  conventions needed).
- The Worker's exact HTML for its confirmation/error pages (plain,
  unstyled is fine — nobody spends more than a second looking at it).
- The precise fine-grained PAT scopes `GITHUB_DISPATCH_TOKEN` needs
  (minimal — `repository_dispatch` requires repo-level access; confirm
  the exact permission checkboxes against GitHub's current fine-grained
  token UI during implementation, since this detail has shifted
  before).
- `watch_links.py`'s exact signature-truncation length and whether to
  add an expiry/timestamp component to the signed payload (a judgment
  call between "simpler, links never expire" and "slightly more secure,
  links eventually go stale" — simpler is fine for this project's
  threat model, but flagging it as a real choice, not an oversight).
