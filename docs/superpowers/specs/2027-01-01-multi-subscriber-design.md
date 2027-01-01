# Multiple Subscribers (Friends and Family) via Brevo — Design

**Date:** 2027-01-01
**Status:** Approved 2027-01-01 and implemented the same day (see "Changes during implementation" at the end).
**Builds on:** `2026-12-30-ipo-guru-v3-subscription-alerts-design.md` (current alerts), `2026-12-05-watch-ipo-design.md` (watch links, Worker, digest), `2026-12-13-d1-database-migration-design.md` (D1).

## Why

ipo-watcher emails exactly one person today (`ALERT_TO`). The user wants **friends and family** to get the alerts too, **each with their own watch list**: their own one-click watch/unwatch links, their own daily digest and their own listing-day emails. The user adds and removes people personally. There is no public sign-up. It must **stay free**, and the user has **no domain**.

## Decisions made with the user (2027-01-01)

- **Who:** friends and family, added by the user. No self-service sign-up, no sign-up page, no email verification flow.
- **Scope:** **per-person watching** (option B), not "everyone gets the same alerts and only the owner can watch".
- **Email provider:** move from **Resend to Brevo's free plan**. Without a verified domain, Resend only delivers to the account owner. Brevo delivers to anyone for free, with a 300 emails/day cap. The user accepts these consequences:
  - the visible sender address is rewritten by Brevo (e.g. `…@t-sender-sib.com`), because Brevo can't authenticate a `gmail.com` sender;
  - first emails may land in spam until each person marks them "not spam";
  - free-plan emails carry a "Sent with Brevo" footer.

## Goals

1. A `subscribers` list. The owner is subscriber #1, and existing watches move to the owner.
2. Every alert that goes to "everyone" today goes to every **active** subscriber, each copy with that person's own signed watch/unwatch links: new filings, bidding opens today, subscription threshold crossings.
3. Watch-driven emails become per person: the daily watch digest goes to each person for the IPOs *they* watch; the listing-day email goes to each person watching that IPO; watch-rejected goes to the person who clicked.
4. A signed **unsubscribe** link in every email.
5. A **welcome email** when the owner adds someone.
6. The owner adds, removes and lists subscribers with **a local command**. Email addresses never pass through the public repo, GitHub Actions inputs or logs.
7. Email goes through Brevo's transactional API.

## Non-goals

- A sign-up page, self-service subscribe, or double opt-in.
- Per-person preferences (e.g. "only threshold alerts"). Everyone gets every alert type.
- A domain, a paid Brevo plan, or any other paid service.
- Changing what the alerts contain, beyond the per-person links and the unsubscribe footer.
- Deleting or dropping the old single-user watch tables in D1. They're left in place as frozen history, the same policy as `gmp_snapshots`.

## Anti-goals (failure even if it "works")

- **Any subscriber email address appearing in the public repo, a workflow input, an Actions log or a committed file.** The repo `Monson2002/ipo-watcher` is public, so its Actions logs and `workflow_dispatch` inputs are public.
- One person's watch/unwatch click changing someone else's watch list.
- A link for one person that works for another, i.e. a forged or altered `subscriber_id` accepted by the Worker.
- An unsubscribed person still receiving email.
- Links in already-sent emails breaking at cutover.
- Going over Brevo's 300/day cap through a design that fans out unnecessarily.

## Constraints

- **Privacy:** the repo is public. Subscriber emails live only in D1 (`subscribers`) and in the owner's local shell. The Worker → GitHub `repository_dispatch` payload carries `subscriber_id` (an integer), never an email. Code must never log a recipient address. Brevo error bodies are logged, so redact or omit addresses there.
- **Brevo free plan:** 300 emails/day, no monthly pool. Transactional API: `POST https://api.brevo.com/v3/smtp/email`, header `api-key`. It supports `messageVersions` (up to 1,000 per request), but the docs disagree on whether `htmlContent`/`textContent` can vary per version. Sender: the owner's Gmail, verified as a single sender in Brevo (no domain authentication possible).
- **D1:** each statement is its own HTTP call with no transactions. New tables use `CREATE TABLE IF NOT EXISTS`. A new column on an existing table needs `_ensure_column`. A `UNIQUE` constraint can't be changed on an existing table, so per-person versions of the watch tables are **new tables**.
- **Concurrency:** the new `subscriber` actions ride the existing `ipo-watcher-db-write` concurrency group (via `watch-requests.yml`). The local management command runs outside it. That's acceptable: it only inserts or updates `subscribers`, which no cron step writes.
- **Record only after a successful send** stays the rule for every tracked email.

## Approaches considered

- **Email delivery without a domain:**
  - **Brevo free (chosen):** 300/day, works without a domain, and only `_send_email` changes. Costs a rewritten sender, early spam-folder risk, and a Brevo footer.
  - **Telegram bot:** free, with per-person buttons that need no signed links. Rejected because it's a new channel and would rewrite the whole notification layer.
  - **Gmail SMTP:** rejected. It was abandoned on 2026-10-31 because Gmail dropped connections from GitHub Actions runners.
  - **A free volunteer-run subdomain to satisfy Resend:** rejected. Approval is slow or uncertain and depends on a third party.
- **Scope:** **per-person watching (chosen by the user)** vs. **everyone gets the owner's alerts and only the owner can watch**. The second was smaller and was the assistant's recommendation. The user chose per-person watching.
- **Adding people:**
  - **Local command writing to D1 directly (chosen).**
  - A `workflow_dispatch` form is rejected: its inputs and logs are public on this public repo, which would expose friends' emails.
  - Editing D1 by hand in the Cloudflare console is rejected as error-prone, and it gives no validation.

## Design

### Data

New tables (all `CREATE TABLE IF NOT EXISTS`):

| table | columns | notes |
|---|---|---|
| `subscribers` | `id` PK AUTOINCREMENT, `email` TEXT NOT NULL UNIQUE, `name` TEXT, `active` INTEGER NOT NULL DEFAULT 1, `created_at` TEXT NOT NULL, `unsubscribed_at` TEXT | email stored lower-cased and trimmed |
| `subscriber_watches` | `id`, `subscriber_id` FK, `company_id` FK, `watched_at`, `UNIQUE(subscriber_id, company_id)` | replaces `watched_companies` |
| `subscriber_watch_digest_notifications` | `id`, `subscriber_id`, `company_id`, `digest_date`, `notified_at`, `UNIQUE(subscriber_id, company_id, digest_date)` | replaces `watch_digest_notifications` |
| `subscriber_listing_day_notifications` | `id`, `subscriber_id`, `company_id`, `notified_at`, `UNIQUE(subscriber_id, company_id)` | replaces `listing_day_notifications` |

Tracking that stays **global**, because everyone gets these together: `filings.notified_at`, `application_open_notifications`, `subscription_threshold_notifications`.

**The owner is the subscriber whose email equals `config.ALERT_TO`** (lower-cased), found by email, never by `MIN(id)` or by assuming id `1`. This holds even if someone else was added first. *(My call.)*

**Owner seed and one-time migration in `init_db`:** whenever `config.ALERT_TO` is set:
1. `INSERT OR IGNORE` the owner (`ALERT_TO`, name `"Owner"`). This is one cheap statement per run.
2. **Only while the `migrations` marker `owner_watch_copy` is absent** (superseded the original `rowcount == 1` gate; see "Changes during implementation"), copy every `watched_companies` row into `subscriber_watches` for the owner.
3. In the same case, copy `watch_digest_notifications` and `listing_day_notifications` rows the same way, so the owner isn't re-sent today's digest or an already-sent listing-day email.

Steps 2–3 run until they succeed once: the marker is written after the copies, so a run that fails midway retries, and a watch the owner removes later is never brought back. `ALERT_TO` is already set in all three workflows. If it's unset, the seed is skipped and nothing else breaks.

**A new subscriber starts with an empty watch list.** They get the broadcast emails immediately, and no digest until they watch something. This is intended: nobody gets auto-watched. *(My call.)*

### Managing subscribers (local command)

`uv run python -m ipo_watcher.subscribers add "<name>" <email>` / `remove <email>` / `list`, run by the owner with the production Cloudflare D1 variables in their local `.env`, so `db.connect` picks D1. It exits with an error if `ALERT_TO` is empty, so the owner is always seeded before anyone else is added. *(My call.)*
- **`add`:** validates the email shape, lower-cases it, and inserts it. If the email exists but is inactive, it reactivates it. It prints `added #<id>` / `reactivated #<id>`.
- **`remove`:** sets `active = 0` and `unsubscribed_at`. It doesn't delete, so watch history and dedup rows stay consistent.
- **`list`:** prints id, name, email, active. This is a local terminal only, never CI.
- **Welcome email** (requested by the owner, 2027-01-01): `add` sends one to the new person, or to a reactivated one, through the same Brevo send, so the local `.env` needs `BREVO_API_KEY` and `ALERT_FROM`.
  - Content: who added them (the owner's name, from `subscribers.name` of the owner), what they'll get (new filings, bidding-opens-today, QIB/Total subscription crossings, plus a daily digest and listing-day email for IPOs they watch), how to watch (the "Watch this IPO" link in any alert), a line asking them to check spam and mark the email "not spam", their unsubscribe link, and the credit line.
  - The person is added even if the welcome send fails. The command prints `added #<id> (welcome email failed: <reason>)`, and it's not retried or tracked. *(My call: it's a one-off and the owner can simply tell them.)*

### Links (signing and the Worker)

- **Watch/unwatch signature message:** `f"{action}:{company_id}:{subscriber_id}"`. URL: `{WATCH_WORKER_URL}/{action}?company_id=…&subscriber_id=…&sig=…`. Same HMAC-SHA256 as today, first 16 hex characters.
- **Unsubscribe:** message `f"unsubscribe:{subscriber_id}"`, URL `{WATCH_WORKER_URL}/unsubscribe?subscriber_id=…&sig=…`.
  - **A GET only shows a page with a "Stop these emails" button. A POST to the same URL does the unsubscribe.** Reason: mail scanners and link prefetchers follow links in emails, especially ones in the spam folder. A plain GET would silently drop friends, and only the owner could add them back. Watch/unwatch stay one-click GETs as today, because a stray watch is harmless and reversible. *(My call.)*
  - Emails also carry `List-Unsubscribe: <that URL>` and `List-Unsubscribe-Post: List-Unsubscribe=One-Click` headers. Gmail's built-in unsubscribe button then POSTs to the same endpoint, and these headers help keep the emails out of spam. *(My call.)*
- **Links never expire,** same as today. *(My call.)*
- **Legacy links** (already in inboxes): signed `f"{action}:{company_id}"` with no `subscriber_id`. The Worker still accepts them and dispatches with **no** `subscriber_id`, and the handler treats a missing id as the owner. This keeps every link already in the owner's inbox working. Only the owner ever received legacy links.
- **Worker** (`worker/src/index.js`): handles `/watch`, `/unwatch` and `/unsubscribe`. It validates that `subscriber_id` is digits when present, and checks the signature against the 3-part message, or the 2-part legacy message when `subscriber_id` is absent. It dispatches `repository_dispatch` with `event_type` in `watch-ipo` / `unwatch-ipo` / `unsubscribe` and `client_payload: {company_id?, subscriber_id?}`. The responses are "You're now watching this IPO." / "You've stopped watching this IPO." / "You've been unsubscribed. Ask <owner> to add you back." *(Builder's call on exact copy; never show an email address.)*
- **`watch-requests.yml`:** adds `unsubscribe` to `types`, passes `subscriber_id` as a third argument (empty when absent), and swaps the Resend secrets for `BREVO_API_KEY`/`ALERT_FROM`/`ALERT_TO`. Payload values reach the script through `env:` variables, not `${{ }}` pasted into the shell command, so no payload can inject shell. *(My call.)*
- **`watch_handler.main(event_type, company_id, subscriber_id=None)`:**
  - `None` → the owner (looked up by `ALERT_TO`).
  - If `subscriber_id` doesn't exist or is inactive: watch/unwatch is a silent no-op (logged by id only) and unsubscribe is idempotent.
  - `watch-ipo` keeps the listed/closed rejection, with the email going to that subscriber.
  - `unwatch-ipo` removes that subscriber's watch only.
  - `unsubscribe` sets `active = 0` and `unsubscribed_at`. The owner can unsubscribe too. Running `subscribers add` with their own email reactivates them. While the owner is inactive, legacy links do nothing. *(My call.)*

### Sending

- `notifier._send_email(to_email, subject, text, html)` calls Brevo's `POST /v3/smtp/email` with `sender: {name: "IPO Watcher", email: ALERT_FROM}`, `to: [{email}]`, `subject`, `textContent`, `htmlContent`. It returns True/False as today. On failure it logs the status and Brevo's error code/message, **never the recipient address**. The credit line and an unsubscribe footer are appended here. The unsubscribe URL is passed in by the caller, because it needs `subscriber_id`.
- **One Brevo call per recipient per email**, with the content fully built in Python for that person: their watch links, their unsubscribe link. *Reason:* each person's copy differs only in links, but `messageVersions` can't reliably vary `htmlContent` per version (the docs conflict). Per-recipient calls are simple, and Brevo's rate limits (about 1,000 req/s) are far above our volume.
- **`_send_email` returns one of three outcomes:** `sent`, `permanent` (Brevo answered 4xx other than 429: a bad or blocked address, or a rejected request) or `transient` (5xx, 429, a connection error or a timeout). If `BREVO_API_KEY` or `ALERT_FROM` is empty, it logs that and returns `transient` without making a network call. The send is retried after the secret is fixed. *(My call.)*
- **Broadcast emails** (filings, opens-today, threshold): build the rows once, then for each active subscriber attach that person's links and send.
  - Record the global "sent" marker (`mark_notified`, `record_application_open_notification`, `record_threshold_notifications`) **unless any recipient's send was `transient`**.
  - A `permanent` failure is logged with the subscriber id and counts as done. Otherwise one bad address would make every healthy subscriber get the same email on every poll, about 10 a day, and burn the 300/day cap.
  - A `transient` failure means nothing is recorded, so the next run retries, and people whose send had succeeded get that email again. *Accepted ceiling:* a duplicate email on a transient partial failure, in exchange for no per-recipient tracking of broadcast items. A Brevo outage usually fails every send anyway. Mark it with a `ponytail:` comment naming the upgrade path: per-`(subscriber, item)` tracking.
  - **With zero active subscribers, nothing is sent and nothing is recorded** (logged), so filings and alerts aren't silently marked as sent to nobody. *(My calls.)*
- **Per-person emails** (digest, listing-day, watch-rejected): record per `(subscriber, company[, date])` after that person's send is `sent` or `permanent`. It isn't recorded after a `transient` failure.
- **The 300/day cap:** one email per person per alert batch, as today, with nothing fanned out per IPO. At ~5 emails per person on a busy day, the cap holds about 50 subscribers. If Brevo refuses a send for quota reasons, it's a failed send like any other: logged, not recorded, retried next run.

### Who gets what

| Email | Recipients | Tracking |
|---|---|---|
| New filings | all active | global `filings.notified_at` (all-succeeded rule) |
| Bidding opens today | all active | global `application_open_notifications` (all-succeeded rule) |
| Threshold crossing | all active | global `subscription_threshold_notifications` (all-succeeded rule) |
| Listing day | active subscribers watching that IPO | `subscriber_listing_day_notifications` |
| Watch digest | each active subscriber, their watched upcoming(with open_date)/open IPOs | `subscriber_watch_digest_notifications` |
| Watch rejected | the clicking subscriber | none (as today) |
| Welcome | the person just added or reactivated | none |

Listing-day detection in `gmp_source.poll_gmp_snapshots` currently uses the global `watched_ids` and `has_notified_listing_day`. It becomes "some active subscriber watches this company and hasn't been sent its listing-day email". The poll returns company-level rows, and the per-subscriber fan-out and recording happen in `run`/`gmp_source.main`.

### Config and secrets

- Removed: `RESEND_API_KEY`.
- Added: `BREVO_API_KEY`.
- Kept:
  - `ALERT_FROM`: the owner's Gmail, verified as a Brevo sender. It is now required: there's no Resend default to fall back on.
  - `ALERT_TO`: used only to seed the owner as the first subscriber. After seeding, the recipient list comes from `subscribers`.
- All three workflows swap `RESEND_API_KEY` → `BREVO_API_KEY`. `README.md`, `.env.example` and CLAUDE.md are updated: the Resend → Brevo rationale, the public-repo privacy rule, and how to add people.
- `.env.example` has an uncommitted local edit by the owner. It adds `SMTP_*`, `GITHUB_DISPATCH_TOKEN` and `CLOUDFLARE_TOKEN`, all with empty values. The rewrite keeps the owner's still-used lines and HEAD's explanatory comments, swaps `RESEND_API_KEY` for `BREVO_API_KEY`, and drops `SMTP_*`: no code reads them since the October move off Gmail SMTP. *(My call.)*

## Rollout (owner steps)

1. Create a free Brevo account, verify the owner's Gmail as a sender, and create an API key. Add it as the `BREVO_API_KEY` repo secret and in the local `.env`.
2. Redeploy the Worker with the new code (`wrangler deploy`). The secret is unchanged.
3. Deploy the code. The first run seeds the owner and migrates the watches.
4. Add people locally: `uv run python -m ipo_watcher.subscribers add "Name" friend@example.com`.
5. Tell each person to check spam for the first email and mark it "not spam".
6. Remove the `RESEND_API_KEY` secret.

## Risks and open questions

- **IPO Guru's terms (checked 2027-01-01, https://www.ipoguru.in/ipo-api/terms):**
  - The free plan is "Personal and evaluation use, with attribution".
  - "Commercial use and redistribution" needs the Business plan (₹4,999/month) "by written agreement".
  - Section 5 bars passing data on "as an API, feed, file or database" without written agreement.
  - Emailing a few friends and family isn't addressed either way: **unclear, leaning not allowed.**
  - **Before adding anyone other than the owner, get IPO Guru's written OK by email.** The owner emailed info@ipoguru.in on 2027-01-01 and is awaiting a reply. The code can be built and deployed meanwhile: with only the owner subscribed, nothing changes in terms of who sees the data.
  - Our credit line "IPO Data By IPO Guru — https://www.ipoguru.in" in every email already matches their attribution rule.
- **Brevo deliverability** with a rewritten free-mail sender is untested for this sender. Mitigation: rollout step 5. If it's bad, the fallback is still Telegram (see Approaches).
- **Partial send failure → duplicate broadcast email** (accepted ceiling, above).
- **Local D1 access:** the owner's `.env` must hold production Cloudflare credentials to run the management command. These are already used locally (wrangler).

## Left to the builder

Exact email and Worker copy within the rules above; module name and CLI argument parsing for `subscribers`; whether to also offer a welcome email (default off); test layout; how to split the plan's tasks. Worker tests may stay as today's (manual), unless the builder adds a lightweight JS test.

## Changes during implementation (2027-01-01)

Decided while building, after reviews. Each one tightens the design above without changing what anyone receives:

- **Account-level Brevo errors retry.** 401/402/403, or a 4xx whose `code` is `unauthorized`/`permission_denied`/`not_enough_credits`, are `transient`, not `permanent`. A bad key or an exhausted 300/day cap fails every recipient at once, and counting that as done would have marked alerts sent while nobody received them. As a backstop, a broadcast where nobody got `sent` records nothing.
- **Owner seed is marker-gated.** The old-watch copy is gated on a `migrations` row (`owner_watch_copy`), written after the copies, instead of `rowcount == 1`. A failure midway retries, and an owner row that already existed still gets its watches.
- **Safer CLI:**
  - it refuses to run without all three D1 variables unless `--local` is passed, because otherwise a friend could be "added" to a throwaway local file while still getting the welcome email;
  - it validates the email and name before touching the DB;
  - it refuses to add others while the owner's name is still the placeholder `Owner`;
  - it warns when the owner removes themselves.
- **Handler hardening:** an `unsubscribe` with no `subscriber_id` is ignored (it never falls back to the owner), a watch/unwatch with no company is logged and skipped, and a failed rejection email is logged.
- **Listing-day detection** is one D1 query per poll, not one per listed IPO.
- **Worker:** signatures are compared in constant time. Tests run with `node --test worker/test/*.test.js`.
- **Test isolation:** `tests/conftest.py` blanks the D1 variables and `BREVO_API_KEY`, so a developer `.env` holding the real credentials (which the CLI needs) can never point the test suite at production. This was found during final verification. `tests/test_isolation.py` pins it.

