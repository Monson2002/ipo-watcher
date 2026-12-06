import html

from ipo_watcher import notifier, scoring

ROWS = [
    {
        "company_name": "Example Textiles Ltd",
        "filing_type": "DRHP",
        "filing_date": "2026-09-05",
        "document_url": "https://www.sebi.gov.in/sebi_data/attachdocs/sep-2026/1.pdf",
        "source_page_url": "https://www.sebi.gov.in/filings/public-issues/sep-2026/example-textiles-drhp_1.html",
        "is_first_filing": 1,
        "gmp_prediction": "Predicted Listing Gain: +18.5%\n...",
    },
    {
        "company_name": "Acme Robotics Ltd",
        "filing_type": "Corrigendum to DRHP",
        "filing_date": "2026-09-05",
        "document_url": "https://www.sebi.gov.in/sebi_data/attachdocs/sep-2026/2.pdf",
        "source_page_url": "https://www.sebi.gov.in/filings/public-issues/sep-2026/acme-corrigendum_2.html",
        "is_first_filing": 0,
        "gmp_prediction": "GMP not yet available.",
    },
]


def test_build_email_subject():
    assert notifier.build_email_subject(ROWS) == "IPO Watcher: 2 new SEBI filings"
    assert notifier.build_email_subject(ROWS[:1]) == "IPO Watcher: 1 new SEBI filing"


def test_build_email_body_labels_new_vs_existing_company():
    body = notifier.build_email_body(ROWS)
    assert "New company: Example Textiles Ltd" in body
    assert "  DRHP filed 2026-09-05" in body
    assert "https://www.sebi.gov.in/sebi_data/attachdocs/sep-2026/1.pdf" in body
    assert "Existing company: Acme Robotics Ltd" in body
    assert "  Corrigendum to DRHP filed 2026-09-05" in body


def test_build_email_body_includes_gmp_prediction_per_row():
    body = notifier.build_email_body(ROWS)
    assert "Predicted Listing Gain: +18.5%" in body
    assert "GMP not yet available." in body


def test_build_email_html_labels_new_vs_existing_company():
    html_body = notifier.build_email_html(ROWS)
    assert "New company" in html_body
    assert "Example Textiles Ltd" in html_body
    assert "DRHP filed 2026-09-05" in html_body
    assert "https://www.sebi.gov.in/sebi_data/attachdocs/sep-2026/1.pdf" in html_body
    assert "Existing company" in html_body
    assert "Acme Robotics Ltd" in html_body


def test_build_email_html_includes_gmp_prediction_per_row():
    html_body = notifier.build_email_html(ROWS)
    assert "Predicted Listing Gain: +18.5%" in html_body
    assert "GMP not yet available." in html_body


def test_build_email_html_escapes_company_name():
    rows = [dict(ROWS[0], company_name="Acme & Sons <Ltd>")]
    html_body = notifier.build_email_html(rows)
    assert "Acme & Sons <Ltd>" not in html_body
    assert "Acme &amp; Sons &lt;Ltd&gt;" in html_body


def test_build_email_body_does_not_add_extra_blank_lines_without_watch_link():
    body = notifier.build_email_body(ROWS)
    assert "\n\n\n" not in body


def test_build_email_body_includes_watch_link_when_present():
    rows = [dict(ROWS[0], watch_link_url="https://w.dev/watch?company_id=1&sig=abc", watch_link_text="Watch this IPO")]
    body = notifier.build_email_body(rows)
    assert "Watch this IPO: https://w.dev/watch?company_id=1&sig=abc" in body


def test_build_email_body_omits_watch_link_when_absent():
    body = notifier.build_email_body(ROWS)
    assert "Watch this IPO" not in body


def test_build_email_html_includes_watch_link_when_present():
    rows = [dict(ROWS[0], watch_link_url="https://w.dev/watch?company_id=1&sig=abc", watch_link_text="Watch this IPO")]
    html_body = notifier.build_email_html(rows)
    assert 'href="https://w.dev/watch?company_id=1&amp;sig=abc"' in html_body
    assert "Watch this IPO" in html_body


from unittest.mock import patch, MagicMock
import requests


def test_send_alert_returns_true_and_posts_to_resend(monkeypatch):
    monkeypatch.setattr(notifier.config, "RESEND_API_KEY", "re_test_key", raising=False)
    monkeypatch.setattr(notifier.config, "ALERT_FROM", "onboarding@resend.dev")
    monkeypatch.setattr(notifier.config, "ALERT_TO", "me@example.com")

    fake_response = MagicMock()
    fake_response.raise_for_status = MagicMock()

    with patch("ipo_watcher.notifier.requests.post", return_value=fake_response) as mock_post:
        ok = notifier.send_alert(ROWS)

    assert ok is True
    mock_post.assert_called_once_with(
        "https://api.resend.com/emails",
        headers={"Authorization": "Bearer re_test_key"},
        json={
            "from": "onboarding@resend.dev",
            "to": ["me@example.com"],
            "subject": notifier.build_email_subject(ROWS),
            "text": notifier.build_email_body(ROWS),
            "html": notifier.build_email_html(ROWS),
        },
        timeout=30,
    )
    fake_response.raise_for_status.assert_called_once()


def test_send_alert_returns_false_on_connection_error(monkeypatch):
    monkeypatch.setattr(notifier.config, "RESEND_API_KEY", "re_test_key", raising=False)
    monkeypatch.setattr(notifier.config, "ALERT_FROM", "onboarding@resend.dev")
    monkeypatch.setattr(notifier.config, "ALERT_TO", "me@example.com")

    with patch(
        "ipo_watcher.notifier.requests.post",
        side_effect=requests.exceptions.ConnectionError("boom"),
    ):
        ok = notifier.send_alert(ROWS)

    assert ok is False


def test_send_alert_returns_false_on_non_2xx_response(monkeypatch):
    monkeypatch.setattr(notifier.config, "RESEND_API_KEY", "re_test_key", raising=False)
    monkeypatch.setattr(notifier.config, "ALERT_FROM", "onboarding@resend.dev")
    monkeypatch.setattr(notifier.config, "ALERT_TO", "someone-else@example.com")

    fake_response = MagicMock()
    fake_response.raise_for_status.side_effect = requests.exceptions.HTTPError(
        "403 Client Error: Forbidden"
    )

    with patch("ipo_watcher.notifier.requests.post", return_value=fake_response):
        ok = notifier.send_alert(ROWS)

    assert ok is False


def test_send_email_logs_resend_response_body_on_http_error(monkeypatch, caplog):
    monkeypatch.setattr(notifier.config, "RESEND_API_KEY", "re_test_key", raising=False)
    monkeypatch.setattr(notifier.config, "ALERT_FROM", "onboarding@resend.dev")
    monkeypatch.setattr(notifier.config, "ALERT_TO", "someone-else@example.com")

    fake_response = MagicMock()
    fake_response.text = '{"message": "You can only send testing emails to your own email address"}'
    http_error = requests.exceptions.HTTPError("403 Client Error: Forbidden")
    http_error.response = fake_response
    fake_response.raise_for_status.side_effect = http_error

    with patch("ipo_watcher.notifier.requests.post", return_value=fake_response):
        with caplog.at_level("WARNING"):
            ok = notifier.send_alert(ROWS)

    assert ok is False
    assert "own email address" in caplog.text


def test_send_email_logs_without_response_body_on_connection_error(monkeypatch, caplog):
    monkeypatch.setattr(notifier.config, "RESEND_API_KEY", "re_test_key", raising=False)
    monkeypatch.setattr(notifier.config, "ALERT_FROM", "onboarding@resend.dev")
    monkeypatch.setattr(notifier.config, "ALERT_TO", "me@example.com")

    with patch(
        "ipo_watcher.notifier.requests.post",
        side_effect=requests.exceptions.ConnectionError("boom"),
    ):
        with caplog.at_level("WARNING"):
            ok = notifier.send_alert(ROWS)

    assert ok is False
    assert "Resend send failed" in caplog.text


def test_send_alert_returns_true_and_sends_nothing_when_no_rows():
    with patch("ipo_watcher.notifier.requests.post") as mock_post:
        ok = notifier.send_alert([])
    assert ok is True
    mock_post.assert_not_called()


GMP_UPDATE_ROWS = [
    {
        "company_name": "Acme Robotics Ltd",
        "old_pct": 12.0,
        "new_pct": 18.5,
        "prediction_text": "Predicted Listing Gain: +18.9%\n...",
        "closing_today": False,
    },
    {
        "company_name": "Gaurik Fashions Limited",
        "old_pct": 20.0,
        "new_pct": 14.0,
        "prediction_text": "Predicted Listing Gain: +14.3%\n...",
        "closing_today": True,
    },
]


def test_build_gmp_update_subject():
    assert notifier.build_gmp_update_subject(GMP_UPDATE_ROWS) == "IPO Watcher: 2 GMP updates"
    assert notifier.build_gmp_update_subject(GMP_UPDATE_ROWS[:1]) == "IPO Watcher: 1 GMP update"


def test_build_gmp_update_body_shows_movement_and_prediction():
    body = notifier.build_gmp_update_body(GMP_UPDATE_ROWS)
    assert "Acme Robotics Ltd: GMP moved from 12.0% to 18.5%" in body
    assert "Predicted Listing Gain: +18.9%" in body


def test_build_gmp_update_body_does_not_add_extra_blank_lines_without_watch_link():
    body = notifier.build_gmp_update_body(GMP_UPDATE_ROWS)
    assert "\n\n\n" not in body


def test_build_gmp_update_body_shows_first_available_when_no_baseline():
    rows = [{
        "company_name": "Oravel Stays Limited",
        "old_pct": None,
        "new_pct": 9.5,
        "prediction_text": "Predicted Listing Gain: +9.8%\n...",
        "closing_today": False,
    }]
    body = notifier.build_gmp_update_body(rows)
    assert "Oravel Stays Limited: GMP now available at 9.5%" in body
    assert "Predicted Listing Gain: +9.8%" in body


def test_build_gmp_update_body_includes_closing_today_note_only_when_true():
    body = notifier.build_gmp_update_body(GMP_UPDATE_ROWS)
    assert "Gaurik Fashions Limited: GMP moved from 20.0% to 14.0%" in body
    assert body.count("Bidding closes today") == 1


def test_build_gmp_update_html_shows_movement_and_prediction():
    html_body = notifier.build_gmp_update_html(GMP_UPDATE_ROWS)
    assert "Acme Robotics Ltd" in html_body
    assert "12.0%" in html_body
    assert "18.5%" in html_body
    assert "Predicted Listing Gain: +18.9%" in html_body


def test_build_gmp_update_html_shows_first_available_when_no_baseline():
    rows = [{
        "company_name": "Oravel Stays Limited",
        "old_pct": None,
        "new_pct": 9.5,
        "prediction_text": "Predicted Listing Gain: +9.8%\n...",
        "closing_today": False,
    }]
    html_body = notifier.build_gmp_update_html(rows)
    assert "Oravel Stays Limited" in html_body
    assert "GMP now available at 9.5%" in html_body


def test_build_gmp_update_html_includes_closing_today_note_only_when_true():
    html_body = notifier.build_gmp_update_html(GMP_UPDATE_ROWS)
    assert html_body.count("Bidding closes today") == 1


def test_build_gmp_update_body_includes_watch_link_when_present():
    rows = [dict(GMP_UPDATE_ROWS[0], watch_link_url="https://w.dev/unwatch?company_id=1&sig=abc", watch_link_text="Stop watching")]
    body = notifier.build_gmp_update_body(rows)
    assert "Stop watching: https://w.dev/unwatch?company_id=1&sig=abc" in body


def test_build_gmp_update_html_includes_watch_link_when_present():
    rows = [dict(GMP_UPDATE_ROWS[0], watch_link_url="https://w.dev/unwatch?company_id=1&sig=abc", watch_link_text="Stop watching")]
    html_body = notifier.build_gmp_update_html(rows)
    assert 'href="https://w.dev/unwatch?company_id=1&amp;sig=abc"' in html_body


APPLICATION_OPEN_ROWS = [
    {"company_name": "Acme Robotics Ltd", "gmp_pct": 18.4},
    {"company_name": "Gaurik Fashions Limited", "gmp_pct": 9.0},
]


def test_build_application_open_subject():
    assert notifier.build_application_open_subject(APPLICATION_OPEN_ROWS) == "IPO Watcher: 2 IPOs open for bidding today"
    assert notifier.build_application_open_subject(APPLICATION_OPEN_ROWS[:1]) == "IPO Watcher: 1 IPO opens for bidding today"


def test_build_application_open_body_shows_company_and_gmp():
    body = notifier.build_application_open_body(APPLICATION_OPEN_ROWS)
    assert "Acme Robotics Ltd opens for bidding today - GMP at 18.4%" in body


def test_build_application_open_body_does_not_add_extra_blank_lines_without_watch_link():
    body = notifier.build_application_open_body(APPLICATION_OPEN_ROWS)
    assert "\n\n\n" not in body
    assert "Gaurik Fashions Limited opens for bidding today - GMP at 9.0%" in body


def test_build_application_open_html_shows_company_and_gmp():
    html_body = notifier.build_application_open_html(APPLICATION_OPEN_ROWS)
    assert "Acme Robotics Ltd" in html_body
    assert "18.4%" in html_body
    assert "Gaurik Fashions Limited" in html_body
    assert "9.0%" in html_body


def test_build_application_open_body_includes_sebi_disclaimer():
    # This is the one place GMP was shown with zero caveat at all - SEBI's
    # PR No. 75/2026 advises against presenting GMP as a listing-price
    # signal, so every GMP mention needs the disclaimer, not just the
    # ones that already go through scoring.format_prediction.
    body = notifier.build_application_open_body(APPLICATION_OPEN_ROWS)
    assert scoring.DISCLAIMER in body


def test_build_application_open_html_includes_sebi_disclaimer():
    html_body = notifier.build_application_open_html(APPLICATION_OPEN_ROWS)
    assert html.escape(scoring.DISCLAIMER) in html_body


def test_build_application_open_body_includes_watch_link_when_present():
    rows = [dict(APPLICATION_OPEN_ROWS[0], watch_link_url="https://w.dev/watch?company_id=1&sig=abc", watch_link_text="Watch this IPO")]
    body = notifier.build_application_open_body(rows)
    assert "Watch this IPO: https://w.dev/watch?company_id=1&sig=abc" in body


def test_build_application_open_html_includes_watch_link_when_present():
    rows = [dict(APPLICATION_OPEN_ROWS[0], watch_link_url="https://w.dev/watch?company_id=1&sig=abc", watch_link_text="Watch this IPO")]
    html_body = notifier.build_application_open_html(rows)
    assert 'href="https://w.dev/watch?company_id=1&amp;sig=abc"' in html_body


LISTING_DAY_ROWS = [
    {"company_name": "Acme Robotics Ltd", "gmp_pct": 18.4, "listing_price": 145.5, "listing_gain_percent": 21.3},
    {"company_name": "Gaurik Fashions Limited", "gmp_pct": 9.0, "listing_price": 50.0, "listing_gain_percent": None},
]


def test_build_listing_day_subject():
    assert notifier.build_listing_day_subject(LISTING_DAY_ROWS) == "IPO Watcher: 2 IPOs listed today"
    assert notifier.build_listing_day_subject(LISTING_DAY_ROWS[:1]) == "IPO Watcher: 1 IPO listed today"


def test_build_listing_day_body_shows_price_and_gain():
    body = notifier.build_listing_day_body(LISTING_DAY_ROWS)
    assert "Acme Robotics Ltd listed today at 145.5 (+21.3%)" in body


def test_build_listing_day_body_falls_back_when_gain_missing():
    body = notifier.build_listing_day_body(LISTING_DAY_ROWS)
    assert "Gaurik Fashions Limited listed today at 50.0 (gain % not yet available)" in body


def test_send_listing_day_alert_returns_true_and_sends_nothing_when_no_rows():
    with patch("ipo_watcher.notifier.requests.post") as mock_post:
        ok = notifier.send_listing_day_alert([])
    assert ok is True
    mock_post.assert_not_called()


WATCH_DIGEST_ROWS = [
    {"company_name": "Acme Robotics Ltd", "gmp_pct": 18.4, "close_date": "2026-12-10", "days_to_close": 5, "prediction_text": "GMP-based estimate (not a listing-price prediction): +18.9%\n..."},
]


def test_build_watch_digest_subject():
    assert notifier.build_watch_digest_subject(WATCH_DIGEST_ROWS) == "IPO Watcher: daily watch update for 1 IPO"


def test_build_watch_digest_body_shows_close_date_and_prediction():
    body = notifier.build_watch_digest_body(WATCH_DIGEST_ROWS)
    assert "Acme Robotics Ltd" in body
    assert "2026-12-10" in body
    assert "GMP-based estimate (not a listing-price prediction): +18.9%" in body


def test_build_watch_digest_body_falls_back_when_close_date_missing():
    rows = [dict(WATCH_DIGEST_ROWS[0], close_date=None, days_to_close=None)]
    body = notifier.build_watch_digest_body(rows)
    assert "Acme Robotics Ltd: closing date not yet announced" in body


def test_build_watch_digest_html_falls_back_when_close_date_missing():
    rows = [dict(WATCH_DIGEST_ROWS[0], close_date=None, days_to_close=None)]
    html_body = notifier.build_watch_digest_html(rows)
    assert "Closing date not yet announced" in html_body


def test_build_watch_digest_body_shows_gmp_pct_and_days_to_close():
    body = notifier.build_watch_digest_body(WATCH_DIGEST_ROWS)
    assert "GMP at 18.4%" in body
    assert "closes 2026-12-10 (5 days to close)" in body


def test_build_watch_digest_html_shows_gmp_pct_and_days_to_close():
    html_body = notifier.build_watch_digest_html(WATCH_DIGEST_ROWS)
    assert "GMP at 18.4%" in html_body
    assert "Closes 2026-12-10 (5 days to close)" in html_body


def test_build_watch_digest_body_includes_unwatch_link_when_present():
    rows = [dict(WATCH_DIGEST_ROWS[0], watch_link_url="https://w.dev/unwatch?company_id=1&sig=abc", watch_link_text="Stop watching")]
    body = notifier.build_watch_digest_body(rows)
    assert "Stop watching: https://w.dev/unwatch?company_id=1&sig=abc" in body


def test_build_watch_digest_html_includes_unwatch_link_when_present():
    rows = [dict(WATCH_DIGEST_ROWS[0], watch_link_url="https://w.dev/unwatch?company_id=1&sig=abc", watch_link_text="Stop watching")]
    html_body = notifier.build_watch_digest_html(rows)
    assert 'href="https://w.dev/unwatch?company_id=1&amp;sig=abc"' in html_body


def test_send_watch_digest_email_returns_true_and_sends_nothing_when_no_rows():
    with patch("ipo_watcher.notifier.requests.post") as mock_post:
        ok = notifier.send_watch_digest_email([])
    assert ok is True
    mock_post.assert_not_called()


def test_build_watch_rejected_subject_and_body():
    assert notifier.build_watch_rejected_subject("Acme Robotics Ltd") == "IPO Watcher: can't watch Acme Robotics Ltd"
    body = notifier.build_watch_rejected_body("Acme Robotics Ltd", "it's already listed")
    assert body == "Acme Robotics Ltd can't be watched: it's already listed.\n"


def test_send_watch_rejected_email_posts_to_resend(monkeypatch):
    monkeypatch.setattr(notifier.config, "RESEND_API_KEY", "re_test_key", raising=False)
    monkeypatch.setattr(notifier.config, "ALERT_FROM", "onboarding@resend.dev")
    monkeypatch.setattr(notifier.config, "ALERT_TO", "me@example.com")
    fake_response = MagicMock()
    fake_response.raise_for_status = MagicMock()
    with patch("ipo_watcher.notifier.requests.post", return_value=fake_response) as mock_post:
        ok = notifier.send_watch_rejected_email("Acme Robotics Ltd", "it's already listed")
    assert ok is True
    mock_post.assert_called_once()


def test_send_application_open_alert_returns_true_and_sends_nothing_when_no_rows():
    with patch("ipo_watcher.notifier.requests.post") as mock_post:
        ok = notifier.send_application_open_alert([])
    assert ok is True
    mock_post.assert_not_called()


def test_send_application_open_alert_posts_to_resend(monkeypatch):
    monkeypatch.setattr(notifier.config, "RESEND_API_KEY", "re_test_key", raising=False)
    monkeypatch.setattr(notifier.config, "ALERT_FROM", "onboarding@resend.dev")
    monkeypatch.setattr(notifier.config, "ALERT_TO", "me@example.com")

    fake_response = MagicMock()
    fake_response.raise_for_status = MagicMock()

    with patch("ipo_watcher.notifier.requests.post", return_value=fake_response) as mock_post:
        ok = notifier.send_application_open_alert(APPLICATION_OPEN_ROWS)

    assert ok is True
    mock_post.assert_called_once()


def test_send_gmp_update_alert_returns_true_and_sends_nothing_when_no_rows():
    with patch("ipo_watcher.notifier.requests.post") as mock_post:
        ok = notifier.send_gmp_update_alert([])
    assert ok is True
    mock_post.assert_not_called()


def test_send_gmp_update_alert_posts_to_resend(monkeypatch):
    monkeypatch.setattr(notifier.config, "RESEND_API_KEY", "re_test_key", raising=False)
    monkeypatch.setattr(notifier.config, "ALERT_FROM", "onboarding@resend.dev")
    monkeypatch.setattr(notifier.config, "ALERT_TO", "me@example.com")

    fake_response = MagicMock()
    fake_response.raise_for_status = MagicMock()

    with patch("ipo_watcher.notifier.requests.post", return_value=fake_response) as mock_post:
        ok = notifier.send_gmp_update_alert(GMP_UPDATE_ROWS)

    assert ok is True
    mock_post.assert_called_once()
