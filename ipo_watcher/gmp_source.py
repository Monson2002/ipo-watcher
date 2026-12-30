import datetime
import logging
import math
import os
import re
import time
from dataclasses import dataclass

import requests

from . import config, db

log = logging.getLogger("ipo_watcher.gmp_source")

USER_AGENT = "Mozilla/5.0 (compatible; ipo-watcher/1.0)"
TIMEOUT = 20
MAX_RETRIES = 3
RETRY_SLEEP_SECONDS = 3
# ponytail: Free plan max 20 rows ~ 3 weeks of mainboard IPOs; upgrade path Starter (50 rows) or a second `status=listed` call (quota).
IPOS_URL = "https://www.ipoguru.in/api/v3/mainboard-ipos?limit=20"

_PAREN_RE = re.compile(r"\s*\([^)]*\)\s*$")
_SUFFIX_RE = re.compile(r"\b(ltd|limited|pvt|private|ipo)\b\.?", re.IGNORECASE)
_CLOSE_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _today():
    return datetime.datetime.now(config.IST).date().isoformat()


def _parse_optional_float(value):
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _parse_close_date(value):
    if isinstance(value, str) and _CLOSE_DATE_RE.match(value):
        return value
    return None


@dataclass
class IpoRow:
    company_name: str
    status: str | None = None
    open_date: str | None = None
    close_date: str | None = None
    listing_date: str | None = None
    listing_price: float | None = None
    listing_gain_pct: float | None = None
    qib_times: float | None = None
    nii_times: float | None = None
    retail_times: float | None = None
    total_times: float | None = None


def _extract_entries(response_json):
    """Defensively pulls the entry list out of an IPO Guru API response. Each
    bail-out here matches a real malformed-payload shape seen possible from
    a third-party API: a non-dict top-level response, a "data" value that
    isn't a list, or an individual entry that isn't a dict — any of which
    would otherwise raise AttributeError deep in the per-entry loop below
    and abort the whole poll over one bad row."""
    if not isinstance(response_json, dict):
        return []
    data = response_json.get("data")
    if not isinstance(data, list):
        return []
    return data


def parse_ipo_listing(response_json):
    rows = []
    for entry in _extract_entries(response_json):
        if not isinstance(entry, dict):
            continue
        company_name = entry.get("name")
        if not isinstance(company_name, str) or not company_name:
            continue
        status = entry.get("status")
        rows.append(IpoRow(
            company_name=company_name,
            status=status if isinstance(status, str) and status else None,
            open_date=_parse_close_date(entry.get("open_date")),
            close_date=_parse_close_date(entry.get("close_date")),
            listing_date=_parse_close_date(entry.get("listing_date")),
            listing_price=_parse_optional_float(entry.get("listing_price")),
            listing_gain_pct=_parse_optional_float(entry.get("listing_gain_pct")),
            qib_times=_parse_optional_float(entry.get("qib_times")),
            nii_times=_parse_optional_float(entry.get("nii_times")),
            retail_times=_parse_optional_float(entry.get("retail_times")),
            total_times=_parse_optional_float(entry.get("total_times")),
        ))
    return rows


def _normalize_name(name):
    name = _PAREN_RE.sub("", name.strip().lower())
    name = _SUFFIX_RE.sub("", name)
    name = re.sub(r"[^a-z0-9]+", " ", name)
    return name.strip()


def match_company(conn, raw_name):
    target = _normalize_name(raw_name)
    matches = [
        row["id"]
        for row in conn.execute("SELECT id, name FROM companies ORDER BY id ASC")
        if _normalize_name(row["name"]) == target
    ]
    if len(matches) > 1:
        log.warning(
            "Multiple companies normalize to %r; using the lowest id (%d)",
            target, matches[0],
        )
    return matches[0] if matches else None


def fetch_gmp_listing():
    last_exc = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            resp = requests.get(
                IPOS_URL,
                headers={"User-Agent": USER_AGENT, "X-API-KEY": config.IPO_GURU_API_KEY},
                timeout=TIMEOUT,
            )
        except (requests.ConnectionError, requests.Timeout) as exc:
            last_exc = exc
            if attempt < MAX_RETRIES:
                time.sleep(RETRY_SLEEP_SECONDS)
            continue
        resp.raise_for_status()
        return resp.json()
    raise last_exc


def poll_gmp_snapshots(conn):
    if not config.IPO_GURU_API_KEY:
        log.error("IPO poll skipped: IPO_GURU_API_KEY is not configured")
        return {"matched": 0, "unmatched": 0, "skipped_errors": 0, "failed": True, "opens_today": [], "listed_today": []}
    try:
        response_json = fetch_gmp_listing()
    except requests.HTTPError as exc:
        log.error("IPO poll aborted: HTTP error %s", exc)
        return {"matched": 0, "unmatched": 0, "skipped_errors": 0, "failed": True, "opens_today": [], "listed_today": []}
    except requests.RequestException as exc:
        log.error("IPO poll aborted: network error %s", exc)
        return {"matched": 0, "unmatched": 0, "skipped_errors": 0, "failed": True, "opens_today": [], "listed_today": []}

    today = _today()
    watched_ids = set(db.get_watched_company_ids(conn))
    rows = parse_ipo_listing(response_json)
    total_entries = len(_extract_entries(response_json))
    skipped_errors = total_entries - len(rows)
    matched = unmatched = 0
    opens_today = []
    opens_today_company_ids = set()
    listed_today = []
    listed_today_company_ids = set()
    for row in rows:
        company_id = match_company(conn, row.company_name)
        if company_id is None:
            unmatched += 1
            log.warning("No company match for IPO Guru entry %r", row.company_name)
            continue
        # Dedup across polls is tracked by a dedicated notifications table,
        # not by whether an ipo_snapshots row already has this open_date —
        # IPO Guru typically reports open_date days before the window
        # opens, so a snapshot carrying it already exists long before
        # "today" ever matches; checking ipo_snapshots itself would
        # permanently block the real trigger day (caught live by review,
        # 2026-11-22). Recording as sent happens only after a successful
        # send (in main()), matching this pipeline's existing retry
        # contract — which means that table alone can't catch two rows for
        # the same company within a single poll response, so a per-poll
        # `opens_today_company_ids` guard covers that case too.
        if (
            row.open_date == today
            and row.status != "withdrawn"
            and company_id not in opens_today_company_ids
            and not db.has_notified_application_open(conn, company_id, row.open_date)
        ):
            opens_today.append({
                "company_id": company_id,
                "company_name": row.company_name,
                "open_date": row.open_date,
            })
            opens_today_company_ids.add(company_id)
        # Listing-day detection is restricted to watched companies and
        # retries until a real listing_price is available (IPO Guru can
        # report status == "listed" before it populates the price) — see
        # 2026-12-05-watch-ipo-design.md's "gmp_source.py changes".
        if (
            company_id in watched_ids
            and row.status == "listed"
            and row.listing_price is not None
            and company_id not in listed_today_company_ids
            and not db.has_notified_listing_day(conn, company_id)
        ):
            listed_today.append({
                "company_id": company_id,
                "company_name": row.company_name,
                "listing_price": row.listing_price,
                "listing_gain_pct": row.listing_gain_pct,
                "listing_date": row.listing_date,
                "qib_times": row.qib_times,
                "total_times": row.total_times,
            })
            listed_today_company_ids.add(company_id)
        db.record_ipo_snapshot(
            conn, company_id, status=row.status, open_date=row.open_date,
            close_date=row.close_date, listing_date=row.listing_date,
            listing_price=row.listing_price, listing_gain_pct=row.listing_gain_pct,
            qib_times=row.qib_times, nii_times=row.nii_times,
            retail_times=row.retail_times, total_times=row.total_times,
        )
        matched += 1
    result = {
        "matched": matched, "unmatched": unmatched, "skipped_errors": skipped_errors,
        "failed": False, "opens_today": opens_today, "listed_today": listed_today,
    }
    log.info(
        "IPO poll: %d matched, %d unmatched, %d skipped (malformed)",
        matched, unmatched, skipped_errors,
    )
    return result


def main():
    from . import run as _run

    _run.setup_logging()
    os.makedirs(os.path.dirname(config.DB_PATH) or ".", exist_ok=True)
    conn = db.connect(config.DB_PATH)
    db.init_db(conn)
    ok = True
    try:
        poll_result = poll_gmp_snapshots(conn)
        if poll_result.get("failed"):
            ok = False
        opens_today = poll_result.get("opens_today") or []
        if opens_today:
            if _run.send_application_open_alerts(conn, opens_today):
                for row in opens_today:
                    db.record_application_open_notification(conn, row["company_id"], row["open_date"])
            else:
                ok = False
        listed_today = poll_result.get("listed_today") or []
        if listed_today:
            if _run.send_listing_day_alerts(listed_today):
                for row in listed_today:
                    db.record_listing_day_notification(conn, row["company_id"])
            else:
                ok = False
        if not _run.send_subscription_threshold_alerts(conn):
            ok = False
        if not _run.send_watch_digest(conn):
            ok = False
    except Exception:
        log.exception("Unhandled error in gmp_source poll or update-alert cycle")
        raise
    finally:
        conn.close()
    return ok


if __name__ == "__main__":
    import sys
    sys.exit(0 if main() else 1)
