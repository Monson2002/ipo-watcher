import datetime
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
    assert sent_rows[0]["gmp_prediction"] == "GMP not yet available."
    assert db.get_unnotified_filings(conn) == []

    conn.close()


def test_send_pending_alert_includes_predicted_gain_when_gmp_available(tmp_path):
    conn = db.connect(str(tmp_path / "test4.db"))
    db.init_db(conn)
    db.upsert_filing(
        conn, company_name="Priced Co", filing_type="DRHP", filing_date="2026-09-05",
        document_url="https://x/1.pdf", source_page_url="https://x/1.html",
    )
    company_id, _ = db._get_or_create_company(conn, "Priced Co")
    db.record_gmp_snapshot(conn, company_id, gmp_pct=18.0)

    with patch("ipo_watcher.run.notifier.send_alert", return_value=True) as mock_send:
        run.send_pending_alert(conn)
    sent_rows = mock_send.call_args[0][0]
    assert "GMP-based estimate (not a listing-price prediction): +18.5%" in sent_rows[0]["gmp_prediction"]

    conn.close()


def test_send_pending_alert_shows_no_longer_applicable_for_already_listed_company(tmp_path):
    conn = db.connect(str(tmp_path / "test_already_listed.db"))
    db.init_db(conn)
    db.upsert_filing(
        conn, company_name="HD Fire Protect Limited", filing_type="Addendum to RHP", filing_date="2026-10-20",
        document_url="https://x/1.pdf", source_page_url="https://x/1.html",
    )
    company_id, _ = db._get_or_create_company(conn, "HD Fire Protect Limited")
    db.record_gmp_snapshot(conn, company_id, gmp_pct=26.2, is_listed=True)

    with patch("ipo_watcher.run.notifier.send_alert", return_value=True) as mock_send:
        run.send_pending_alert(conn)
    sent_rows = mock_send.call_args[0][0]
    assert sent_rows[0]["gmp_prediction"] == "Already listed - GMP prediction no longer applicable."
    assert "GMP-based estimate" not in sent_rows[0]["gmp_prediction"]
    assert db.get_last_notified_gmp_pct(conn, company_id) is None

    conn.close()


def test_send_pending_alert_records_gmp_notification_baseline(tmp_path):
    conn = db.connect(str(tmp_path / "test5.db"))
    db.init_db(conn)
    db.upsert_filing(
        conn, company_name="Priced Co", filing_type="DRHP", filing_date="2026-09-05",
        document_url="https://x/1.pdf", source_page_url="https://x/1.html",
    )
    company_id, _ = db._get_or_create_company(conn, "Priced Co")
    db.record_gmp_snapshot(conn, company_id, gmp_pct=18.0)

    with patch("ipo_watcher.run.notifier.send_alert", return_value=True):
        run.send_pending_alert(conn)

    assert db.get_last_notified_gmp_pct(conn, company_id) == 18.0
    conn.close()


def test_send_pending_alert_does_not_record_baseline_when_send_fails(tmp_path):
    conn = db.connect(str(tmp_path / "test7.db"))
    db.init_db(conn)
    db.upsert_filing(
        conn, company_name="Flaky SMTP Co", filing_type="DRHP", filing_date="2026-09-05",
        document_url="https://x/1.pdf", source_page_url="https://x/1.html",
    )
    company_id, _ = db._get_or_create_company(conn, "Flaky SMTP Co")
    db.record_gmp_snapshot(conn, company_id, gmp_pct=18.0)

    with patch("ipo_watcher.run.notifier.send_alert", return_value=False):
        ok = run.send_pending_alert(conn)

    assert ok is False
    assert db.get_last_notified_gmp_pct(conn, company_id) is None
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


def test_send_pending_alert_does_not_record_baseline_when_gmp_not_available(tmp_path):
    conn = db.connect(str(tmp_path / "test6.db"))
    db.init_db(conn)
    db.upsert_filing(
        conn, company_name="No GMP Co", filing_type="DRHP", filing_date="2026-09-05",
        document_url="https://x/1.pdf", source_page_url="https://x/1.html",
    )
    company_id, _ = db._get_or_create_company(conn, "No GMP Co")

    with patch("ipo_watcher.run.notifier.send_alert", return_value=True):
        run.send_pending_alert(conn)

    assert db.get_last_notified_gmp_pct(conn, company_id) is None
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


def _seed_notified_filing(conn, company_name):
    result = db.upsert_filing(
        conn, company_name=company_name, filing_type="DRHP", filing_date="2026-09-01",
        document_url="https://x/1.pdf", source_page_url=f"https://x/{company_name}.html",
    )
    db.mark_notified(conn, [result["filing_id"]])


def _seed_company_with_history(conn, name, last_notified_pct, latest_gmp_pct, close_date=None, is_listed=None):
    _seed_notified_filing(conn, name)
    company_id, _ = db._get_or_create_company(conn, name)
    db.record_gmp_notification(conn, company_id, last_notified_pct)
    db.record_gmp_snapshot(conn, company_id, latest_gmp_pct, close_date=close_date, is_listed=is_listed)
    return company_id


def test_send_gmp_update_alerts_sends_when_threshold_crossed(tmp_path):
    conn = db.connect(str(tmp_path / "gmp_update1.db"))
    db.init_db(conn)
    company_id = _seed_company_with_history(conn, "Acme Robotics Ltd", last_notified_pct=10.0, latest_gmp_pct=16.0)

    with patch("ipo_watcher.run.notifier.send_gmp_update_alert", return_value=True) as mock_send:
        run.send_gmp_update_alerts(conn)

    mock_send.assert_called_once()
    rows = mock_send.call_args[0][0]
    assert rows[0]["company_name"] == "Acme Robotics Ltd"
    assert rows[0]["old_pct"] == 10.0
    assert rows[0]["new_pct"] == 16.0
    assert db.get_last_notified_gmp_pct(conn, company_id) == 16.0
    conn.close()


def test_send_gmp_update_alerts_sends_on_exact_threshold_move_despite_float_rounding(tmp_path):
    conn = db.connect(str(tmp_path / "gmp_update_boundary.db"))
    db.init_db(conn)
    # 4.02 - 1.02 == 2.9999999999999996 in raw floating point (less than
    # the 3.0 threshold without rounding) despite being an exact 3.0pp
    # move conceptually - this is exactly the case round(..., 6) guards.
    _seed_company_with_history(conn, "Acme Robotics Ltd", last_notified_pct=1.02, latest_gmp_pct=4.02)

    with patch("ipo_watcher.run.notifier.send_gmp_update_alert", return_value=True) as mock_send:
        run.send_gmp_update_alerts(conn)

    mock_send.assert_called_once()
    conn.close()


def test_send_gmp_update_alerts_triggers_on_decrease_too(tmp_path):
    conn = db.connect(str(tmp_path / "gmp_update2.db"))
    db.init_db(conn)
    _seed_company_with_history(conn, "Acme Robotics Ltd", last_notified_pct=20.0, latest_gmp_pct=14.0)

    with patch("ipo_watcher.run.notifier.send_gmp_update_alert", return_value=True) as mock_send:
        run.send_gmp_update_alerts(conn)

    rows = mock_send.call_args[0][0]
    assert rows[0]["old_pct"] == 20.0
    assert rows[0]["new_pct"] == 14.0
    conn.close()


def test_send_gmp_update_alerts_skips_below_threshold_and_does_not_reset_baseline(tmp_path):
    conn = db.connect(str(tmp_path / "gmp_update3.db"))
    db.init_db(conn)
    company_id = _seed_company_with_history(conn, "Acme Robotics Ltd", last_notified_pct=10.0, latest_gmp_pct=11.5)

    with patch("ipo_watcher.run.notifier.send_gmp_update_alert", return_value=True) as mock_send:
        run.send_gmp_update_alerts(conn)

    mock_send.assert_not_called()
    assert db.get_last_notified_gmp_pct(conn, company_id) == 10.0
    conn.close()


def test_send_gmp_update_alerts_batches_multiple_companies_into_one_email(tmp_path):
    conn = db.connect(str(tmp_path / "gmp_update4.db"))
    db.init_db(conn)
    _seed_company_with_history(conn, "Acme Robotics Ltd", last_notified_pct=10.0, latest_gmp_pct=16.0)
    _seed_company_with_history(conn, "Gaurik Fashions Limited", last_notified_pct=30.0, latest_gmp_pct=22.0)

    with patch("ipo_watcher.run.notifier.send_gmp_update_alert", return_value=True) as mock_send:
        run.send_gmp_update_alerts(conn)

    mock_send.assert_called_once()
    rows = mock_send.call_args[0][0]
    assert len(rows) == 2
    conn.close()


def test_send_gmp_update_alerts_sends_first_update_when_no_baseline_exists(tmp_path):
    # A company notified via a filing alert before GMP was available never
    # gets a gmp_notifications baseline row (see send_pending_alert) — this
    # pins that such a company isn't invisible to the update-alert pass
    # once GMP data does appear for the first time.
    conn = db.connect(str(tmp_path / "gmp_update_no_baseline.db"))
    db.init_db(conn)
    _seed_notified_filing(conn, "Oravel Stays Limited")
    company_id, _ = db._get_or_create_company(conn, "Oravel Stays Limited")
    db.record_gmp_snapshot(conn, company_id, 9.5)
    assert db.get_last_notified_gmp_pct(conn, company_id) is None

    with patch("ipo_watcher.run.notifier.send_gmp_update_alert", return_value=True) as mock_send:
        run.send_gmp_update_alerts(conn)

    mock_send.assert_called_once()
    rows = mock_send.call_args[0][0]
    assert rows[0]["company_name"] == "Oravel Stays Limited"
    assert rows[0]["old_pct"] is None
    assert rows[0]["new_pct"] == 9.5
    assert db.get_last_notified_gmp_pct(conn, company_id) == 9.5
    conn.close()


def test_send_gmp_update_alerts_does_not_notify_company_with_no_filing_and_no_baseline(tmp_path):
    # A company that only exists via a GMP snapshot (never actually
    # notified about any filing) must not be alerted on at all.
    conn = db.connect(str(tmp_path / "gmp_update_no_filing.db"))
    db.init_db(conn)
    company_id, _ = db._get_or_create_company(conn, "Untracked Co")
    db.record_gmp_snapshot(conn, company_id, 9.5)

    with patch("ipo_watcher.run.notifier.send_gmp_update_alert", return_value=True) as mock_send:
        run.send_gmp_update_alerts(conn)

    mock_send.assert_not_called()
    conn.close()


def test_send_gmp_update_alerts_stops_once_listed(tmp_path):
    conn = db.connect(str(tmp_path / "gmp_update5.db"))
    db.init_db(conn)
    company_id = _seed_company_with_history(conn, "Acme Robotics Ltd", last_notified_pct=10.0, latest_gmp_pct=30.0, is_listed=True)

    with patch("ipo_watcher.run.notifier.send_gmp_update_alert", return_value=True) as mock_send:
        run.send_gmp_update_alerts(conn)

    mock_send.assert_not_called()
    assert db.get_last_notified_gmp_pct(conn, company_id) == 10.0
    conn.close()


def test_send_gmp_update_alerts_resets_baseline_even_when_send_fails(tmp_path):
    conn = db.connect(str(tmp_path / "gmp_update_send_fail.db"))
    db.init_db(conn)
    company_id = _seed_company_with_history(conn, "Acme Robotics Ltd", last_notified_pct=10.0, latest_gmp_pct=16.0)

    with patch("ipo_watcher.run.notifier.send_gmp_update_alert", return_value=False):
        ok = run.send_gmp_update_alerts(conn)

    assert ok is False
    assert db.get_last_notified_gmp_pct(conn, company_id) == 16.0
    conn.close()


def test_send_gmp_update_alerts_returns_true_on_success(tmp_path):
    conn = db.connect(str(tmp_path / "gmp_update_ok.db"))
    db.init_db(conn)
    _seed_company_with_history(conn, "Acme Robotics Ltd", last_notified_pct=10.0, latest_gmp_pct=16.0)

    with patch("ipo_watcher.run.notifier.send_gmp_update_alert", return_value=True):
        ok = run.send_gmp_update_alerts(conn)

    assert ok is True
    conn.close()


def test_send_gmp_update_alerts_returns_true_when_nothing_to_send(tmp_path):
    conn = db.connect(str(tmp_path / "gmp_update_nothing.db"))
    db.init_db(conn)
    ok = run.send_gmp_update_alerts(conn)
    assert ok is True
    conn.close()


def test_send_gmp_update_alerts_stops_once_close_date_has_passed(tmp_path):
    conn = db.connect(str(tmp_path / "gmp_update6.db"))
    db.init_db(conn)
    yesterday = (datetime.datetime.now(db.config.IST).date() - datetime.timedelta(days=1)).isoformat()
    company_id = _seed_company_with_history(conn, "Acme Robotics Ltd", last_notified_pct=10.0, latest_gmp_pct=30.0, close_date=yesterday)

    with patch("ipo_watcher.run.notifier.send_gmp_update_alert", return_value=True) as mock_send:
        run.send_gmp_update_alerts(conn)

    mock_send.assert_not_called()
    assert db.get_last_notified_gmp_pct(conn, company_id) == 10.0
    conn.close()


def test_send_gmp_update_alerts_includes_closing_today_note_when_close_date_is_today(tmp_path):
    conn = db.connect(str(tmp_path / "gmp_update7.db"))
    db.init_db(conn)
    today = datetime.datetime.now(db.config.IST).date().isoformat()
    _seed_company_with_history(conn, "Acme Robotics Ltd", last_notified_pct=10.0, latest_gmp_pct=16.0, close_date=today)

    with patch("ipo_watcher.run.notifier.send_gmp_update_alert", return_value=True) as mock_send:
        run.send_gmp_update_alerts(conn)

    mock_send.assert_called_once()
    rows = mock_send.call_args[0][0]
    assert rows[0]["closing_today"] is True
    conn.close()


def test_send_listing_day_alerts_forwards_to_notifier_and_returns_true():
    rows = [{"company_name": "Acme Robotics Ltd", "gmp_pct": 18.4, "listing_price": 145.5, "listing_gain_percent": 21.3}]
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
    rows = [{"company_id": company_id, "company_name": "Acme Robotics Ltd", "gmp_pct": 18.4, "open_date": "2026-12-05"}]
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
    rows = [{"company_id": company_id, "company_name": "Acme Robotics Ltd", "gmp_pct": 18.4, "open_date": "2026-12-05"}]
    with patch("ipo_watcher.run.notifier.send_application_open_alert", return_value=True) as mock_send:
        run.send_application_open_alerts(conn, rows)
    sent_rows = mock_send.call_args[0][0]
    assert sent_rows[0]["watch_link_text"] == "Stop watching"
    assert "/unwatch?company_id=" in sent_rows[0]["watch_link_url"]
    conn.close()


def test_send_watch_digest_sends_for_each_watched_unlisted_company(tmp_path):
    conn = db.connect(str(tmp_path / "digest1.db"))
    db.init_db(conn)
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, company_id)
    db.record_gmp_snapshot(conn, company_id, gmp_pct=18.4, close_date="2026-12-10")
    with patch("ipo_watcher.run.notifier.send_watch_digest_email", return_value=True) as mock_send:
        ok = run.send_watch_digest(conn)
    mock_send.assert_called_once()
    rows = mock_send.call_args[0][0]
    assert rows[0]["company_name"] == "Acme Robotics Ltd"
    assert db.has_sent_watch_digest_today(conn, company_id, datetime.datetime.now(config.IST).date().isoformat()) is True
    conn.close()


def test_send_watch_digest_attaches_unwatch_link(tmp_path, monkeypatch):
    monkeypatch.setattr(run.watch_links.config, "WATCH_LINK_SECRET", "test-secret")
    monkeypatch.setattr(run.watch_links.config, "WATCH_WORKER_URL", "https://example.workers.dev")
    conn = db.connect(str(tmp_path / "digest_watch_link.db"))
    db.init_db(conn)
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, company_id)
    db.record_gmp_snapshot(conn, company_id, gmp_pct=18.4, close_date="2026-12-10")
    with patch("ipo_watcher.run.notifier.send_watch_digest_email", return_value=True) as mock_send:
        run.send_watch_digest(conn)
    rows = mock_send.call_args[0][0]
    assert rows[0]["watch_link_text"] == "Stop watching"
    assert "/unwatch?company_id=" in rows[0]["watch_link_url"]
    conn.close()


def test_send_watch_digest_includes_days_to_close(tmp_path, monkeypatch):
    fixed_today = datetime.date(2026, 12, 6)

    class _FixedDatetime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.datetime.combine(fixed_today, datetime.time(), tzinfo=tz)

    monkeypatch.setattr(run.datetime, "datetime", _FixedDatetime)
    conn = db.connect(str(tmp_path / "digest_days.db"))
    db.init_db(conn)
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, company_id)
    db.record_gmp_snapshot(conn, company_id, gmp_pct=18.4, close_date="2026-12-11")
    with patch("ipo_watcher.run.notifier.send_watch_digest_email", return_value=True) as mock_send:
        run.send_watch_digest(conn)
    rows = mock_send.call_args[0][0]
    assert rows[0]["days_to_close"] == 5
    conn.close()


def test_send_watch_digest_skips_company_with_no_gmp_data_yet(tmp_path):
    conn = db.connect(str(tmp_path / "digest2.db"))
    db.init_db(conn)
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, company_id)
    with patch("ipo_watcher.run.notifier.send_watch_digest_email", return_value=True) as mock_send:
        run.send_watch_digest(conn)
    mock_send.assert_not_called()
    conn.close()


def test_send_watch_digest_skips_once_listed(tmp_path):
    conn = db.connect(str(tmp_path / "digest3.db"))
    db.init_db(conn)
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, company_id)
    db.record_gmp_snapshot(conn, company_id, gmp_pct=18.4, is_listed=True)
    with patch("ipo_watcher.run.notifier.send_watch_digest_email", return_value=True) as mock_send:
        run.send_watch_digest(conn)
    mock_send.assert_not_called()
    conn.close()


def test_send_watch_digest_does_not_record_when_send_fails(tmp_path):
    conn = db.connect(str(tmp_path / "digest4.db"))
    db.init_db(conn)
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, company_id)
    db.record_gmp_snapshot(conn, company_id, gmp_pct=18.4, close_date="2026-12-10")
    with patch("ipo_watcher.run.notifier.send_watch_digest_email", return_value=False):
        ok = run.send_watch_digest(conn)
    assert ok is False
    assert db.has_sent_watch_digest_today(conn, company_id, datetime.datetime.now(config.IST).date().isoformat()) is False
    conn.close()


def test_send_watch_digest_does_not_resend_same_day(tmp_path):
    conn = db.connect(str(tmp_path / "digest5.db"))
    db.init_db(conn)
    company_id, _ = db._get_or_create_company(conn, "Acme Robotics Ltd")
    db.add_watch(conn, company_id)
    db.record_gmp_snapshot(conn, company_id, gmp_pct=18.4, close_date="2026-12-10")
    today = datetime.datetime.now(config.IST).date().isoformat()
    db.record_watch_digest_notification(conn, company_id, today)
    with patch("ipo_watcher.run.notifier.send_watch_digest_email", return_value=True) as mock_send:
        run.send_watch_digest(conn)
    mock_send.assert_not_called()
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


def test_send_gmp_update_alerts_skips_watched_company_entirely(tmp_path):
    # Watching replaces this threshold alert with the daily digest — a
    # watched company must never get both (confirmed design decision).
    conn = db.connect(str(tmp_path / "gmp_update_watch.db"))
    db.init_db(conn)
    company_id = _seed_company_with_history(conn, "Acme Robotics Ltd", last_notified_pct=10.0, latest_gmp_pct=16.0)
    db.add_watch(conn, company_id)
    with patch("ipo_watcher.run.notifier.send_gmp_update_alert", return_value=True) as mock_send:
        ok = run.send_gmp_update_alerts(conn)
    mock_send.assert_not_called()
    assert ok is True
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
