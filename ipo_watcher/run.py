import datetime
import logging
import logging.handlers
import os
import time

from . import config, db, sebi_source, downloader, notifier, watch_links

MAX_PAGES = 20  # safety cap; normal runs stop once a page yields nothing new
REQUEST_DELAY_SECONDS = 0.5  # courtesy delay between outbound requests
log = logging.getLogger("ipo_watcher.run")


class _ISTFormatter(logging.Formatter):
    """Renders log timestamps in IST regardless of the machine's local timezone."""

    def formatTime(self, record, datefmt=None):
        dt = datetime.datetime.fromtimestamp(record.created, tz=config.IST)
        return dt.isoformat(timespec="seconds")


def setup_logging():
    os.makedirs(os.path.dirname(config.LOG_PATH) or ".", exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        config.LOG_PATH, maxBytes=5 * 1024 * 1024, backupCount=3
    )
    handler.setFormatter(_ISTFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)


def _resolve_document_url(row):
    detail_html = sebi_source.fetch_detail_page(row.source_page_url)
    return sebi_source.parse_detail(detail_html)


def discover_new_filings(conn):
    page_no = 1
    while page_no <= MAX_PAGES:
        try:
            html = sebi_source.fetch_listing_page(page_no)
        except Exception:
            log.exception("Failed to fetch listing page %s", page_no)
            return False
        rows = sebi_source.parse_listing(html)
        if not rows:
            if page_no == 1:
                log.warning("Listing page 1 parsed to zero rows; parser or site may be broken")
                return False
            break
        any_new = False
        newly_inserted = 0
        for row in rows:
            existing = conn.execute(
                "SELECT 1 FROM filings WHERE source_page_url = ?", (row.source_page_url,)
            ).fetchone()
            if existing:
                continue
            try:
                document_url = _resolve_document_url(row)
            except Exception:
                log.exception("Failed to fetch/parse detail page %s", row.source_page_url)
                continue
            finally:
                time.sleep(REQUEST_DELAY_SECONDS)
            if document_url is None:
                log.warning("No PDF found on detail page %s", row.source_page_url)
                continue
            result = db.upsert_filing(
                conn,
                company_name=row.company_name,
                filing_type=row.filing_type,
                filing_date=row.filing_date,
                document_url=document_url,
                source_page_url=row.source_page_url,
            )
            if result["is_new_filing"]:
                any_new = True
                newly_inserted += 1
        log.info(
            "Listing page %s: parsed %d row(s), %d newly inserted",
            page_no, len(rows), newly_inserted,
        )
        if not any_new:
            break
        page_no += 1
    return True


def download_pending_pdfs(conn):
    downloaded = 0
    for filing in db.get_filings_needing_download(conn):
        dest_path = downloader.build_pdf_path(
            config.PDF_DIR,
            filing["company_name"],
            filing["filing_date"],
            filing["filing_type"],
            filing["dedup_key"],
        )
        try:
            sha256 = downloader.download_pdf(filing["document_url"], dest_path)
        except Exception:
            log.exception("Failed to download PDF for filing id %s", filing["id"])
            continue
        finally:
            time.sleep(REQUEST_DELAY_SECONDS)
        db.set_pdf_info(conn, filing["id"], dest_path, sha256)
        downloaded += 1
    log.info("Downloaded %d PDF(s)", downloaded)


def _attach_watch_link(conn, row, company_id):
    """Sets watch_link_text/watch_link_url on row, or leaves both unset if
    the Worker isn't configured yet (watch_links returns None)."""
    if db.is_watching(conn, company_id):
        url = watch_links.build_unwatch_url(company_id)
        text = "Stop watching"
    else:
        url = watch_links.build_watch_url(company_id)
        text = "Watch this IPO"
    if url is not None:
        row["watch_link_text"] = text
        row["watch_link_url"] = url


def send_pending_alert(conn):
    rows = db.get_unnotified_filings(conn)
    if not rows:
        log.info("No new filings to alert on")
        return True
    enriched_rows = []
    for r in rows:
        row = dict(r)
        _attach_watch_link(conn, row, row["company_id"])
        enriched_rows.append(row)
    ok = notifier.send_alert(enriched_rows)
    if ok:
        db.mark_notified(conn, [r["id"] for r in rows])
        log.info("Sent alert email for %d filing(s)", len(rows))
        return True
    else:
        log.error("Failed to send alert email for %d filing(s); will retry next run", len(rows))
        return False


def send_listing_day_alerts(rows):
    return notifier.send_listing_day_alert(rows)


def send_watch_rejected(company_name, reason):
    return notifier.send_watch_rejected_email(company_name, reason)


def send_application_open_alerts(conn, rows):
    """Thin wrapper so gmp_source.py's cron entry calls into run.py for
    alerting, keeping gmp_source.py as
    pure fetch/store. Also attaches each row's watch/unwatch link."""
    for row in rows:
        _attach_watch_link(conn, row, row["company_id"])
    return notifier.send_application_open_alert(rows)


def send_watch_digest(conn):
    today = datetime.datetime.now(config.IST).date().isoformat()
    rows = []
    for company_id in db.get_watched_company_ids(conn):
        s = db.get_latest_snapshot(conn, company_id)
        if s is None or s["status"] not in ("upcoming", "open"):
            continue
        if s["status"] == "upcoming" and s["open_date"] is None:
            # No date yet means nothing useful to report, and such a row can
            # sit frozen outside the 20-row window - skip rather than repeat
            # "not yet available" every day.
            continue
        if db.has_sent_watch_digest_today(conn, company_id, today):
            continue
        company_row = conn.execute("SELECT name FROM companies WHERE id = ?", (company_id,)).fetchone()
        close_date = s["close_date"]
        days_to_close = None
        if close_date is not None:
            days_to_close = (datetime.date.fromisoformat(close_date) - datetime.date.fromisoformat(today)).days
        digest_row = {
            "company_id": company_id,
            "company_name": company_row["name"],
            "status": s["status"],
            "close_date": close_date,
            "days_to_close": days_to_close,
            "qib_times": s["qib_times"], "nii_times": s["nii_times"],
            "retail_times": s["retail_times"], "total_times": s["total_times"],
        }
        _attach_watch_link(conn, digest_row, company_id)
        rows.append(digest_row)
    if not rows:
        return True
    if notifier.send_watch_digest_email(rows):
        for r in rows:
            db.record_watch_digest_notification(conn, r["company_id"], today)
        return True
    return False


def main(skip_pdf_download=False):
    setup_logging()
    os.makedirs(os.path.dirname(config.DB_PATH) or ".", exist_ok=True)
    conn = db.connect(config.DB_PATH)
    db.init_db(conn)
    ok = True
    try:
        if not discover_new_filings(conn):
            ok = False
        if not skip_pdf_download:
            download_pending_pdfs(conn)
        if not send_pending_alert(conn):
            ok = False
    except Exception:
        log.exception("Unhandled error in ipo_watcher run")
        raise
    finally:
        conn.close()
    return ok


THRESHOLD_LEVELS = {"qib": (50.0, 100.0, 200.0), "total": (50.0, 100.0)}
CLOSED_ELIGIBLE_DAYS = 7
_THRESHOLD_LABELS = {"qib": "QIB", "total": "Total"}


def send_subscription_threshold_alerts(conn):
    today = datetime.datetime.now(config.IST).date().isoformat()
    rows, to_record = [], []
    stale_before = (datetime.date.fromisoformat(today) - datetime.timedelta(days=CLOSED_ELIGIBLE_DAYS)).isoformat()
    for s in db.get_latest_snapshots_with_status(conn, ("open", "closed")):
        # A "closed" snapshot that never flips to "listed" (e.g. it fell out of
        # the 20-row window) has frozen figures; stop checking it after a week.
        if s["status"] == "closed" and (s["close_date"] is None or s["close_date"] < stale_before):
            continue
        company_id = s["company_id"]
        crossed, levels_by_metric = [], {}
        for metric, levels in THRESHOLD_LEVELS.items():
            v = s[f"{metric}_times"]
            if v is None:
                continue
            reached = [l for l in levels if v >= l]
            done = db.get_notified_threshold_levels(conn, company_id, metric)
            new = [l for l in reached if l not in done]
            if new:
                crossed.append(f"{_THRESHOLD_LABELS[metric]} crossed {max(new):g}×")
                levels_by_metric[metric] = reached
        if not crossed:
            continue
        row = {
            "company_name": s["company_name"], "crossed": crossed,
            "qib_times": s["qib_times"], "nii_times": s["nii_times"],
            "retail_times": s["retail_times"], "total_times": s["total_times"],
            "close_date": s["close_date"],
            "is_final": s["close_date"] is not None and today > s["close_date"],
        }
        _attach_watch_link(conn, row, company_id)
        rows.append(row)
        to_record.append((company_id, levels_by_metric))
    if not rows:
        return True
    if not notifier.send_subscription_threshold_alert(rows):
        log.error("Failed to send subscription threshold alert for %d IPO(s)", len(rows))
        return False
    for company_id, levels_by_metric in to_record:
        for metric, levels in levels_by_metric.items():
            db.record_threshold_notifications(conn, company_id, metric, levels)
    log.info("Sent subscription threshold alert for %d IPO(s)", len(rows))
    return True


if __name__ == "__main__":
    import argparse
    import sys
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-pdf-download", action="store_true")
    args = parser.parse_args()
    sys.exit(0 if main(skip_pdf_download=args.skip_pdf_download) else 1)

