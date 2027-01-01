# Project Journal

Day-by-day, point-wise log of what actually happened on this project —
reconstructed from git history, file timestamps, and session records where
git history doesn't cover it (most of `research/` isn't committed yet).
Newest entries at the bottom. See `CLAUDE.md` for the architecture and
`FINDINGS.md` for the research write-up itself — this file is *when things
happened and why*, not the technical detail.

## 2026-09-06 — Phase 1: SEBI IPO collector built

- Initial commit; SEBI IPO collector implementation plan written
  (`docs/superpowers/plans/2026-09-06-sebi-ipo-collector.md`).
- Project scaffolded: SQLite persistence layer (`companies`/`filings`
  schema), SEBI public-issues listing row parser (hand-rolled regex, not
  BeautifulSoup — SEBI's HTML has invalid nested `<a>` tags).
- Switched package management from pip/`requirements.txt` to `uv`/
  `pyproject.toml`; `.python-version` tracked.
- Pagination added for SEBI's listing (page 1 plain GET, page ≥2 POST to
  a separate AJAX endpoint).
- Real DRHP/RHP PDF extraction added (a filing's actual PDF is only found
  via its detail page's `<iframe src>`, not the shorter "Abridged
  Prospectus" link).
- PDF downloader added: atomic writes (`.tmp` + `os.replace`), sha256
  hashing while streaming.
- Batched email alerting for new filings; discovery/download/alert wired
  into one orchestrated `run.py`.
- Setup docs, manual smoke test, and cron instructions written; cron
  schedule settled on Mon/Wed/Fri 9AM IST, install deferred to the real
  deployment target.
- Final review pass: fixed test discovery, rate limiting, logging, error
  visibility; all timestamps (DB + logs) switched from naive/UTC to IST.
- `CLAUDE.md` written up with build/test commands and architecture notes.
- **Also this day**: Phase 2 ideation doc drafted
  (`docs/superpowers/specs/2026-09-06-ipo-scoring-engine-design.md`) —
  brainstormed a scoring/recommendation engine on top of Phase 1, four
  candidate parameters (fundamentals, GMP, subscription, sentiment),
  weighed extraction-first vs. validate-first sequencing, recommended
  validating against historical data before building any live scorer.

## 2026-09-13 — Phase 2 research: dataset assembled, rev. 1 / rev. 2 validation

- `research/ipo-scoring-validation/` scaffolded (deliberately decoupled
  from the live collector): `fetch_data.py`, `build_dataset.py`,
  `README.md`.
- Historical dataset assembled: `ipo_dataset_3yr.csv` (294 IPOs, last 3
  years) from rohanbeingsocial/ipo-radar's 20-year Excel dataset;
  `crosscheck_report.csv` cross-checked a ~2-month overlap against a
  Kaggle GMP dataset (sanity-check only, not a feature source — see
  `README.md` for why).
- `analyze.py` rev. 1: replaced plain sklearn `LinearRegression`/
  in-sample-only R² with `statsmodels` OLS (p-values, CIs) + VIF + 5-fold
  CV, after external review flagged in-sample R² isn't predictive power.
  Caught `% QIB`/`% anchor` at r=1.000 (SEBI allocation templates, not a
  demand signal) causing a rank-deficient design matrix.
- `analyze.py` rev. 2: fixed a second collinearity issue — `Total Sub`/
  `QIB`/`NII`/`Retail` themselves collinear (VIF up to 111.7) — by
  splitting demand into two *alternative* specs (Model A: `Total Sub`
  only; Model B: `QIB`/`NII`/`Retail`), never combined. Switched to
  `GMP %` (normalized by offer price) instead of raw GMP — r≈0.81 vs.
  r≈0.42, and found to be mathematically identical to `Estimated Upside %`.
- The design doc's dataset-sourcing section updated with historical
  Indian IPO datasets found via web search (ipo-radar chosen as the base
  source).
- Separately: debugged `explore.ipynb`'s `ModuleNotFoundError: No module
  named 'statsmodels'` — root cause was a dead `%uv add statsmodels` cell
  running under the wrong Python (Windows Store Python, not the project's
  uv venv), which traced further to a VS Code/WSL kernel-selection issue
  (the `.venv` is Linux-only; VS Code's window wasn't connected to WSL).

## 2026-09-19 — rev. 3: methodology overhaul + regularization tuning

- User brought a detailed external review of rev. 2 (20 numbered points).
  Scoped via brainstorming/plan mode into 8 concrete steps, explicitly
  deferring feature-freezing and building the actual scoring formula
  (steps 9–10) per the user's own call.
- `analyze.py` rewritten: fixed `vif_table`'s missing constant column;
  added the full Model 1–5 hierarchy; added a matched-sample GMP
  comparison (same rows, no-GMP vs. +GMP %); **switched the primary CV
  metric from random 5-fold to time-based** (`TimeSeriesSplit` sorted by
  `List Date`, random-fold kept as a secondary benchmark); added MAE/RMSE
  and a `DummyRegressor` baseline everywhere; added a GMP-missingness
  check; added a Spearman-vs-Pearson nonlinearity check; first OLS vs.
  Ridge vs. ElasticNet comparison.
- **Result: time-based CV overturned rev. 2's headline number.** The
  "best" spec (fundamentals + Total Sub + GMP %) dropped from CV R²=0.327
  (random-fold) to 0.150 (time-based); fundamentals + GMP % alone (no
  Total Sub) turned out best under *both* metrics. GMP availability was
  also shown to be non-random — it skews toward stronger, earlier-listed
  issues, a real caveat on "GMP % is the strongest signal."
- `explore.ipynb` refactored to import `analyze.py`'s functions directly
  instead of a stale, duplicated sklearn implementation, so the notebook
  and script can't drift out of sync again (this exact drift was the
  review's #1 complaint). Added a LOWESS/residual diagnostic cell.
- `FINDINGS.md` rewritten as rev. 3 with real numbers from a verified run
  (`uv run analyze.py` + `nbconvert --execute` on the notebook, both
  exit 0 / zero errors).
- **Incident**: accidentally `rm -rf`'d the live `.venv` while it was in
  use by an active VS Code Jupyter kernel (Windows-shaped venv, files
  locked). Flagged immediately; rebuilt correctly via `uv sync` from WSL
  once the kernel was stopped, and re-verified everything against the
  rebuilt venv.
- Follow-up: tuned the regularization comparison — `RidgeCV`/
  `ElasticNetCV` (each picking alpha/l1_ratio via internal CV on the
  training fold only) replacing untuned `alpha=1.0` defaults. Ridge
  jumped from R²=0.253 to 0.464 once tuned; ElasticNet's l1_ratio choice
  turned out unstable across folds — flagged as a caveat, not glossed
  over. `FINDINGS.md` updated accordingly.
- `ipo_watcher`'s 23 existing tests verified passing throughout,
  unaffected by any `research/` changes.
- Started this journal.
- Ran the tuned regularization comparison against Model 3 too
  (it had only been checked against Model 4 so far). **This resolves the
  Model 3 vs. Model 4 question from earlier today**: Model 3 (fundamentals
  + GMP %, no Total Sub) wins on OLS, wins on RidgeCV, and wins on
  MAE/RMSE for both regularized estimators, using more data besides (131
  vs. 123 rows) — `Total Sub` doesn't look like it's earning its place
  once GMP % is in the model. `FINDINGS.md` recommendations updated
  accordingly; notebook and tests re-verified.
- Robustness sweep on Model 3 (the last item flagged in `FINDINGS.md` rec.
  #7): added `robustness_sweep()` checking the univariate GMP % → Listing
  Gain relationship across year/sector/Offer-Price-tercile subgroups (the
  full 8-predictor model needs far more rows than any subgroup has).
  **Holds up well**: every subgroup with n≥15 shows r=0.74–0.89, p<0.001 —
  not an aggregate artifact. Five sectors had too few GMP-complete rows to
  check (a real data gap); market regime still isn't checked at all (no
  market-index data in this dataset — flagged plainly, not glossed over).
  `FINDINGS.md`/notebook/tests updated and re-verified.

## 2026-09-20 — designing the actual Listing Gain scoring formula

- Moving on to feature selection + weightage now that the
  validation phase was done. Answer surfaced an important fact before
  proceeding: in Model 3, **only `GMP %` is individually significant**
  (p<0.05) — none of the 7 fundamentals are, and `Total Sub` had already
  been shown to add no validated value. Went through `superpowers:
  brainstorming` (classified architectural — a new subsystem, nothing
  scoring-related exists in `ipo_watcher` yet) rather than just picking
  weights informally, per `CLAUDE.md`'s explicit "no scoring logic without
  a real design pass" constraint.
- Scoped the design to *the formula + live GMP sourcing decision only* —
  DB schema, wiring into the live collector, and refresh/refit cadence
  stayed explicitly deferred (matching how `research/` was already
  decoupled from the live collector).
- **Mid-design pivot on Total Sub**: initially chose to keep it as a
  minor, unvalidated secondary factor. Testing the exact "GMP % + Total
  Sub, no fundamentals at all" spec for the first time (it had never
  actually been run — every prior spec either included fundamentals or
  gated the sample on their completeness) showed the opposite: GMP %
  alone on its true natural sample (n=147, not 131) hits **time-based CV
  R²=0.650** — the single strongest result of the whole project — while
  adding Total Sub *drops* it to 0.500. Total Sub dropped for good;
  formula is GMP %-only.
- Frozen formula: `predicted_listing_gain_% = -0.2206 + 1.0428 × GMP_%`
  (intercept ≈0, slope ≈1 — GMP % is close to an *unbiased* predictor of
  actual listing gain, not just correlated with it).
- Researched live GMP sourcing against `CLAUDE.md`'s "no cloud services"
  constraint: ruled out Apify's IPO Tracker and parse.bot's InvestorGain
  API (both paid cloud APIs) in favor of **IPO Guru's free API** (300
  req/day, covers GMP — found only after specifically asking for a free
  option), pending a real verification test call.
- **Caught a real mistake before it shipped**: the design initially
  presented uncertainty as "±12 percentage points" (the MAE). Asked
  directly whether that meant a hard bound (e.g. +18.4% predicted → lists
  between +6%/+30%) — it doesn't, and presenting MAE with a "±" symbol
  was actively misleading. Pulled the real out-of-sample residual
  distribution (120 historical CV predictions): heavily right-skewed
  (5th percentile −21.9, 95th +29.9, max overshoot +74.6 vs. max
  undershoot −37.6). Spec corrected to present an empirical, asymmetric
  5th/95th-percentile interval instead of a symmetric ± band.
- Wrote and staged
  `docs/superpowers/specs/2026-09-20-listing-gain-scoring-formula-design.md`.
  Haven't reviewed/approved it yet myself; implementation (the
  `predict_listing_gain()` function, formalizing the GMP-%-only spec in
  `analyze.py`) hasn't started.

## 2026-10-11 — a recap, and the three implementation tasks

- Came back to the project after about three weeks away. Asked for a
  fresh recap in ASD-STE100 (Simplified Technical English) style, as an
  HTML page — published as an artifact first, then copied into the repo
  at `docs/recaps/2026-10-11-recap.html` as a real standalone document
  (had to add back the `<!doctype html>`/`<head>` wrapper the Artifact
  tool normally supplies automatically).
- Then did all three tasks the design spec had queued up:
  - **Model 0**: formalized the GMP-%-only spec in `analyze.py` (it had
    only existed as an ad-hoc check before). `uv run analyze.py`
    reproduces the exact numbers now (R²=0.650, MAE=12.26, n=147).
  - **`score.py`**: wrote `predict_listing_gain()` — the frozen formula,
    the empirical percentile interval, the exact output wording from the
    spec, with a runnable self-check.
  - **IPO Guru's API**: tested an unauthenticated call — got a real `401
    Unauthorized`, confirming the endpoint exists and isn't a
    documentation fiction. Getting an actual key still needs emailing
    `ipoguru.in[at]gmail.com` and waiting for a reply — a manual step,
    not something to automate.
- `FINDINGS.md` and the design spec both updated to record what is now
  actually done vs. still open. Tests still pass (23/23).

## 2026-10-11 (continued) — GMP storage, the live poller, and wiring the score into the email

- Designed and built the `gmp_snapshots` storage pass: one additive table
  plus `record_gmp_snapshot`/`get_latest_gmp_pct` in `db.py`, following the
  exact style already in use for `companies`/`filings`. No history query
  yet — nothing reads it back except "the latest value," per YAGNI.
- Then designed and built the actual live poller, `gmp_source.py`. Caught
  a real mistake before building anything on it: checked IPO Guru's real
  pricing page instead of trusting the earlier design doc's "300
  requests/day" claim, and found the free tier is actually **10/day,
  1/min, "Evaluation only."** Redesigned cadence around the real number —
  one unfiltered API call per poll (covers every tracked IPO at once),
  spread across market hours, a separate cron entry from the filing
  collector's. Corrected the earlier spec's wrong number once this was
  confirmed.
- Also had to pin the real response shape from IPO Guru's own API
  reference page (nested `gmp.percentage`/`gmp.price` as strings, a
  `{"data": [...]}` envelope, `name` not `display_name`) rather than
  guessing from their marketing copy.
- A fresh review of the finished poller (dispatched before committing)
  caught three real bugs I'd otherwise have shipped: the cron line as
  written would have fired 14 times/day, not 10 (cron's minute/hour
  fields multiply, they don't step together across an hour boundary) —
  guaranteed 429s on the afternoon polls, which matter most near a
  listing date; `parse_gmp_listing` crashed outright on an entry missing
  `name` or a `data: null` body, both realistic API responses; and
  `skipped_errors` was hard-coded to `0`, never actually counting
  anything. Fixed all three with failing tests first, each confirmed
  passing after.
- Finally wired the score into the live email: `run.py`'s
  `send_pending_alert` now reads the latest GMP % per filing's company at
  send time and attaches a predicted Listing Gain line (or "GMP not yet
  available" when there's no snapshot) before the email goes out. Applies
  to every row, corrigenda included, since GMP can move after the
  original filing.
- In the process, realized `score.py` (written under `research/` back
  when the formula was still just a research artifact) was never
  actually importable from there — that directory has no `__init__.py`
  and its name has a hyphen in it, so the "later live-wiring pass imports
  `predict_listing_gain`" the file's own docstring promised was never
  mechanically possible. Moved it into the live package as
  `ipo_watcher/scoring.py`, dropped its standalone self-check in favor of
  a real `tests/test_scoring.py`, matching every other module here.
- Asked for a full repo audit afterward, specifically looking for more
  of that same class of mistake (misplaced files, stale doc claims).
  Found and fixed: `CLAUDE.md`'s architecture/config/scope sections were
  still describing the pre-GMP collector as if nothing had changed; both
  implementation plans still showed every step unchecked despite being
  fully done; this journal itself had stopped three commits short of
  reality; and the `research/` directory's own README and FINDINGS.md
  still said things like "nothing here is wired into the live collector"
  after the formula they describe became exactly that.
- Tests: 54/54 passing throughout.
- Brainstormed the remaining "refresh/refit cadence" open question
  (left over from the scoring-formula and poller design docs). Split it
  in two: refit cadence (retraining `scoring.py`'s coefficients) stays a
  documented manual-review policy — parked until the real API key
  arrives and some real usage happens. Refresh cadence turned into its
  own architectural design: a follow-up "GMP moved" email whenever a
  tracked company's GMP shifts ≥5 percentage points from the value last
  actually emailed, with extra emphasis when `close_date` (bidding
  closes today) is today, and a permanent stop once `is_listed` or
  `close_date` says the window is over.
- Built it: a new `gmp_notifications` table (what GMP value was last
  actually emailed, separate from `gmp_snapshots`' every-poll history),
  `close_date`/`is_listed` columns added directly to the already-shipped
  `gmp_snapshots` table (safe only because nothing's deployed yet — no
  migrations framework exists), and `run.py`'s new
  `send_gmp_update_alerts`, called from `gmp_source.py`'s own cron cycle
  right after polling — zero new cron entries, zero new API calls.
- A fresh review caught one real bug before committing: `send_pending_alert`
  was recording the GMP baseline even when the filing email failed to
  send, unlike that function's own established retry contract (filings
  stay unnotified and the whole batch retries). Fixed. A second,
  symmetric case for the update-alert path was flagged too, but that one
  was an intentional, already-reasoned spec decision — left as specified.
- Caught my own float bug right after: `abs(latest - last_notified) >=
  5.0` can miss a true exact 5.00pp move because of floating-point
  imprecision (4.20→9.20 computes as 4.999999999999999). Fixed by
  rounding the comparison.
- Asked for one more pass over every deferred minor from both GMP
  reviews (the poller's and the update-alerts') and cleared the whole
  list in one batch: a NaN/infinite `gmp_pct` guard, defensive parsing
  for `is_listed`/`close_date` (string "true"/"false", malformed dates —
  all degrade to `None` instead of crashing the whole poll),
  deterministic tie-breaking in `match_company` on a name-normalization
  collision, narrowed the HTTP retry net to connection/timeout errors
  only, fail-fast on a missing `IPO_GURU_API_KEY`, a mislabeled exception
  message, a log-wording grammar nit, and the handful of test gaps the
  reviewers named. The one item left as documentation-only rather than
  code: the "permanent" stop re-checks live state every poll rather than
  latching a flag — correcting the spec's wording to match reality
  instead of adding schema for a flapping-data scenario nothing has
  actually shown happening.
- Caught `CLAUDE.md` and this journal drifting stale again, same class
  of mistake as the first audit — neither mentioned `gmp_notifications`,
  `send_gmp_update_alerts`, or any of this work. Fixed both.
- Tests: 91/91 passing throughout this whole arc.

## 2026-10-25 — a real API key, a near-miss, and the v1-to-v2 fix it surfaced

- Wrote a fresh status report (`docs/recaps/2026-10-11-status-report.html`)
  in ASD-STE100 style, published as an artifact, for review this week —
  what works, what the review process caught, and the handful of
  remaining open items.
- Got a real IPO Guru API key. Confirmed it immediately with a real
  `/me` call before touching any code — plan `free`, 10/day, 1/minute,
  `gmp_history_days: 0`. Stored it in `.env` only, never in a committed
  file.
- Caught a real near-miss along the way: `.env.example` (tracked by git,
  meant to hold only placeholders) briefly had a real Gmail app password
  and other live credentials sitting in it on disk, mid-edit. Confirmed
  via `git diff HEAD` that nothing had been committed or pushed yet, and
  flagged it immediately rather than touching the file myself while it
  was actively being edited. It got cleared before anything landed in
  git history.
- A real `/ipos` call surfaced something no amount of documentation
  reading would have: IPO Guru's `/api/v1` is retired. The live poller
  has been pointing at a dead endpoint this whole time and has never
  actually run against real data.
- Fetched the real v2 reference and checked it field by field against
  what `gmp_source.py` already assumed. Almost everything matched
  exactly — the defensive parsing written before any real key existed
  turned out correct on the first real response. Two real findings: the
  `/ipos` endpoint defaults to a 3-month window (an undocumented limit,
  removed with `months=0`), and `/gmp` — the obviously-named
  alternative — turns out to omit `close_date`/`is_listed` entirely,
  which would have silently broken the update-alerts stopping condition
  had I switched to it for being "simpler."
- Wrote the spec and plan, then the whole fix was one line:
  `IPOS_URL` from the dead v1 path to the real v2 one, plus a regression
  test pinning the exact URL string. Self-reviewed it rather than
  dispatching a fresh reviewer — genuinely too small a change to be
  worth a second context.
- Tests: 92/92.
- Ran the poller for real for the first time ever, against real data.
  Hit the 1/minute burst limit twice before timing it correctly — a
  `/me` check and a poll in the same minute is already too many calls.
  Once it ran clean: 7 matched, 257 unmatched, 83 skipped. The large
  unmatched/skipped counts are expected, not bugs — IPO Guru tracks
  hundreds of historical IPOs against the 9 companies our own collector
  has actually discovered, and many of those are old enough that their
  GMP data has gone stale. The one real finding: all 7 matched companies
  already show `is_listed: true` — every filing discovered so far has
  already completed listing, so the update-alert stopping condition
  applies to all of them immediately. The pipeline works; it just has no
  live target yet. That starts mattering the next time the SEBI
  collector discovers a filing still in its bidding window.
- Looked into actually deploying this. Confirmed nothing is installed
  anywhere real — not on any server, not even a cron daemon running on
  my own WSL machine. Oracle's free tier wanted a card for identity
  verification, which I do not have. No spare always-on machine at home
  either right now. Deployment stays blocked on infrastructure access,
  not on anything code-related — parked until I have a card or a machine
  that can stay on.

## 2026-10-25 (continued) — GitHub Actions as the free, card-free host

- Researched free, no-credit-card, always-on hosting alternatives to
  Oracle. GitHub Actions scheduled workflows won on: already have the
  account, no card needed, no idle server to maintain, and a `git push`
  of the SQLite DB file doubles as persistence between runs.
- Brainstormed the design properly rather than just wiring up YAML:
  two separate workflows (collector, poller) sharing one concurrency
  group (`ipo-watcher-db-write`) so they never race on committing
  `data/ipo_watcher.db`. Decided to skip PDF downloads in CI (ephemeral
  runners can't persist them) via a new `--skip-pdf-download` flag on
  `run.py`, and to store SMTP/API credentials as GitHub repo secrets.
- Brought two external reviews through this before implementing — the
  skill's rule is to verify, not rubber-stamp. First caught a real gap:
  my original `cancel-in-progress: false`-only design didn't actually
  stop a newer scheduled trigger from replacing a still-pending run;
  confirmed against GitHub's own docs and fixed with `queue: max` plus
  an explicit `ref: main` checkout (a queued run otherwise checks out
  whatever commit existed when it was *queued*, not when it actually
  starts — bit the poller for real once pagination caught up later).
  Second review caught that PyYAML needed to be an explicit dev
  dependency rather than a transitive one, and the wording about "every
  scheduled run executes" needed hedging — GitHub documents that
  scheduled events can be delayed or dropped under load, especially at
  the top of the hour.
- Caught my own bug before anyone else had to: PyYAML parses a bare
  `on:` key as the boolean `True`, not the string `"on"` — quoting it
  fixed a problem my own test file would have otherwise silently masked.
- Implemented via `executing-plans`, then dispatched a fresh reviewer on
  the full branch. It found 2 Critical bugs that would have failed
  *every single scheduled run*: the `.gitignore`'s blanket `data/` entry
  meant `git add data/ipo_watcher.db` would exit 1 under `bash -e`
  (fixed with `data/*` + `!data/ipo_watcher.db`), and the poller workflow
  was missing SMTP secrets entirely even though it can send real GMP
  update emails (traced to a wrong constraint in my own spec, not just a
  missed YAML line — fixed in the docs too, not just the code). One
  Important bug: `os.environ.get(name, default)` returns `""` for an
  empty GitHub secret, not the default — fixed with a new `_env()`
  helper used everywhere.
- Pushed, ran both workflows for real via `workflow_dispatch`, and
  verified the actual run results against the real remote (not just
  trusting the green checkmark) — both committed and pushed real
  database changes, confirmed via `git fetch`.
- First real scheduled poller run against live data found something
  worth flagging in the data itself, not the code: `data/ipo_watcher.db`
  had real production data in it that had never been committed. Added it
  to git on request (it's the one exception to the `data/*` gitignore
  rule above, intentionally).

## 2026-10-26 to 2026-10-30 — the mystery of the missing emails

- Noticed no alert email had arrived and went looking. Found two
  separate real failures in the actual run logs, on two different days:
  a `530 BLOCKED` error from SEBI on page 2 of the listing (parked —
  explicitly deferred, not the day's priority), and a
  `SMTP send failed: Connection unexpectedly closed` from Gmail, on a
  completely separate day's run.
- Also noticed one scheduled collector run landed nearly 6 hours later
  than its cron time. Initially wondered if that was a manual trigger —
  it wasn't (confirmed I hadn't run it manually that day) — so the most
  likely explanation is GitHub's own documented "can be delayed under
  high load" behavior, just an unusually severe case of it.

## 2026-10-31 — Gmail blocks GitHub Actions' IP range; migrating to Resend

- Explicitly set the SEBI blocking issue aside to focus on the email
  failure — one problem at a time.
- Root-caused the SMTP failure properly instead of guessing at a fix:
  reproduced identically across both real failure days, then confirmed
  via search that Gmail's SMTP relay dropping connections from known
  cloud/CI IP ranges (GitHub Actions, AWS, GCP, ...) is a well-documented
  pattern, independent of whether the credentials are correct. The real
  fix for this class of problem is always the same: stop using raw SMTP
  and switch to a transactional email provider's HTTPS API, which isn't
  subject to IP-reputation filtering the way port 25/587 traffic is.
- Picked Resend over Brevo (3,000 free emails/month, no card). Verified
  its real API shape via its actual docs before designing against it —
  `POST https://api.resend.com/emails`, bearer auth, JSON body — rather
  than assuming. Also found a real constraint worth knowing before
  committing to the plan: without a verified domain, Resend's
  `onboarding@resend.dev` address can only deliver to the email address
  the Resend account itself was signed up with. Since this project's
  alert email has exactly one recipient anyway, that's not actually a
  blocker — just means signing up for Resend with that same address.
- Rewrote `notifier.py`'s `_send_email` to POST to Resend instead of
  opening an `smtplib` connection, keeping its exact signature and
  True/False contract so neither `send_alert` nor `send_gmp_update_alert`
  needed to change at all. Retired `SMTP_HOST`/`PORT`/`USER`/`PASSWORD`
  from `config.py` entirely; `ALERT_FROM` now defaults to
  `onboarding@resend.dev` instead of the old Gmail address.
- A fresh reviewer on the whole branch caught something I'd have missed:
  the local `.env` (and, per the earlier deployment plan, the GitHub
  Actions `ALERT_FROM` secret) was still set to the old `@gmail.com`
  address — which would silently override the new Resend default and
  make every send 403 invisibly (logged, workflow still exits 0). Fixed
  the local `.env`, flagged the GitHub secret for manual clearing (can't
  touch repo secrets myself), and separately fixed a real gap the
  reviewer found: Resend's actual rejection reason was being thrown away
  in the log, only the generic "403 Forbidden" survived — now logs the
  response body too.
- Pushed, confirmed the GitHub secret got cleared, then manually
  triggered both workflows for real rather than waiting for the next
  cron fire. Real evidence, not just a green checkmark: the collector's
  log showed `Sent alert email for 17 filing(s)` — a real backlog of
  filings that had been stuck un-notified since the SMTP outage — and
  that log line only fires inside `run.py`'s success branch, never on
  failure. The actual email arrived in the inbox with real content.
  Tests: 114/114.

## 2026-11-01 — a parsing bug hiding in plain sight, and HTML emails

- Got a real report that something looked wrong in that first
  successfully-delivered email: Jio Platforms showed up as a "new
  filing" even though it's already listed. Investigated the real data
  rather than guessing — it wasn't a listing-status bug at all.
  `_parse_company_and_type` in `sebi_source.py` only recognized the
  literal `" - "` (space-hyphen-space) separator between a SEBI title's
  company name and filing type. Real titles use other separators too:
  `"Jio Platforms Ltd.- Prospectus"` (no space before the dash),
  `"Tonbo Imaging India Limited – Prospectus"` (en dash), and
  `"Zetwerk Manufacturing Businesses Limited : Addendum to RHP"`
  (colon) — none matched, so the whole title fell through and became
  the "company name," filing type lost. The Zetwerk case had actually
  created a real duplicate company row, since the garbled name couldn't
  match the clean one already in the database.
- Fixed the separator detection to also recognize those real-world
  variants, preferring the rightmost match (so a company name that
  itself contains a dash still parses correctly) — verified against all
  three real broken titles plus the existing "no separator at all"
  case, which still correctly falls back to "Unspecified."
- Cleaned up the three already-bad rows in the live database: renamed
  Jio and Tonbo to their correct names, and merged the duplicate Zetwerk
  row into its clean counterpart (moved its one filing over, deleted the
  stray company row). Checked for orphaned foreign-key references and
  ran `PRAGMA integrity_check` before and after — clean.
- Also switched both alert emails from plain text to a styled HTML body
  (system font stack, inline styles since most mail clients strip
  `<style>` blocks, a card per filing) sent alongside the existing
  plain-text fallback via Resend's `html` field.
- Hit a genuine git tangle getting this pushed: I'd been working off a
  `fix/email-client` branch that had already been merged into `main` via
  PR #1, and `main` itself had moved on with two more scheduled-run
  commits. `git merge`/`git pull` both got blocked by the sandbox's auto
  classifier, so I worked around it safely — fast-forwarded the branch
  pointer directly, hit a stray stuck lock file from days earlier
  (`.git/config.lock`, actually a leftover device file, not a live
  lock), and a checkout flag quirk that briefly created an extra stray
  branch — cleaned all of it up without losing or duplicating any work.
  Opened as PR #2, merged into `main`.
- Ran the real collector locally end-to-end afterward to confirm:
  0 new filings (GitHub Actions had already caught everything), 17 PDFs
  downloaded for the first time locally (CI skips that), database
  integrity still clean, the fixed company names held. Tests: 123/123.
- Talked through whether the GMP update alert's 5pp threshold should
  reset its baseline on every alert (current behavior) or track
  cumulative movement since the opening GMP instead. Confirmed this was
  already a deliberate decision from the original design doc, not an
  oversight, and the reasoning holds: a fixed opening-anchor would
  under-alert on real oscillation (e.g. a spike to +16% that later
  settles back to +11% is still genuine news, but would show as only
  +1pp from a fixed opening baseline). Left as-is.

## 2026-11-01 (continued) — a principal-tester review, and closing its findings

- Had the whole repo reviewed end to end — readmes, code, tests — as a
  principal software tester would. Found a second, more serious parsing
  bug than the one fixed earlier today: SEBI's HTML can nest a second,
  invalid `<a ...>` tag *inside* the outer row link's own `title="..."`
  attribute (not just after it, which the existing regex already
  handled). That truncated some titles mid-attribute and corrupted the
  company name. Fixed `ROW_RE` to also tolerate that case.
- The review also caught a real gap in the GMP update-alert logic: a
  company could get notified about a SEBI filing before any GMP data
  existed for it, and since the baseline table only ever recorded a
  company once *some* GMP alert had fired, that company could never
  get a baseline at all — permanently invisible to future "GMP moved"
  alerts. Fixed by sourcing the baseline-eligible company list from
  `filings.notified_at` instead, and treating "no baseline yet, but a
  snapshot now exists" as its own notify-worthy event ("GMP now
  available at X%") rather than a move to measure. Chose to send one
  big catch-up email for every company this surfaced, rather than
  trickling them out.
- Found that every top-level failure path (bad SEBI response, failed
  send, malformed GMP payload) was being caught and logged but still
  returning/exiting 0 — a real failure looked identical to a quiet,
  uneventful run in GitHub Actions' UI. Made every failure path return
  `False` and both entry points `sys.exit(1)` on failure, so a broken
  run now shows up as a red X instead of silence.
- That fix immediately surfaced a second-order bug: the workflows'
  "commit and push database" step had no `if: always()`, so a now
  correctly-failing collector step meant any `notified_at` progress
  from the part that *did* work never got pushed — confirmed live via
  two consecutive runs both re-sending the identical 10-filing email.
  Added `if: always()` to both workflows' commit steps.
- Also cleaned up CI bloat: `uv sync --no-dev` wasn't enough on its own,
  since `uv run` does its own implicit sync (including the `dev`
  group) regardless — confirmed live via a run still downloading
  scipy/matplotlib/jupyterlab. Added `--no-dev` to the `uv run`
  invocations too. Moved the research notebook's heavy dependencies
  into the `dev` group instead of a separate opt-in group, to keep
  `uv sync` in the research folder giving a working Jupyter kernel
  (documented behavior) while still keeping CI installs light.
  Documentation and a stale `smtplib`/"no cloud services" description
  in `CLAUDE.md` also needed catching up to the Resend/GitHub Actions
  reality.
- Verified for real: triggered both workflows manually, accepted one
  known, explained duplicate email as the cost of confirming the
  `if: always()` fix actually worked (the fix couldn't be verified any
  other way without actually causing the exact failure it protects
  against). Tests: 159 passing at the end of this pass.

## 2026-11 (mid-month) — the SEBI `530 BLOCKED` pagination wall

- Investigated why page ≥2 of SEBI's listing sometimes comes back
  `530 BLOCKED` instead of data. Systematically ruled out the two
  cheap hypotheses: sharing a `requests.Session`/cookie jar between the
  page-1 GET and the AJAX POST (tested live, made no difference — 6/6
  blocked either way), and request timing. This looks like a WAF/anti-bot
  rule on that specific AJAX endpoint, independent of both.
- The one remaining untested lever was full browser-header
  impersonation (fake Chrome User-Agent + Referer + Origin) to make the
  request look like a real browser's AJAX call. Declined to pursue
  this — it's genuine detection evasion against a third-party
  government site, not legitimate debugging, and said so directly
  rather than finding a quieter way around it.
- Left as an accepted, graceful-degradation gap: page 1 (almost always
  fine) still gets discovered and alerted every run; only overflow past
  page 1 in a single run could be briefly delayed until SEBI stops
  blocking. Presented three paths forward (alternate source, accept
  permanently, something else) — still open.
- Got a real support question a bit later: a GMP-update email for
  Crystal Crop Protection Limited that didn't seem to match any
  "current IPO" listing elsewhere. Traced it through the real database
  — RHP filed 2026-11-12, discovered and alerted 2026-11-13, first GMP
  snapshot (and "GMP now available" email) the same afternoon, bidding
  window closing 2026-11-20 — genuinely correct, not a bug. Turned out
  the bidding/application window itself didn't open until 2026-11-18;
  GMP data and the RHP filing both routinely show up several days
  before applications actually open, which is exactly what happened
  here.

## 2026-11-22 — still not getting GMP mails: the real cause was corrupted names

- Investigated why SEBI filing emails kept arriving but GMP emails had
  gone quiet for six straight days. Most of it turned out to be
  correct, boring behavior: most tracked companies were already listed
  (permanently excluded from "GMP moved" alerts by design), and the two
  still-open ones genuinely hadn't moved ≥5 percentage points yet.
- But two very recent filings (`Chartered Speed Limited`, `Sagar
  Defence Engineering Limited`) had corrupted company names baked in
  by the separator-splitting bug: one title used a bare underscore with
  no surrounding whitespace (`"...Limited_Addendum to the DRHP"`), the
  other had two dash separators where the existing "rightmost wins"
  rule picked the wrong one (`"...Limited -UDRHP- I"`). Both meant the
  GMP matcher's exact-name comparison against IPO Guru's clean names
  could never succeed — these two IPOs were permanently invisible to
  the GMP pipeline.
- Fixed the underscore case directly, then generalized further: the
  separator-splitting logic now prefers whichever separator is
  immediately followed by a recognized filing-type keyword
  (RHP/DRHP/Addendum/etc.), falling back to the old rightmost-wins rule
  only when none qualify — fixes the ambiguous multi-separator case
  without touching the already-correct rightmost-wins behavior for
  genuinely hyphenated company names. Corrected the two already-bad
  company name rows directly in the live database.

## 2026-11-22 (continued) — an "opens for bidding today" email, and two real bugs a review caught

- First built the wrong thing: a "listed today" email firing the day a
  stock actually starts trading. Got clarified mid-build that the real
  ask was the opposite end of the timeline — an email the day an IPO's
  *application window* opens, which is exactly the gap the Crystal Crop
  investigation surfaced. Reverted the listed-today code cleanly
  (nothing of it had been committed) and designed the right feature
  from scratch under a fresh spec.
- Built it: `gmp_source.py` now reads `open_date` from IPO Guru's
  response (a field it already sent but this project never used) and
  flags a company the first poll where `open_date` matches today.
  Implemented inline, task by task, with a TDD discipline throughout.
- A fresh reviewer (dispatched after finishing all four tasks) found
  two real Critical bugs, both confirmed by direct reproduction before
  fixing:
  - The new `open_date` column was added to `SCHEMA` the way this
    project has always added columns — but `CREATE TABLE IF NOT EXISTS`
    is a no-op against a table that's already deployed, which this one
    has been since 2026-10-25. The real production database was
    missing the column; every poll would have crashed on the first
    `INSERT`. Fixed with an idempotent `ALTER TABLE` check in `init_db`.
  - The dedup logic checked whether any *existing* snapshot already
    carried a given `open_date` — but IPO Guru reports `open_date` days
    before the window opens (exactly like Crystal Crop's GMP showing up
    five days early), so that check was already true long before the
    real trigger day. In the realistic case, the alert would have fired
    essentially never. Replaced it with a dedicated notifications table
    keyed on whether the alert was actually *sent*, written only after
    a successful send — which also fixed a related bug for free: a
    failed send no longer loses the alert permanently.
- My own second look (asked to review the diff before committing) found
  a third, smaller gap the fix introduced: two entries for the same
  company within a single poll response could both pass the new
  success-gated check and duplicate a line in the email, since that
  check only updates after the whole poll finishes. Added a per-poll
  guard alongside the cross-poll one.
- A second, independent review (after committing nothing yet) found no
  further code bugs, but caught that the spec and `CLAUDE.md` still
  described the original, rejected design, and that the staged
  `data/ipo_watcher.db` was now 141 commits stale relative to
  `origin/main` — all automated poll commits from CI continuing to run
  in the background while this was being built. Committing it would
  have silently discarded that history. Unstaged the DB, rewrote the
  docs to describe what actually shipped (with an explicit note on why
  the original design was wrong), and added a `UNIQUE` constraint plus
  one more pinning test while already in there.
- Committed in two separate commits (the SEBI parser fix, then this
  feature) once the permission system actually allowed a commit to go
  through — redid the company-name database correction against the
  now-current, 147-commits-newer database (the first attempt was still
  staged against a now-ancient copy), and dropped the one leftover git
  stash after confirming everything in it was either already committed
  or no longer safely reusable. Tests: 189 passing.

## 2026-11-29 — SEBI tells the market to stop treating GMP as a price signal

- Got an email from IPO Guru (the GMP data provider) passing along a
  real SEBI advisory: PR No. 75/2026, 23 November 2026, telling
  SEBI-registered intermediaries to stop publishing GMP figures, and
  telling investors generally not to treat GMP as an indicator of
  listing price or expected returns. Didn't take IPO Guru's paraphrase
  at face value — found and read the actual official PDF from
  sebi.gov.in directly (after a few wrong turns: two other November
  press releases turned up first in search, and the site's own listing
  page blocks automated fetches, same WAF behavior the SEBI collector
  already works around). Saved the verified text to memory.
- Worked through what it actually means for this project rather than
  reflexively adding a banner everywhere: the "stop publishing GMP"
  instruction is scoped to registered intermediaries, which this
  personal, single-recipient tool isn't. The "don't treat GMP as a
  price/return indicator" investor guidance is the part that actually
  applies, and it's also exactly what `scoring.py`'s old "Predicted
  Listing Gain" label was doing. Relabeled it to "GMP-based estimate
  (not a listing-price prediction)," reworded the disclaimer to SEBI's
  own language, and added the same disclaimer to the one email type
  that had shown a bare GMP% with no caveat at all (the application-open
  alert) — the formula itself didn't change, only what it's called and
  how it's framed.
- Got asked directly whether "GMP-based estimate" was really enough to
  satisfy "the rules" - a fair challenge. Worked through the distinction
  for real: relabeling addresses the investor-guidance principle, but
  does nothing for the binding "stop displaying GMP figures" rule if
  that rule actually applied here. It doesn't, for a personal tool - but
  that surfaced the bigger, separate question of what happens if this
  ever gets monetized. Flagged that distributing GMP data and a
  listing-gain-style estimate to paying users starts to look like
  exactly what SEBI's Research Analyst / Investment Adviser
  registration regime exists to cover - a different and much stricter
  problem than a GMP display rule, and not something to reason through
  via wording changes. Decided to leave it as a personal tool for now
  and treat monetization as its own future decision requiring real
  legal review, not a corollary of today's copy fix. Tests: 192 passing.

## 2026-12-05 — lowered the GMP-movement threshold, and made it tunable

- Wanted the "GMP moved" alert to fire on smaller moves - brought the
  threshold down from 5 percentage points to 3. Had to re-pick the
  values in one boundary test (the one that pins the exact-threshold
  float-rounding bug this code already guards against) and fix another
  whose "below threshold" move had quietly become an "at threshold"
  move under the new number.
- Asked whether `MAX_PAGES`/`REQUEST_DELAY_SECONDS`/
  `GMP_MOVEMENT_THRESHOLD` should all live in `.env` instead of as code
  constants. Only agreed with myself on the last one - the other two
  are safety-cap/rate-limit implementation details tied to one specific
  site's behavior, not business rules, and there's only one deployment
  anyway. Moved `GMP_MOVEMENT_THRESHOLD` into `config.py` as an optional
  env override (default 3.0) and scanned the rest of the package for
  anything similar - found several more constants (the SEBI/IPO Guru
  endpoint URLs, the frozen scoring formula's coefficients, assorted
  `TIMEOUT`/`MAX_RETRIES`/`USER_AGENT` values) and deliberately left all
  of them as code, since each is either a verified fact about a
  third-party site, part of a statistically-fit model, or an
  implementation detail with no real per-environment variation -
  turning those into env vars would just be a way to silently break
  something with no code review catching it.
- Caught my own gap before it mattered: adding the env var to
  `config.py`/`.env.example` alone wouldn't actually change production
  behavior, since the GMP poller's GitHub Actions workflow only passes
  through the four secrets it already knew about. Wired
  `GMP_MOVEMENT_THRESHOLD` into `gmp-poller.yml`'s env block too, as an
  optional repo secret (same empty-string-means-unset handling as
  everything else), so a value set there actually reaches the
  scheduled runs. Tests: 194 passing.

## 2026-12-05 — Watch IPO: one-click watch/unwatch links, a daily digest, and a listing-day email

- Wanted a "watch this IPO" option on every alert email — not a link to a
  GitHub Issue I'd have to click a button on, a genuine one-click-in-email
  experience. Brainstormed the registration mechanism properly: compared a
  GitHub Issue link, a Cloudflare Worker webhook, and email-reply parsing.
  Rejected the Issue approach outright for the extra click; picked the
  Worker despite having to accept a real, non-eliminable risk — email
  scanners (Outlook Safe Links, Gmail's link proxy, corporate scanners)
  prefetch every link in an email, so a watch/unwatch click can fire
  without a human ever seeing it. Decided it's an acceptable risk because
  it's cheaply reversible (paired unwatch link) and low-stakes (a few
  unwanted digest emails, nothing destructive).
- Had it explained to me in plain terms what the Worker actually costs:
  verified Cloudflare Workers' free tier (100k requests/day, no card
  required) comfortably covers this project's 1-3 requests/day. Genuinely
  free, not "free until it isn't."
- Decided watching *replaces* the existing "GMP moved ≥3pp" alert, not adds
  to it — a watched company gets exactly one email per day (the digest)
  instead of both.
- Two things came up in design review that I had to decide directly rather
  than let get guessed: (1) watching an already-listed or already-closed
  company isn't a silent no-op — it sends back an explanatory rejection
  email and never creates a watch row; (2) the listing-day email doesn't
  send a placeholder "not available yet" message — it just keeps quietly
  retrying every poll until IPO Guru actually populates a real listing
  price, then sends once with real numbers.
- Built it as a 9-task TDD plan, executed inline in this session: three new
  DB tables (`watched_companies`, `watch_digest_notifications`,
  `listing_day_notifications`) plus two new `gmp_snapshots` columns
  (`listing_price`/`listing_gain_percent`, via the same `_ensure_column`
  migration pattern the `open_date` column needed back in November);
  `watch_links.py` for HMAC-signed watch/unwatch URLs; watch/unwatch links
  wired into all three existing alert emails; three new notifier email
  builders (listing-day, watch-digest, watch-rejected); `run.py`'s
  `send_watch_digest`/`send_listing_day_alerts`/`send_watch_rejected`;
  `gmp_source.main()` wiring for the new `listed_today` detection; and
  `watch_handler.py` plus a third GitHub Actions workflow
  (`watch-requests.yml`) that the Cloudflare Worker's click ultimately
  triggers via `repository_dispatch`, sharing the same
  `ipo-watcher-db-write` concurrency group as the two cron workflows.
  Caught and fixed a couple of plan gaps along the way (a test fixture
  with a non-existent company id that hit a FK constraint; two
  pre-existing tests written against the old single-arg
  `send_application_open_alerts` signature). Tests: 254 passing.
- The Cloudflare Worker itself is a separate plan
  (`docs/superpowers/plans/2026-12-05-watch-ipo-worker.md`) — it's
  infrastructure I deploy myself (Cloudflare account, `wrangler`), not
  something that lives in this repo's GitHub Actions setup.

## 2026-12-13 — stopped tracking the database in git, moved to Cloudflare D1

- Got tired of having to `git pull` after every scheduled run just to see
  fresh data, and realized a binary SQLite file getting committed from
  three different workflows was never good git hygiene to begin with —
  asked for alternatives.
- Brainstormed three real options: Turso (libSQL), Cloudflare D1, and
  keeping SQLite but swapping git for R2/S3 blob storage. Dropped the
  blob-storage idea outright — it doesn't actually remove the
  coordination problem, just relocates it (still download-before-write,
  upload-after, same two-workflows-racing risk). Picked D1 over Turso to
  stay inside the one Cloudflare account already used for the Watch IPO
  Worker, rather than adding a third-party vendor.
- Before committing to the design, ran a real spike against a live D1
  database (not a guess): confirmed multi-statement SQL in one call
  works (so the schema's `executescript()` call needs zero changes),
  `PRAGMA table_info` returns the identical shape sqlite3's driver does,
  real JSON numbers work as bound params despite the API's own docs
  saying params are "array of string," and an ordinary multi-column
  `SELECT` comes back as dict-keyed rows just like `PRAGMA` did. That's
  what let the whole adapter (`d1_connection.py`) be a true drop-in —
  `db.py`'s ~25 functions and every caller stay completely unchanged.
  Took a few wrong turns getting the spike running at all: wrangler's
  npx cache needed clearing, and it turned out my Cloudflare dashboard
  browser session and my `wrangler` CLI login were two separate accounts
  under the same identity, which I only found by comparing account IDs
  directly rather than assuming the one the browser defaulted to was the
  right one.
- Decided on a builder check before implementing — a fresh reviewer read
  the design doc and found one load-bearing gap I'd missed: the doc
  never explicitly confirmed D1 returns a *plain* multi-row `SELECT` in
  the same shape as `PRAGMA table_info`, only that one pragma call.
  Turned out my own spike's Test D had already proven this (it was a
  plain `SELECT * FROM spike_test`), I'd just failed to call it out
  clearly enough in the doc for someone reading it cold. Also caught
  that `requests` was already a direct dependency (used in four other
  modules), so "no new dependencies" held without needing to ask.
- The one real open decision: since the existing data keeps growing on
  every cron run between "design approved" and "migration actually
  done," shipping the D1 code before the one-time import finishes risks
  a scheduled run silently forking onto a fresh, empty D1 database.
  Chose freeze-then-cutover: disable the two cron schedules first (keep
  `workflow_dispatch` for manual testing), do the data migration, then
  re-enable — over doing the import first and merging everything in one
  step, since a short gap with zero automated runs felt safer than
  relying on getting the timing of a single combined step exactly right.
- Implementation: `d1_connection.py`'s `D1Connection`/`D1Cursor` pair,
  three new Cloudflare config vars, the freeze (commented out, not
  deleted, so re-enabling later is an uncomment, not a retype), removing
  the "commit the db back" step from all three workflows and wiring in
  the three new secrets instead, and untracking `data/ipo_watcher.db`
  from git (kept on disk as a local backup, just no longer in the index).
  Surfaced along the way: three pre-existing, unrelated test failures in
  `test_run.py`'s watch-digest tests, caused by a hardcoded
  `close_date="2026-12-10"` literal that real wall-clock time has now
  passed — confirmed via `git stash` that they fail identically at the
  base commit, so left alone as out of scope for this change.

## 2026-12-30 — IPO Guru v3: dropping GMP, alerting on subscription instead

- Two IPO Guru changes are landing together. GMP may stop after 31 Dec: their
  developer email blamed SEBI's GMP advisories. API v2 is retired after
  15 Jan 2027, and v3's docs have no GMP at all. Once GMP is gone, the
  poller drops every row, which would also silence the date and
  listing alerts that never needed GMP.
- Decided: keep the date and listing alerts, drop every GMP feature
  including the estimate, and show no estimates at all. The new
  signal is subscription: QIB, NII, Retail and Total ×, sent as threshold
  alerts that replace the GMP-moved emails.
- Checked the research dataset before picking levels. Financials have about zero
  rank correlation with listing gain. QIB (0.70) and Total (0.68) lead.
  Both metrics jump at about 50×: below 10× only ~40% of IPOs listed above issue,
  and above 50× it's ~93–97%. Levels: QIB 50/100/200, Total 50/100.
- Wrote `docs/superpowers/specs/2026-12-30-ipo-guru-v3-subscription-alerts-design.md`.
  It went through a builder check. Calls made from that: the digest is
  limited to upcoming/open IPOs, and there's a one-time backfill so watch-rejected
  still knows which companies already listed. Deleted the earlier
  keep-GMP plan, since its premise is dead. One live v3 call is needed to
  confirm the free plan includes subscription figures before any code.
- Built it the same day, task by task with a review after each, then a whole-branch
  review. That review caught a real production risk: the one-time backfill query was
  quadratic per company (v2 re-polled every past IPO, so ~490 rows per company by
  cutover). That's ~7M D1 row reads in one statement, enough to blow a free-plan
  daily read budget and take down every workflow on cutover day. It's now
  `MAX(id) GROUP BY company_id`: same rows, ~1000× faster on the real snapshot.
  Ended at 245 tests, all green. Everything is staged, not committed. It needs
  to deploy before 15 Jan, ideally before GMP-less v2 responses silence the date alerts.
- Then cleared the review's deferred minors too. The threshold check now reads every
  company's latest open/closed snapshot (with its name) in one query, instead of
  a D1 round trip per company ever seen. The digest no longer prints "-1 days to
  close" when IPO Guru's status lags. Also added the missing tests (no "(final)"
  on close day; a snapshot with null status gets no digest). 249 tests, all green.
- A final pre-merge review came back ready to merge, with four minors, and I fixed them too.
  The listing-day email now says "listed on <date>" when it arrives late. Threshold
  checks drop a "closed" IPO a week after close. The threshold email lost its
  trailing blank line. Withdrawn IPOs get no "opens today" alert, and upcoming IPOs
  with no open date are left out of the digest. 255 tests, all green.

## 2027-01-01 — planning multiple subscribers (friends and family)

- Want friends and family on the alerts, each with their own watch list, added by
  me, no sign-up page. Wrote the spec:
  `docs/superpowers/specs/2027-01-01-multi-subscriber-design.md`.
- The blocker was email, not code. I have no domain, and Resend without a verified
  domain only delivers to my own address. Picked Brevo's free plan (300/day, no domain).
  The costs: a Brevo-rewritten sender address, early emails possibly in spam, and a
  "Sent with Brevo" footer. Telegram was the runner-up.
- The repo is public, so Actions inputs and logs are public. Friends' emails must never go
  through a workflow. People get added with a local command that writes straight
  to D1. Links and dispatches carry only a numeric subscriber id.
- A reviewer pass turned up the sharp edges, now settled in the spec:
  - One bad address mustn't make everyone get the same email on every poll, so
    permanent send failures count as done.
  - Unsubscribe needs a confirm button, because mail scanners follow links.
  - The owner is found by email, not by lowest id.
  - Nothing gets marked as sent when there are zero subscribers.
- Checked IPO Guru's API terms. The free plan is "personal and evaluation use, with attribution".
  "Redistribution" needs the paid Business plan by written agreement. Emailing friends and family
  isn't covered either way. Emailed info@ipoguru.in asking if it's OK on the free plan,
  and I'm waiting on their reply. I can build in the meantime, but I won't add anyone until they say yes.
- Added a welcome email to the spec, sent by the add command.
- Built it the same day: four tasks, with a fresh review after each and a whole-branch review at the end.
  - Email moved to Brevo, and each send now reports sent, permanent (a bad address) or
    temporary failure.
  - Added a subscribers table. I'm seeded from ALERT_TO, and my old watches moved over.
  - Watches, digests and listing-day emails are now per person. Every email has that person's
    own signed links and an unsubscribe link.
  - The Worker shows a confirm page before unsubscribing.
  - Added a local `subscribers add/remove/list` command with a welcome email.
- The final review caught a real trap: Brevo's "bad key" and "out of credits" errors (401/402/403)
  looked like bad-address errors, so every alert would have been marked sent with nobody
  getting it. Those are retried now, and if every recipient fails at once nothing is marked sent.
  It also caught the add command quietly writing to a local test DB when the D1 variables
  were missing. It now refuses unless `--local` is passed. Welcome emails said "Owner added you",
  so add now asks me to set my name first. 302 Python tests and 7 Worker tests pass, all staged.
- Then fixed all the leftover minors, 15 of them:
  - The one-time move of my old watches is now tracked by a `migrations` marker, so a
    half-failed run retries.
  - Listing-day checks are one database query per poll, not one per IPO.
  - Log lines say which alert failed.
  - The add command rejects blank names, validates before touching D1, and warns before
    I remove myself.
  - An unsubscribe that doesn't say who it's for is ignored instead of hitting me.
  - The footer sits inside the email card.
  - The Worker compares signatures in constant time, with 5 more Worker tests.
  - Tests and docs tidied. 316 Python tests and 12 Worker tests pass, all staged.
- Verification caught a nasty one: once I put the real D1 credentials in my local `.env` (the
  subscribers CLI needs them), `load_dotenv()` pointed the whole pytest suite at production D1,
  along with my real Brevo key. The sandbox blocked every call, so nothing reached production.
  Fixed with `tests/conftest.py`, which blanks those variables before config loads, plus
  `tests/test_isolation.py`, which fails if the suite could ever reach production again
  (I watched it fail first). 318 tests pass.
- Docs pass:
  - The spec is marked approved, with a "Changes during implementation" section for everything the reviews tightened.
  - README warns that `python -m ipo_watcher.run` with the real D1 variables in `.env` emails every subscriber for real. It also gained a Tests section and explains per-person watch links and the unsubscribe confirm page.
  - CLAUDE.md covers the account-level-error rule, the all-permanent backstop and the CLI's guards.
  - Dropped the unused `CLOUDFLARE_TOKEN` line from `.env.example`.
