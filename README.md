# ipo-watcher

Watches SEBI's Public Issues filings (DRHP/RHP/Prospectus/Addenda/Corrigenda)
and emails an alert when a new one appears. Also polls live IPO
subscription data from IPO Guru (API v3) and sends follow-up email:
an alert when an open IPO's QIB subscription crosses 50×/100×/200× or its
total subscription crosses 50×/100×, and a one-time "opens for bidding
today" alert the day an IPO's application window actually opens. Emails
show figures only, never an estimate or prediction. Alerts can go to
several people (friends and family the owner adds), each with their own
watch list and unsubscribe link — see "Adding friends and family". IPO Guru stopped
publishing Grey Market Premium data, so the GMP features were removed on
2026-12-30.

IPO Data By IPO Guru — https://www.ipoguru.in

## Setup

    uv sync
    cp .env.example .env
    # edit .env with your Brevo API key (see below)

Email is sent via [Brevo](https://www.brevo.com)'s HTTP API, not SMTP.

1. Create a free Brevo account.
2. Under Senders, Domains & Dedicated IPs, Senders, add and verify your
   Gmail address as a sender.
3. Create an API key (SMTP & API, API Keys).
4. Set `BREVO_API_KEY`, `ALERT_FROM` (the verified Gmail) and `ALERT_TO`
   (your own address; it identifies you as the owner subscriber) in `.env`.

Mail from a free-mail sender can land in spam at first: ask recipients to
check the spam folder and mark it "not spam".

## Adding friends and family

Run these locally, with the Cloudflare D1 variables in `.env`:

    uv run python -m ipo_watcher.subscribers add "Name" friend@example.com
    uv run python -m ipo_watcher.subscribers remove friend@example.com
    uv run python -m ipo_watcher.subscribers list

- **Set your name first:** run `add "Your Name" <your ALERT_TO address>`
  once. `add` refuses anyone else until you do.
- **Add:** `add "Name" friend@example.com` emails the person a welcome
  message. Every email they get has a "Stop these emails" link.
- **Remove:** `remove friend@example.com` stops their emails.
- **List:** `list` shows every subscriber and whether they're active.
- **`--local`:** the CLI refuses to run without the D1 variables. `--local`
  (before the subcommand, e.g. `subscribers --local add ...`) uses a local
  SQLite file, for testing only.
- **Re-adding yourself:** if you accidentally unsubscribe yourself, re-run
  `add "Your Name" <your ALERT_TO address>` to come back.

**Do not add anyone until IPO Guru confirms in writing that this is allowed.**
See the Risks section of
`docs/superpowers/specs/2027-01-01-multi-subscriber-design.md`.

## Run once

    uv run python -m ipo_watcher.run

**Careful:** with the three Cloudflare D1 variables in your `.env` (which
the subscribers command needs), this runs against the **production**
database and emails every active subscriber, exactly like the scheduled
workflow. To experiment safely, blank those three variables (or use a
separate `.env`) so it falls back to a local SQLite file.

Check `logs/ipo_watcher.log` for what happened, and `data/pdfs/` for
downloaded documents. Filing/IPO data itself lives in Cloudflare D1 in
production (see "Database" below) or a local `data/ipo_watcher.db` file
when `CLOUDFLARE_ACCOUNT_ID`/`CLOUDFLARE_D1_DATABASE_ID`/
`CLOUDFLARE_API_TOKEN` aren't set.

The very first run against an empty database will discover SEBI's entire
recent Public Issues filing history (potentially hundreds of filings and
several GB of PDFs) and may take a while. Subsequent runs are fast since
only new filings are processed.

## Tests

    uv run pytest tests/ -v                 # Python suite
    node --test worker/test/*.test.js       # Cloudflare Worker

## Database: Cloudflare D1

Production data (companies, filings, IPO subscription history, notification/watch
state) lives in a Cloudflare D1 database, reached over its REST API via
`ipo_watcher/d1_connection.py` — not a file committed to this repo.
Without the three Cloudflare variables, local runs use a plain local
SQLite file instead. The test suite always does, even if your `.env` holds
the real credentials: `tests/conftest.py` blanks them (and `BREVO_API_KEY`)
before anything loads `.env`, and `tests/test_isolation.py` fails if the
suite could ever reach production D1 or hold a real Brevo key. Migrated off a git-committed
`data/ipo_watcher.db` on 2026-12-13 — see
`docs/superpowers/specs/2026-12-13-d1-database-migration-design.md` for
why (git pull friction, bad git hygiene for a binary file) and how (a
zero-code-change adapter, confirmed via a live spike against a real D1
database before building it).

## Deployment: GitHub Actions (live)

This project runs on two scheduled GitHub Actions workflows —
`.github/workflows/sebi-collector.yml` and `.github/workflows/gmp-poller.yml`
— not a manually-installed cron job. Both workflows share one concurrency
group (`ipo-watcher-db-write`), still load-bearing even with D1: D1
serializes individual SQL statements, but each statement is its own HTTP
call with no transaction across them, so the check-then-send-then-record
sequences this project relies on to avoid duplicate emails are not atomic
on their own — the concurrency group is what prevents two overlapping runs
from both passing the same check and both sending.

- **SEBI collector** — runs Mon/Wed/Fri at 9:00 AM IST (`30 3 * * 1,3,5` UTC
  in the workflow file), with `--skip-pdf-download` (ephemeral runners can't
  persist PDFs — run locally if you need the actual files).
- **IPO poller** (`gmp-poller.yml`, module `gmp_source`) — runs 10
  times/weekday across market hours, one IPO Guru v3 request per poll
  (about 220 of the free tier's 300 requests/month); see the workflow file
  for the exact times.

Required repo secrets: `BREVO_API_KEY`, `ALERT_FROM`, `ALERT_TO` (all three
workflows), `CLOUDFLARE_ACCOUNT_ID`/`CLOUDFLARE_D1_DATABASE_ID`/
`CLOUDFLARE_API_TOKEN` (all three workflows, including `watch-requests.yml`
below), plus `IPO_GURU_API_KEY` (poller only). The Cloudflare Worker (see
"Watch IPO" below) needs its own secrets, `WATCH_LINK_SECRET` and
`GITHUB_DISPATCH_TOKEN`, set with `wrangler secret put`. Trigger either workflow
manually via `workflow_dispatch` in the Actions tab to test without waiting
for the schedule.

Design/history: `docs/superpowers/specs/2026-10-25-github-actions-deployment-design.md`.

## Watch IPO

Every alert email carries a one-click watch (or unwatch, once already
watching) link for that IPO, signed for the person it was sent to, so
watching is per subscriber — one person's click never changes anyone
else's list. Every email also has a "Stop these emails" link; it opens a
confirm page (mail scanners follow links, so a plain click never
unsubscribes anyone), and Gmail's built-in unsubscribe button works too. Watching adds a once-daily digest email that keeps arriving until
the company's application window closes, plus a one-time email with the
real listing price (and gain %, once available) once it lists (dated, if it
arrives after listing day). Watching
an already-listed or already-closed company is rejected with an
explanatory email rather than silently doing nothing.

The one-click link is handled by a small Cloudflare Worker (free tier —
see the companion plan at
`docs/superpowers/plans/2026-12-05-watch-ipo-worker.md`), which is separate,
user-deployed infrastructure, not part of this repo's GitHub Actions setup.
It dispatches a `repository_dispatch` event that a third workflow,
`.github/workflows/watch-requests.yml`, picks up and runs through
`ipo_watcher/watch_handler.py` — sharing the same `ipo-watcher-db-write`
concurrency group as the two cron workflows above, and reading/writing the
same Cloudflare D1 database.

Two additional secrets are required once the Worker is deployed:
`WATCH_LINK_SECRET` (shared between this repo and the Worker, signs/verifies
the links) and `WATCH_WORKER_URL` (the deployed Worker's base URL). Design:
`docs/superpowers/specs/2026-12-05-watch-ipo-design.md`.

Deploy (or redeploy after changes) the Worker from `worker/` with
`wrangler deploy`. Worker tests: `node --test worker/test/*.test.js`.
