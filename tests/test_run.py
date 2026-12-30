import datetime
import pytest
from unittest.mock import patch
from ipo_watcher import config, db, run

ONE_ROW_LISTING = """
<table id='sample_1'><tbody>
<tr role='row'><td>Sep 05, 2026</td>
<td><a href="https://www.sebi.gov.in/filings/public-issues/sep-2026/test-co-drhp_1.html" target="_blank" title="Test Co - DRHP" class="points"> Test Co - DRHP</a>
</tr>
</tbody></table>
"""
EMPTY_LISTING = "<table id='sample_1'><tbody></tbody></table>"
DETAIL_HTML = "<iframe src='../../../web/?file=https://www.sebi.gov.in/sebi_data/attachdocs/sep-2026/1.pdf'></iframe>"


def test_discover_download_and_alert_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setattr(run.config, "PDF_DIR", str(tmp_path / "pdfs"))
    conn = db.connect(str(tmp_path / "test.db"))
    db.init_db(conn)

    with patch("ipo_watcher.run.sebi_source.fetch_listing_page", side_effect=[ONE_ROW_LISTING, EMPTY_LISTING]), \
         patch("ipo_watcher.run.sebi_source.fetch_detail_page", return_value=DETAIL_HTML):
        run.discover_new_filings(conn)

    filings = conn.execute("SELECT * FROM filings").fetchall()
    assert len(filings) == 1
    assert filings[0]["document_url"] == "https://www.sebi.gov.in/sebi_data/attachdocs/sep-2026/1.pdf"

    with patch("ipo_watcher.run.downloader.download_pdf", return_value="deadbeef") as mock_download:
        run.download_pending_pdfs(conn)
    mock_download.assert_called_once()
    filing = conn.execute("SELECT * FROM filings").fetchone()
    assert filing["pdf_path"] is not None
    assert filing["pdf_sha256"] == "deadbeef"

    with patch("ipo_watcher.run.notifier.send_alert", return_value=True) as mock_send:
        run.send_pending_alert(conn)
    mock_send.assert_called_once()
    sent_rows = mock_send.call_args[0][0]
    assert sent_rows[0]["company_name"] == "Test Co"
    assert "gmp_prediction" not in sent_rows[0]
    assert db.get_unnotified_filings(conn) == []

    conn.close()


def test_send_pending_alert_returns_true_on_success(tmp_path):
    conn = db.connect(str(tmp_path / "test_alert_ok.db"))
    db.init_db(conn)
    db.upsert_filing(
        conn, company_name="Fine Co", filing_type="DRHP", filing_date="2026-09-05",
        document_url="https://x/1.pdf", source_page_url="https://x/1.html",
    )
    with patch("ipo_watcher.run.notifier.send_alert", return_value=True):
        ok = run.send_pending_alert(conn)
    assert ok is True
    conn.close()


def test_send_pending_alert_returns_true_when_nothing_to_send(tmp_path):
    conn = db.connect(str(tmp_path / "test_alert_nothing.db"))
    db.init_db(conn)
    ok = run.send_pending_alert(conn)
    assert ok is True
    conn.close()


def test_main_skips_pdf_download_when_flag_set(tmp_path, monkeypatch):
    monkeypatch.setattr(run.config, "DB_PATH", str(tmp_path / "main_test1.db"))
    with patch("ipo_watcher.run.discover_new_filings") as mock_discover, \
         patch("ipo_watcher.run.download_pending_pdfs") as mock_download, \
         patch("ipo_watcher.run.send_pending_alert") as mock_alert:
        run.main(skip_pdf_download=True)
    mock_discover.assert_called_once()
    mock_download.assert_not_called()
    mock_alert.assert_called_once()


def test_main_downloads_pdfs_by_default(tmp_path, monkeypatch):
    monkeypatch.setattr(run.config, "DB_PATH", str(tmp_path / "main_test2.db"))
    with patch("ipo_watcher.run.discover_new_filings") as mock_discover, \
         patch("ipo_watcher.run.download_pending_pdfs") as mock_download, \
         patch("ipo_watcher.run.send_pending_alert") as mock_alert:
        run.main()
    mock_discover.assert_called_once()
    mock_download.assert_called_once()
    mock_alert.assert_called_once()


def test_main_returns_true_when_discover_and_alert_both_succeed(tmp_path, monkeypatch):
    monkeypatch.setattr(run.config, "DB_PATH", str(tmp_path / "main_ok.db"))
    with patch("ipo_watcher.run.discover_new_filings", return_value=True), \
         patch("ipo_watcher.run.download_pending_pdfs"), \
         patch("ipo_watcher.run.send_pending_alert", return_value=True):
        ok = run.main()
    assert ok is True


def test_main_returns_false_when_discover_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(run.config, "DB_PATH", str(tmp_path / "main_discover_fail.db"))
    with patch("ipo_watcher.run.discover_new_filings", return_value=False), \
         patch("ipo_watcher.run.download_pending_pdfs"), \
         patch("ipo_watcher.run.send_pending_alert", return_value=True):
        ok = run.main()
    assert ok is False


def test_main_returns_false_when_alert_send_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(run.config, "DB_PATH", str(tmp_path / "main_alert_fail.db"))
    with patch("ipo_watcher.run.discover_new_filings", return_value=True), \
         patch("ipo_watcher.run.download_pending_pdfs"), \
         patch("ipo_watcher.run.send_pending_alert", return_value=False):
        ok = run.main()
    assert ok is False


def test_discover_new_filings_returns_true_on_normal_completion(tmp_path):
    conn = db.connect(str(tmp_path / "discover_ok.db"))
    db.init_db(conn)
    with patch("ipo_watcher.run.sebi_source.fetch_listing_page", side_effect=[ONE_ROW_LISTING, EMPTY_LISTING]), \
         patch("ipo_watcher.run.sebi_source.fetch_detail_page", return_value=DETAIL_HTML):
        ok = run.discover_new_filings(conn)
    assert ok is True
    conn.close()


def test_discover_new_filings_returns_false_when_page_fetch_raises(tmp_path):
    conn = db.connect(str(tmp_path / "discover_fetch_fail.db"))
    db.init_db(conn)
    with patch("ipo_watcher.run.sebi_source.fetch_listing_page", side_effect=Exception("530 BLOCKED")):
        ok = run.discover_new_filings(conn)
    assert ok is False
    conn.close()


def test_discover_new_filings_returns_false_when_page_one_parses_to_zero_rows(tmp_path):
    conn = db.connect(str(tmp_path / "discover_zero_rows.db"))
    db.init_db(conn)
    with patch("ipo_watcher.run.sebi_source.fetch_listing_page", return_value=EMPTY_LISTING):
        ok = run.discover_new_filings(conn)
    assert ok is False
    conn.close()


def test_discover_new_filings_skips_detail_fetch_for_known_rows(tmp_path):
    conn = db.connect(str(tmp_path / "test3.db"))
    db.init_db(conn)

    with patch(
        "ipo_watcher.run.sebi_source.fetch_listing_page",
        side_effect=[ONE_ROW_LISTING, EMPTY_LISTING, ONE_ROW_LISTING],
    ), patch(
        "ipo_watcher.run.sebi_source.fetch_detail_page", return_value=DETAIL_HTML
    ) as mock_detail:
        run.discover_new_filings(conn)  # first run: row is new, page 2 is empty -> stop
        run.discover_new_filings(conn)  # second run: same row, already known -> no page 2 fetch

    filings = conn.execute("SELECT * FROM filings").fetchall()
    assert len(filings) == 1
    mock_detail.assert_called_once()

    conn.close()


def test_send_listing_day_alerts_forwards_to_notifier_and_returns_true():
    rows = [{"company_name": "Acme Robotics Ltd", "listing_price": 145.5, "listing_gain_percent": 21.3}]
    with patch("ipo_watcher.run.notifier.send_listing_day_alert", return_value=True) as mock_send:
        ok = run.send_listing_day_alerts(rows)
    mock_send.assert_called_once_with(rows)
    assert ok is True


def test_send_watch_rejected_forwards_to_notifier_and_returns_true():
    with patch("ipo_watcher.run.notifier.send_watch_rejected_email", return_value=True) as mock_send:
        ok = run.send_watch_rejected("Acme Robotics Ltd", "it's already listed")
    mock_send.assert_called_once_with("Acme Robotics Ltd", "it's already listed")
    assert ok is True


def test_send_application_open_alerts_attaches_watch_link_when_not_watching(tmp_path, monkeypatch):
    monkeypatch.setattr(run.watch_links.config, "WATCH_LINK_SECRET", "test-secret")
    monkeypatch.setattr(run.watch_links.config, "WATCH_WORKER_URL", "https://example.workers.dev")
    conn = db.connect(str(tmp_path / "app_open_watch.db"))
    db.init_db(conn)
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    rows = [{"company_id": company_id, "company_name": "Acme Robotics Ltd", "open_date": "2026-12-05"}]
    with patch("ipo_watcher.run.notifier.send_application_open_alert", return_value=True) as mock_send:
        run.send_application_open_alerts(conn, rows)
    sent_rows = mock_send.call_args[0][0]
    assert sent_rows[0]["watch_link_text"] == "Watch this IPO"
    assert "/watch?company_id=" in sent_rows[0]["watch_link_url"]
    conn.close()


def test_send_application_open_alerts_attaches_unwatch_link_when_already_watching(tmp_path, monkeypatch):
    monkeypatch.setattr(run.watch_links.config, "WATCH_LINK_SECRET", "test-secret")
    monkeypatch.setattr(run.watch_links.config, "WATCH_WORKER_URL", "https://example.workers.dev")
    conn = db.connect(str(tmp_path / "app_open_unwatch.db"))
    db.init_db(conn)
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, company_id)
    rows = [{"company_id": company_id, "company_name": "Acme Robotics Ltd", "open_date": "2026-12-05"}]
    with patch("ipo_watcher.run.notifier.send_application_open_alert", return_value=True) as mock_send:
        run.send_application_open_alerts(conn, rows)
    sent_rows = mock_send.call_args[0][0]
    assert sent_rows[0]["watch_link_text"] == "Stop watching"
    assert "/unwatch?company_id=" in sent_rows[0]["watch_link_url"]
    conn.close()


TODAY = datetime.date(2026, 12, 6)


class _FixedDatetime(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime.datetime.combine(TODAY, datetime.time(), tzinfo=tz)


def _digest_setup(tmp_path, monkeypatch, name, status="open", **snap):
    monkeypatch.setattr(run.datetime, "datetime", _FixedDatetime)
    conn = db.connect(str(tmp_path / f"{name}.db"))
    db.init_db(conn)
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, company_id)
    snap.setdefault("close_date", (TODAY + datetime.timedelta(days=5)).isoformat())
    db.record_ipo_snapshot(conn, company_id, status=status, **snap)
    return conn, company_id


def test_send_watch_digest_sends_for_each_watched_open_company(tmp_path, monkeypatch):
    conn, company_id = _digest_setup(tmp_path, monkeypatch, "digest1", qib_times=12.0, total_times=5.0)
    with patch("ipo_watcher.run.notifier.send_watch_digest_email", return_value=True) as mock_send:
        ok = run.send_watch_digest(conn)
    assert ok is True
    rows = mock_send.call_args[0][0]
    assert rows[0]["company_name"] == "Acme Robotics Ltd"
    assert rows[0]["days_to_close"] == 5 and rows[0]["qib_times"] == 12.0 and rows[0]["status"] == "open"
    assert db.has_sent_watch_digest_today(conn, company_id, TODAY.isoformat()) is True
    conn.close()


def test_send_watch_digest_attaches_unwatch_link(tmp_path, monkeypatch):
    monkeypatch.setattr(run.watch_links.config, "WATCH_LINK_SECRET", "test-secret")
    monkeypatch.setattr(run.watch_links.config, "WATCH_WORKER_URL", "https://example.workers.dev")
    conn, _ = _digest_setup(tmp_path, monkeypatch, "digest_watch_link")
    with patch("ipo_watcher.run.notifier.send_watch_digest_email", return_value=True) as mock_send:
        run.send_watch_digest(conn)
    rows = mock_send.call_args[0][0]
    assert rows[0]["watch_link_text"] == "Stop watching"
    assert "/unwatch?company_id=" in rows[0]["watch_link_url"]
    conn.close()


def test_send_watch_digest_does_not_record_when_send_fails(tmp_path, monkeypatch):
    conn, company_id = _digest_setup(tmp_path, monkeypatch, "digest4")
    with patch("ipo_watcher.run.notifier.send_watch_digest_email", return_value=False):
        ok = run.send_watch_digest(conn)
    assert ok is False
    assert db.has_sent_watch_digest_today(conn, company_id, TODAY.isoformat()) is False
    conn.close()


def test_send_watch_digest_does_not_resend_same_day(tmp_path, monkeypatch):
    conn, company_id = _digest_setup(tmp_path, monkeypatch, "digest5")
    db.record_watch_digest_notification(conn, company_id, TODAY.isoformat())
    with patch("ipo_watcher.run.notifier.send_watch_digest_email", return_value=True) as mock_send:
        run.send_watch_digest(conn)
    mock_send.assert_not_called()
    conn.close()


def test_send_watch_digest_includes_only_upcoming_and_open(tmp_path, monkeypatch):
    monkeypatch.setattr(run.datetime, "datetime", _FixedDatetime)
    conn = db.connect(str(tmp_path / "digest_status.db"))
    db.init_db(conn)
    for status in ("open", "upcoming", "closed", "listed", "drhp", None):
        cid, _ = db._get_or_create_company(conn, f"Co {status}")
        db.add_watch(conn, cid)
        db.record_ipo_snapshot(conn, cid, status=status, qib_times=1.0, open_date="2026-12-08")
    cid, _ = db._get_or_create_company(conn, "Co no snapshot")
    db.add_watch(conn, cid)
    with patch("ipo_watcher.run.notifier.send_watch_digest_email", return_value=True) as mock_send:
        run.send_watch_digest(conn)
    rows = mock_send.call_args[0][0]
    assert {r["company_name"]: r["status"] for r in rows} == {"Co open": "open", "Co upcoming": "upcoming"}
    from ipo_watcher import notifier
    upcoming = [r for r in rows if r["status"] == "upcoming"][0]
    assert "Subscription not yet available" in notifier.build_watch_digest_body([upcoming])
    conn.close()


def test_send_pending_alert_attaches_watch_link_for_new_filing(tmp_path, monkeypatch):
    monkeypatch.setattr(run.watch_links.config, "WATCH_LINK_SECRET", "test-secret")
    monkeypatch.setattr(run.watch_links.config, "WATCH_WORKER_URL", "https://example.workers.dev")
    conn = db.connect(str(tmp_path / "filing_watch.db"))
    db.init_db(conn)
    db.upsert_filing(
        conn, company_name="New Co", filing_type="DRHP", filing_date="2026-12-05",
        document_url="https://x/1.pdf", source_page_url="https://x/1.html",
    )
    with patch("ipo_watcher.run.notifier.send_alert", return_value=True) as mock_send:
        run.send_pending_alert(conn)
    sent_rows = mock_send.call_args[0][0]
    assert sent_rows[0]["watch_link_text"] == "Watch this IPO"
    assert "/watch?company_id=" in sent_rows[0]["watch_link_url"]
    conn.close()


def test_send_pending_alert_omits_watch_link_when_worker_not_configured(tmp_path, monkeypatch):
    monkeypatch.setattr(run.watch_links.config, "WATCH_LINK_SECRET", "")
    monkeypatch.setattr(run.watch_links.config, "WATCH_WORKER_URL", "")
    conn = db.connect(str(tmp_path / "filing_no_worker.db"))
    db.init_db(conn)
    db.upsert_filing(
        conn, company_name="New Co", filing_type="DRHP", filing_date="2026-12-05",
        document_url="https://x/1.pdf", source_page_url="https://x/1.html",
    )
    with patch("ipo_watcher.run.notifier.send_alert", return_value=True) as mock_send:
        run.send_pending_alert(conn)
    sent_rows = mock_send.call_args[0][0]
    assert "watch_link_url" not in sent_rows[0]
    conn.close()


def test_send_pending_alert_does_not_mark_notified_on_send_failure(tmp_path):
    conn = db.connect(str(tmp_path / "test2.db"))
    db.init_db(conn)
    db.upsert_filing(
        conn, company_name="Fails Co", filing_type="DRHP", filing_date="2026-09-05",
        document_url="https://x/1.pdf", source_page_url="https://x/1.html",
    )
    with patch("ipo_watcher.run.notifier.send_alert", return_value=False):
        run.send_pending_alert(conn)
    assert len(db.get_unnotified_filings(conn)) == 1
    conn.close()


# --- subscription threshold alerts ---

def _seed_snapshot(conn, name="Acme Robotics Ltd", **kw):
    company_id, _ = db._get_or_create_company(conn, name)
    db.record_ipo_snapshot(conn, company_id, **kw)
    return company_id


def _run_threshold(conn, ret=True):
    with patch("ipo_watcher.run.notifier.send_subscription_threshold_alert", return_value=ret) as m:
        ok = run.send_subscription_threshold_alerts(conn)
    return ok, m


def test_threshold_alert_sends_once_for_first_crossing_and_records(tmp_path):
    conn = db.connect(str(tmp_path / "t1.db"))
    db.init_db(conn)
    cid = _seed_snapshot(conn, status="open", qib_times=60.0, total_times=20.0)
    ok, m = _run_threshold(conn)
    assert ok is True
    rows = m.call_args[0][0]
    assert len(rows) == 1 and rows[0]["crossed"] == ["QIB crossed 50×"]
    assert db.get_notified_threshold_levels(conn, cid, "qib") == {50.0}
    conn.close()


def test_threshold_alert_does_not_resend_recorded_level(tmp_path):
    conn = db.connect(str(tmp_path / "t2.db"))
    db.init_db(conn)
    _seed_snapshot(conn, status="open", qib_times=60.0)
    _run_threshold(conn)
    ok, m = _run_threshold(conn)
    assert ok is True
    m.assert_not_called()
    conn.close()


def test_threshold_alert_first_seen_above_several_levels_names_highest_and_records_all(tmp_path):
    conn = db.connect(str(tmp_path / "t3.db"))
    db.init_db(conn)
    cid = _seed_snapshot(conn, status="open", qib_times=227.0, total_times=103.0)
    _, m = _run_threshold(conn)
    assert m.call_args[0][0][0]["crossed"] == ["QIB crossed 200×", "Total crossed 100×"]
    assert db.get_notified_threshold_levels(conn, cid, "qib") == {50.0, 100.0, 200.0}
    assert db.get_notified_threshold_levels(conn, cid, "total") == {50.0, 100.0}
    conn.close()


def test_threshold_alert_skips_null_metric(tmp_path):
    conn = db.connect(str(tmp_path / "t4.db"))
    db.init_db(conn)
    _seed_snapshot(conn, status="open", qib_times=None, total_times=55.0)
    _, m = _run_threshold(conn)
    assert m.call_args[0][0][0]["crossed"] == ["Total crossed 50×"]
    conn.close()


def test_threshold_alert_ineligible_statuses(tmp_path):
    conn = db.connect(str(tmp_path / "t5.db"))
    db.init_db(conn)
    for i, st in enumerate(("listed", "upcoming", None, "withdrawn")):
        _seed_snapshot(conn, name=f"Co {i}", status=st, qib_times=300.0)
    ok, m = _run_threshold(conn)
    assert ok is True
    m.assert_not_called()
    conn.close()


def test_threshold_alert_marks_final_after_close_date(tmp_path):
    conn = db.connect(str(tmp_path / "t6.db"))
    db.init_db(conn)
    yesterday = (datetime.datetime.now(config.IST).date() - datetime.timedelta(days=1)).isoformat()
    _seed_snapshot(conn, status="closed", close_date=yesterday, qib_times=60.0)
    _, m = _run_threshold(conn)
    assert m.call_args[0][0][0]["is_final"] is True
    conn.close()


def test_threshold_alert_not_final_on_close_date(tmp_path):
    conn = db.connect(str(tmp_path / "t6b.db"))
    db.init_db(conn)
    today = datetime.datetime.now(config.IST).date().isoformat()
    _seed_snapshot(conn, status="open", close_date=today, qib_times=60.0)
    _, m = _run_threshold(conn)
    assert m.call_args[0][0][0]["is_final"] is False
    conn.close()


def test_threshold_alert_reads_eligible_snapshots_in_one_query(tmp_path, monkeypatch):
    conn = db.connect(str(tmp_path / "t8.db"))
    db.init_db(conn)
    _seed_snapshot(conn, status="open", qib_times=60.0)
    _seed_snapshot(conn, name="Listed Co Ltd", status="listed", qib_times=300.0)
    monkeypatch.setattr(run.db, "get_latest_snapshot", lambda *a: pytest.fail("per-company snapshot query"))
    ok, m = _run_threshold(conn)
    assert ok is True
    assert [r["company_name"] for r in m.call_args[0][0]] == ["Acme Robotics Ltd"]
    conn.close()


def test_threshold_alert_failed_send_records_nothing(tmp_path):
    conn = db.connect(str(tmp_path / "t7.db"))
    db.init_db(conn)
    cid = _seed_snapshot(conn, status="open", qib_times=60.0)
    ok, _ = _run_threshold(conn, ret=False)
    assert ok is False
    assert db.get_notified_threshold_levels(conn, cid, "qib") == set()
    conn.close()


def test_threshold_alert_skips_closed_ipo_stale_beyond_a_week(tmp_path):
    conn = db.connect(str(tmp_path / "t9.db"))
    db.init_db(conn)
    today = datetime.datetime.now(config.IST).date()
    _seed_snapshot(conn, name="Stale Ltd", status="closed",
                   close_date=(today - datetime.timedelta(days=8)).isoformat(), qib_times=60.0)
    _seed_snapshot(conn, name="No Date Ltd", status="closed", close_date=None, qib_times=60.0)
    _seed_snapshot(conn, name="Recent Ltd", status="closed",
                   close_date=(today - datetime.timedelta(days=7)).isoformat(), qib_times=60.0)
    _, m = _run_threshold(conn)
    assert [r["company_name"] for r in m.call_args[0][0]] == ["Recent Ltd"]
    conn.close()


def test_send_watch_digest_skips_upcoming_without_open_date(tmp_path, monkeypatch):
    monkeypatch.setattr(run.datetime, "datetime", _FixedDatetime)
    conn = db.connect(str(tmp_path / "digest_noopen.db"))
    db.init_db(conn)
    for name, open_date in (("Dated Ltd", "2026-12-10"), ("Undated Ltd", None)):
        cid, _ = db._get_or_create_company(conn, name)
        db.add_watch(conn, cid)
        db.record_ipo_snapshot(conn, cid, status="upcoming", open_date=open_date)
    with patch("ipo_watcher.run.notifier.send_watch_digest_email", return_value=True) as mock_send:
        run.send_watch_digest(conn)
    assert [r["company_name"] for r in mock_send.call_args[0][0]] == ["Dated Ltd"]
    conn.close()
