# ipo-watcher

Watches SEBI's Public Issues filings (DRHP/RHP/Prospectus/Addenda/Corrigenda)
and emails an alert when a new one appears. Also polls live Grey Market
Premium (GMP) data and sends three kinds of follow-up email: GMP first
becoming available or moving ≥3 percentage points, a one-time "opens for
bidding today" alert the day an IPO's application window actually opens,
and a GMP-based gain estimate included in the original filing alert once
GMP data exists — deliberately not labeled a "prediction," and always
shown with a disclaimer, per SEBI's PR No. 75/2026 advisory against
treating GMP as a listing-price indicator (see `ipo_watcher/scoring.py`).

## Setup

    uv sync
    cp .env.example .env
    # edit .env with your Resend API key (see below)

Email is sent via [Resend](https://resend.com)'s HTTP API, not SMTP. Sign up
for a Resend account using the same address as `ALERT_TO` (this project's
alert email has exactly one recipient), generate an API key, and set
`RESEND_API_KEY` in `.env`. Leave `ALERT_FROM` blank to use Resend's
`onboarding@resend.dev` test address — without a verified domain, that
address can only deliver to the email the Resend account itself was signed
up with, which is exactly `ALERT_TO` here.

## Run once

    uv run python -m ipo_watcher.run

Check `logs/ipo_watcher.log` for what happened, and `data/pdfs/` for
downloaded documents. Filing/GMP data itself lives in Cloudflare D1 in
production (see "Database" below) or a local `data/ipo_watcher.db` file
when `CLOUDFLARE_ACCOUNT_ID`/`CLOUDFLARE_D1_DATABASE_ID`/
`CLOUDFLARE_API_TOKEN` aren't set.

The very first run against an empty database will discover SEBI's entire
recent Public Issues filing history (potentially hundreds of filings and
several GB of PDFs) and may take a while. Subsequent runs are fast since
only new filings are processed.

## Database: Cloudflare D1

Production data (companies, filings, GMP history, notification/watch
state) lives in a Cloudflare D1 database, reached over its REST API via
`ipo_watcher/d1_connection.py` — not a file committed to this repo.
Local dev and the test suite always use a plain local SQLite file instead
(no Cloudflare config needed for either). Migrated off a git-committed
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
- **GMP poller** — runs 10 times/weekday across market hours, respecting IPO
  Guru's free-tier 10 requests/day cap; see the workflow file for the exact
  times.

Required repo secrets: `RESEND_API_KEY`, `ALERT_FROM`, `ALERT_TO` (both
workflows), `CLOUDFLARE_ACCOUNT_ID`/`CLOUDFLARE_D1_DATABASE_ID`/
`CLOUDFLARE_API_TOKEN` (all three workflows, including `watch-requests.yml`
below), plus `IPO_GURU_API_KEY` and the optional `GMP_MOVEMENT_THRESHOLD`
(poller only — leave unset for the 3.0 default). Trigger either workflow
manually via `workflow_dispatch` in the Actions tab to test without waiting
for the schedule.

Design/history: `docs/superpowers/specs/2026-10-25-github-actions-deployment-design.md`.

## Watch IPO

Every alert email carries a one-click watch (or unwatch, once already
watching) link for that IPO. Watching replaces the regular "GMP moved"
threshold alert with a once-daily digest email that keeps arriving until
the company's application window closes, plus a one-time email with the
real listing price (and gain %, once available) the day it lists. Watching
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
