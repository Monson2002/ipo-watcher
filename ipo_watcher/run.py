import datetime
import logging
import logging.handlers
import os
import time

from . import config, db, sebi_source, downloader, notifier, scoring, watch_links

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


def _gmp_prediction_text(conn, company_id):
    if db.get_latest_is_listed(conn, company_id):
        return None, "Already listed - GMP prediction no longer applicable."
    gmp_pct = db.get_latest_gmp_pct(conn, company_id)
    if gmp_pct is None:
        return None, "GMP not yet available."
    return gmp_pct, scoring.format_prediction(scoring.predict_listing_gain(gmp_pct))


def send_pending_alert(conn):
    rows = db.get_unnotified_filings(conn)
    if not rows:
        log.info("No new filings to alert on")
        return True
    enriched_rows = []
    pending_notifications = []
    for r in rows:
        row = dict(r)
        gmp_pct, prediction_text = _gmp_prediction_text(conn, row["company_id"])
        row["gmp_prediction"] = prediction_text
        _attach_watch_link(conn, row, row["company_id"])
        if gmp_pct is not None:
            pending_notifications.append((row["company_id"], gmp_pct))
        enriched_rows.append(row)
    ok = notifier.send_alert(enriched_rows)
    if ok:
        db.mark_notified(conn, [r["id"] for r in rows])
        for company_id, gmp_pct in pending_notifications:
            db.record_gmp_notification(conn, company_id, gmp_pct)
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
    alerting (matching send_gmp_update_alerts), keeping gmp_source.py as
    pure fetch/store. Also attaches each row's watch/unwatch link."""
    for row in rows:
        _attach_watch_link(conn, row, row["company_id"])
    return notifier.send_application_open_alert(rows)


def send_watch_digest(conn):
    today = datetime.datetime.now(config.IST).date().isoformat()
    rows = []
    for company_id in db.get_watched_company_ids(conn):
        is_listed = db.get_latest_is_listed(conn, company_id)
        close_date = db.get_latest_close_date(conn, company_id)
        if is_listed or (close_date is not None and close_date < today):
            continue
        if db.has_sent_watch_digest_today(conn, company_id, today):
            continue
        gmp_pct = db.get_latest_gmp_pct(conn, company_id)
        if gmp_pct is None:
            continue
        company_row = conn.execute("SELECT name FROM companies WHERE id = ?", (company_id,)).fetchone()
        days_to_close = None
        if close_date is not None:
            days_to_close = (datetime.date.fromisoformat(close_date) - datetime.date.fromisoformat(today)).days
        digest_row = {
            "company_id": company_id,
            "company_name": company_row["name"],
            "gmp_pct": gmp_pct,
            "close_date": close_date,
            "days_to_close": days_to_close,
            "prediction_text": scoring.format_prediction(scoring.predict_listing_gain(gmp_pct)),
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


def send_gmp_update_alerts(conn):
    today = datetime.datetime.now(config.IST).date().isoformat()
    rows = []
    for company_id in db.get_filing_notified_company_ids(conn):
        if db.is_watching(conn, company_id):
            # Watching replaces this threshold alert with the daily
            # digest (send_watch_digest) — never both.
            continue
        is_listed = db.get_latest_is_listed(conn, company_id)
        close_date = db.get_latest_close_date(conn, company_id)
        if is_listed or (close_date is not None and close_date < today):
            continue
        last_notified = db.get_last_notified_gmp_pct(conn, company_id)
        latest_pct = db.get_latest_gmp_pct(conn, company_id)
        if latest_pct is None:
            continue
        # No baseline yet means GMP just became available for the first
        # time for a company we've already told the user about — that's
        # inherently notify-worthy, not a "move" to measure against the
        # threshold.
        if last_notified is not None and round(abs(latest_pct - last_notified), 6) < config.GMP_MOVEMENT_THRESHOLD:
            continue
        company_row = conn.execute(
            "SELECT name FROM companies WHERE id = ?", (company_id,)
        ).fetchone()
        row = {
            "company_name": company_row["name"],
            "old_pct": last_notified,
            "new_pct": latest_pct,
            "prediction_text": scoring.format_prediction(scoring.predict_listing_gain(latest_pct)),
            "closing_today": close_date == today,
        }
        _attach_watch_link(conn, row, company_id)
        rows.append(row)
        db.record_gmp_notification(conn, company_id, latest_pct)
    if rows:
        plural = "y" if len(rows) == 1 else "ies"
        ok = notifier.send_gmp_update_alert(rows)
        if ok:
            log.info("Sent GMP update alert for %d compan%s", len(rows), plural)
            return True
        else:
            log.error("Failed to send GMP update alert for %d compan%s", len(rows), plural)
            return False
    return True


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


if __name__ == "__main__":
    import argparse
    import sys
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-pdf-download", action="store_true")
    args = parser.parse_args()
    sys.exit(0 if main(skip_pdf_download=args.skip_pdf_download) else 1)
