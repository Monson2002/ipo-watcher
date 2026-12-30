# IPO Guru v3 Migration: Drop GMP, Alert on Subscription Thresholds — Design

**Date:** 2026-12-30
**Status:** Approved 2026-12-30 (lowest level 50×, confirmed)
**Supersedes:** the GMP parts of `2026-09-20-listing-gain-scoring-formula-design.md`, `2026-10-11-gmp-update-alerts-design.md`, and `2026-10-25-ipo-guru-v2-migration-design.md`. They stay in the repo as history.

## Why

Two changes from IPO Guru land together:

1. **GMP is going away.** On 2026-12-20 IPO Guru emailed developers: "After SEBI's recent advisories on grey market premium (GMP), it has become tough to track accurate GMP … GMP may stop after 31 December 2026." The email asks developers to make sure apps "still work if GMP values are empty or missing" and to "not build new features that depend only on GMP."
2. **API v2 is retired after 15 January 2027.** From 16 January every v2 call answers `410 v2_retired`. API v3 (`https://www.ipoguru.in/api/v3`) is live. We read its full docs on 2026-12-30 (https://www.ipoguru.in/ipo-api/docs). They contain no GMP field anywhere.

Today `gmp_source.parse_gmp_listing` drops any entry without a GMP value. So once GMP disappears, every poll writes nothing. That silences the GMP features, and also the alerts that never needed GMP: "bidding opens today" and "listing day". This may start as early as 1 January.

The user decided (2026-12-30):
- Keep the **date and listing alerts**.
- **Drop all GMP features**, including the listing-gain estimate. **No estimates of any kind.** Show figures, not predictions.
- The signals that matter are the **subscription figures**: QIB and total subscription first, plus the other categories.
- Deliver them as **alerts when subscription crosses a threshold** (option C), replacing the GMP-moved alerts.

## Evidence for the metrics and thresholds

All figures come from `research/ipo-scoring-validation/ipo_dataset_3yr.csv` (281 mainboard IPOs with subscription data, last 3 years, final subscription figures).

Rank correlation with listing-day gain:

| Metric | Spearman r |
|---|---|
| QIB × | 0.70 |
| Total × | 0.68 |
| NII × | 0.56 |
| Retail × | 0.52 |
| ROE, ROCE, PAT/EBITDA margin, D/E, P/B, post-IPO P/E, offer price | ≤ 0.20 (about zero) |

Company financials carry almost no signal. v3's free plan also leaves them out of the list row ("bigger plans add ratios"). **They are out of scope.**

Listing gain by final subscription band:

| QIB × | n | median gain | % listed above issue |
|---|---|---|---|
| < 10 | 82 | −1.4% | 40% |
| 10–50 | 62 | 5.7% | 63% |
| **50–100** | 30 | 18.6% | 93% |
| **100–200** | 75 | 28.6% | 95% |
| **≥ 200** | 32 | 38.5% | 97% |

| Total × | n | median gain | % listed above issue |
|---|---|---|---|
| < 10 | 92 | −1.8% | 40% |
| 10–50 | 67 | ~7% | ~71% |
| **50–100** | 68 | 24.6% | 94% |
| **≥ 100** | 54 | 35.0% | 96% |

The jump happens at about 50×, on both metrics. That's where the first alert level sits. Subscription only rises during bidding, so crossing a level mid-window means the final figure is at least that level. An alert can fire at the moment of crossing, and the band table above stays valid for it.

These statistics are **evidence for this design, not email content**. Emails show figures and the level crossed, never "historically X% listed above issue" (that would be an estimate, which the user excluded).

## Goals

1. Move the poller from v2 to v3 and deploy **before 15 January 2027** (ideally before GMP stops).
2. Keep these alerts working, minus their GMP lines: the new-filing email, "bidding opens today", the listing-day email (watched IPOs), the watch digest (watched IPOs) and watch-rejected.
3. New: **subscription threshold alerts**. One batched email per poll, listing each tracked IPO that crossed a level since its last alert.
4. Remove the GMP features completely: the estimate, the GMP-moved alerts, GMP storage and reads, and `scoring.py`.
5. Add IPO Guru's required credit line to every email.

## Non-goals

- No listing-gain estimate, score, ranking, or "good/bad IPO" label. CLAUDE.md's no-ranking rule still holds.
- No company financials (out of the free plan and no signal, per above).
- No new date alerts (allotment, refund, listing date). The user asked to keep the existing date alerts, not add more.
- No dropping of old tables or columns in production D1. `gmp_snapshots`/`gmp_notifications` are left in place as frozen history, with nothing reading or writing them.
- No paid IPO Guru plan.
- No change to the SEBI collector pipeline (`sebi_source`, `downloader`, the `discover`/`download` steps).

## Anti-goals (a failure even if it "works")

- Any email wording that implies an expected listing price or return.
- Going over the free quota: 300 calls a month, 5 a minute. A mid-month `quota_exceeded` would silence every alert until the 1st.
- Several emails for one IPO crossing several levels in one poll.
- A duplicate alert for a level already sent, after a crash or retry.

## Constraints

- **Quota:** 10 polls each weekday (the existing `gmp-poller.yml` cron, 09:00–15:45 IST) ≈ 220 calls a month. **Exactly one API call per poll.** Do not follow `meta.next_url`.
- **Endpoint:** `GET https://www.ipoguru.in/api/v3/mainboard-ipos?limit=20`. SEBI DRHP/RHP filings are mainboard; SME issues file with the exchanges. v3 refuses unknown parameters with `400 bad_parameter`, so drop `months=0`. Free plan maximum is 20 rows. The default sort is `open_date:desc`.
- **Auth:** keep the `X-API-KEY` header. The docs say it "also works" alongside `Authorization: Bearer`, and the existing key works on v3.
- **Envelope:** a success response is `{"data": [...], "meta": {...}}`, so `_extract_entries` is unchanged. Errors are `application/problem+json` with no `data`. Existing handling stays: `raise_for_status` aborts the poll and only connection errors retry. A 429 carries `code` `rate_limited` or `quota_exceeded`; both are logged as today, and a refused call isn't counted.
- **Types:** numbers are JSON numbers; a missing value is `null`, never 0 or `""`. Dates are `YYYY-MM-DD`.
- **Credit line:** "IPO Data By IPO Guru", linked to https://www.ipoguru.in, wherever their data appears. That means every email, since every email except watch-rejected can carry v3 data, and one shared footer is simpler.
- **D1:** a new table needs only `CREATE TABLE IF NOT EXISTS`. A new column on an existing table needs `_ensure_column` (CLAUDE.md).
- **Concurrency:** check, then send, then record, with records written only after a successful send. The existing `ipo-watcher-db-write` concurrency group is what prevents duplicates. Keep the poller in it.
- **`/usage`:** never call it before a real call (the same spirit as the old `/me` rule).

## Approaches considered

- **A. A one-off "subscription final" email the morning after bidding closes, plus subscription in the digest and listing-day emails.** Each IPO's final figures arrive exactly once. Not chosen.
- **B. Figures only inside the existing digest and listing-day emails.** No new email, but un-watched IPOs never show subscription. Not chosen.
- **C. Threshold alerts as subscription crosses fixed levels (chosen by the user).** This is the closest replacement for the GMP-moved alerts the user relied on. It reports while bidding is still open, so the user can act. We raised a concern that no threshold was research-backed. The band analysis above answers it: the levels sit where the data shows a step change.

## Design

### Data captured per poll

**New table `ipo_snapshots`** (`CREATE TABLE IF NOT EXISTS`). It replaces `gmp_snapshots` as the table the code reads and writes. `gmp_snapshots.gmp_pct` is `NOT NULL`, and SQLite/D1 can't drop that in place, so a new table is cleaner than rebuilding a deployed one.

| column | from v3 |
|---|---|
| `id`, `company_id` (FK companies), `polled_at` | — |
| `status` TEXT | `status` (drhp, pre_rhp, upcoming, open, closed, listed, withdrawn) |
| `open_date`, `close_date`, `listing_date` TEXT | same names |
| `listing_price`, `listing_gain_pct` REAL | same names |
| `qib_times`, `nii_times`, `retail_times`, `total_times` REAL | same names |

`is_listed` is derived: `status == "listed"`. If `status` is null, it's unknown, the same as today's `None`.

**One-time backfill at cutover (design call).** `ipo_snapshots` starts empty, and nothing reads `gmp_snapshots` any more. Without a backfill, an already-listed company outside the 20-row window would be *accepted* by watch-rejected (both reads return None). So `init_db` runs, only when `ipo_snapshots` has no rows, an `INSERT … SELECT` that copies each company's latest `gmp_snapshots` row: `open_date`, `close_date`, and `status = 'listed'` when `is_listed = 1`, else NULL. Subscription and listing fields are NULL. It's idempotent: once any row exists, it never runs again. No permanent fallback reads.

A row is stored for **every matched entry**, with or without subscription figures (unlike today's GMP gate). Matching is unchanged: `match_company`, exact normalized name only. Unmatched entries are logged and skipped as today.

### Threshold alerts

- **Levels:** QIB × at **50, 100, 200**; Total × at **50, 100**. Module constants in one place.
- **Eligibility per poll:** the IPO's latest snapshot has `status` in (`open`, `closed`) **and** is not listed. That covers the bidding window plus the morning-after poll, which is the first to see final figures, because the last poll (15:45 IST) runs before bidding closes. This is the same stop rule as the old GMP-moved alerts, checked every poll and not latched.
- **Crossing:** for each metric, the highest level with `value >= level` that hasn't been recorded for this company and metric.
- **One line per IPO per poll.** If an IPO crosses QIB 50 and 100 and Total 50 in the same poll, it gets one line naming the highest level per metric. *After* a successful send, every level at or below the value is recorded. This also covers an IPO first seen above several levels (e.g. at cutover).
- **Dedup table `subscription_threshold_notifications`**: `company_id`, `metric` (`'qib'`/`'total'`), `level` REAL, `notified_at`, `UNIQUE(company_id, metric, level)`, `INSERT OR IGNORE`. Rows are written only after a successful send, so a failed send retries next poll.
- **Who:** every tracked (matched) IPO, watched or not. Crossings are rare (at most 5 per IPO), so unlike the old GMP-moved alert, watched IPOs are **not** excluded. *Builder's call: either is fine; this is the proposed default.*
- **Email:** one batched email per poll, plain text plus HTML through `notifier._send_email`. Subject e.g. `Subscription alert: 2 IPOs crossed a threshold`. Each line has the company, which level(s) were crossed, all four current figures (QIB/NII/Retail/Total ×, "n/a" if null), the close date, "(final)" when the poll is after `close_date`, and the watch/unwatch link as today.

  ```
  Oswal Cables — QIB crossed 100× · QIB 142.3× · NII 61.0× · Retail 18.4× · Total 74.9× · closes 2026-12-30
  Watch this IPO: https://…
  ```

### Changes to existing emails

| Email | Change |
|---|---|
| New filing (`send_pending_alert`) | Remove the `gmp_prediction` line and the `gmp_notifications` baseline write. |
| Bidding opens today | Remove the GMP % and `scoring.DISCLAIMER`. Trigger unchanged: `open_date == today` (IST), deduped on `application_open_notifications`. It now reads `open_date` from `ipo_snapshots`. |
| Listing day (watched) | Trigger unchanged: watched, listed, `listing_price` not null, deduped on `listing_day_notifications`. Show the listing price, `listing_gain_pct` (IPO Guru's actual result, not an estimate) and the final QIB/Total ×. Remove the GMP. |
| Watch digest (watched) | No longer needs GMP. One line per watched IPO whose **latest snapshot has `status` in (`upcoming`, `open`)**, with current QIB/NII/Retail/Total × (or "not yet available" for `upcoming`) and the close date. Still once per day per IPO, deduped on `watch_digest_notifications`. *Design call:* the old `gmp_pct is None` skip quietly limited the digest to IPOs near their window. The status rule keeps that, so an IPO watched at DRHP stage, or one with no snapshot at all, never gets daily "not yet available" lines for months. |
| Watch-rejected | Unchanged. `get_latest_is_listed`/`get_latest_close_date` now read `ipo_snapshots`. |
| GMP moved | **Deleted**, replaced by threshold alerts. |

### Removals

`scoring.py` and `tests/test_scoring.py`; `run.send_gmp_update_alerts`, `_gmp_prediction_text`; `config.GMP_MOVEMENT_THRESHOLD` (and its mention in `README.md`/`.env.example`); `db.record_gmp_snapshot`, `get_latest_gmp_pct`, `record_gmp_notification`, `get_last_notified_gmp_pct`; `notifier.send_gmp_update_alert` and its builders; the `gmp` parsing in `gmp_source`. The `gmp_snapshots`/`gmp_notifications` table definitions stay in `SCHEMA`, so a fresh local DB matches production, but nothing uses them.

**Naming (builder's call):** `gmp_source.py` no longer has anything to do with GMP. Renaming it (e.g. `ipo_guru_source.py`, with the workflow's `python -m` line updated) is optional. If renamed, update `gmp-poller.yml`, CLAUDE.md and the tests together.

### Verification before code

One live call, run by the user since it uses their key (1 of 300 monthly calls):

```
curl -s -H "X-API-KEY: $IPO_GURU_API_KEY" "https://www.ipoguru.in/api/v3/mainboard-ipos?limit=20"
```

Confirm on the free plan: `qib_times`, `nii_times`, `retail_times`, `total_times`, `status`, `close_date`, `listing_price`, `listing_gain_pct` are present and **not** listed in `meta.withheld`; an open IPO shows non-null, intraday-changing subscription; names match our `companies` rows. Save the response as the test fixture. **If subscription figures are withheld on Free**, stop and come back to the user. Threshold alerts would need a paid plan, which is a non-goal.

## Risks and known ceilings

- **20-row ceiling.** The poll sees only the 20 most recent mainboard IPOs by `open_date`. In an unusually busy stretch, an IPO awaiting listing could drop out of the window and miss its listing-day alert. Mark it with a `ponytail:` comment on the URL constant. The upgrade path is Starter (50 rows) or a second call with `status=listed` (watch the quota).
- **Freshness of subscription data on Free** is undocumented. The pre-code verification checks it once. If it only updates daily, alerts still fire, just later.
- **Gap between GMP stopping and deploy.** Until v3 ships, a GMP-less v2 response writes nothing, and the open/listing alerts go quiet. Ship fast. No interim fix is planned.
- **Cutover alert burst.** On the first v3 poll, IPOs already past 50× produce one batched email. This is intended (one line per IPO).

**Result (run 2026-12-30 20:16 IST): passed.** The response is saved as `tests/fixtures/ipo_guru_v3_mainboard_ipos.json`; use it as the parser fixture.
- All four `*_times` fields, plus `status`, the dates, `listing_price` and `listing_gain_pct`, are present on all 20 rows. `meta.withheld` names only `financials`, `profile`, `documents` (starter) and `anchors`, `drhp` (growth). Subscription isn't withheld.
- `meta.history_from` is `2025-12-30` (the Free plan's 1-year window). The 20 rows cover open dates 2026-12-09 → 2026-12-28, about 3 weeks. That's enough for listing-day alerts (listing is ~6 days after open), but it confirms the 20-row ceiling is real.
- Nulls occur in practice: `NDR InvIT Trust` has `retail_times: null`, and every not-yet-listed row has `listing_price`/`listing_gain_pct` null. Tests must cover a partially-null row.
- Name matching: `Oravel Stays Ltd (OYO)` won't match `Oravel Stays Limited` under the current exact normalization, because the parenthetical survives. Other names match the `companies` style (`Carlsberg India` ↔ `Carlsberg India Limited`). Whether to strip a trailing `(…)` in `_normalize_name` is the builder's call. It's deterministic and not fuzzy, so it stays within the no-fuzzy-matching rule.
- Intraday freshness wasn't observable from one evening call. Rows closed the same day already had figures.
- **Real-world check of the levels:** of the 14 IPOs listed this month in the response, the four with QIB ≥ 50× (Anjali Labtech 227×, Carlsberg India 178×, Atomberg 144×, Lalbaba 141×) were the four best listings (+19.8% to +49.8%). All ten below 50× listed between −10.5% and +8.5%.

## Left to the builder

File/module naming (including the optional rename), exact email copy within the rules above, test layout, whether watched IPOs are included in threshold alerts (default: yes), and how to split the work into plan tasks.
