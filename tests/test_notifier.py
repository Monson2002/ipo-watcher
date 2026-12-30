import datetime
import html

from ipo_watcher import notifier

ROWS = [
    {
        "company_name": "Example Textiles Ltd",
        "filing_type": "DRHP",
        "filing_date": "2026-09-05",
        "document_url": "https://www.sebi.gov.in/sebi_data/attachdocs/sep-2026/1.pdf",
        "source_page_url": "https://www.sebi.gov.in/filings/public-issues/sep-2026/example-textiles-drhp_1.html",
        "is_first_filing": 1,
    },
    {
        "company_name": "Acme Robotics Ltd",
        "filing_type": "Corrigendum to DRHP",
        "filing_date": "2026-09-05",
        "document_url": "https://www.sebi.gov.in/sebi_data/attachdocs/sep-2026/2.pdf",
        "source_page_url": "https://www.sebi.gov.in/filings/public-issues/sep-2026/acme-corrigendum_2.html",
        "is_first_filing": 0,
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


def test_build_email_html_labels_new_vs_existing_company():
    html_body = notifier.build_email_html(ROWS)
    assert "New company" in html_body
    assert "Example Textiles Ltd" in html_body
    assert "DRHP filed 2026-09-05" in html_body
    assert "https://www.sebi.gov.in/sebi_data/attachdocs/sep-2026/1.pdf" in html_body
    assert "Existing company" in html_body
    assert "Acme Robotics Ltd" in html_body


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
            "text": notifier.build_email_body(ROWS) + "\n" + notifier.CREDIT_TEXT,
            "html": notifier.build_email_html(ROWS).replace("</body>", notifier._CREDIT_DIV + "</body>"),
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


APPLICATION_OPEN_ROWS = [
    {"company_name": "Acme Robotics Ltd"},
    {"company_name": "Gaurik Fashions Limited"},
]


def test_build_application_open_subject():
    assert notifier.build_application_open_subject(APPLICATION_OPEN_ROWS) == "IPO Watcher: 2 IPOs open for bidding today"
    assert notifier.build_application_open_subject(APPLICATION_OPEN_ROWS[:1]) == "IPO Watcher: 1 IPO opens for bidding today"


def test_build_application_open_body_shows_company():
    body = notifier.build_application_open_body(APPLICATION_OPEN_ROWS)
    assert "Acme Robotics Ltd opens for bidding today" in body


def test_build_application_open_body_does_not_add_extra_blank_lines_without_watch_link():
    body = notifier.build_application_open_body(APPLICATION_OPEN_ROWS)
    assert "\n\n\n" not in body
    assert "Gaurik Fashions Limited opens for bidding today" in body


def test_build_application_open_html_shows_company():
    html_body = notifier.build_application_open_html(APPLICATION_OPEN_ROWS)
    assert "Acme Robotics Ltd" in html_body
    assert "Opens for bidding today" in html_body
    assert "Gaurik Fashions Limited" in html_body


def test_application_open_email_has_no_gmp():
    body = notifier.build_application_open_body(APPLICATION_OPEN_ROWS)
    page = notifier.build_application_open_html(APPLICATION_OPEN_ROWS)
    for text in (body, page):
        assert "GMP" not in text


def test_filing_email_has_no_gmp_line():
    assert "GMP" not in notifier.build_email_body(ROWS)
    assert "GMP" not in notifier.build_email_html(ROWS)


def test_build_application_open_body_includes_watch_link_when_present():
    rows = [dict(APPLICATION_OPEN_ROWS[0], watch_link_url="https://w.dev/watch?company_id=1&sig=abc", watch_link_text="Watch this IPO")]
    body = notifier.build_application_open_body(rows)
    assert "Watch this IPO: https://w.dev/watch?company_id=1&sig=abc" in body


def test_build_application_open_html_includes_watch_link_when_present():
    rows = [dict(APPLICATION_OPEN_ROWS[0], watch_link_url="https://w.dev/watch?company_id=1&sig=abc", watch_link_text="Watch this IPO")]
    html_body = notifier.build_application_open_html(rows)
    assert 'href="https://w.dev/watch?company_id=1&amp;sig=abc"' in html_body


LISTING_DAY_ROWS = [
    {"company_name": "Acme Robotics Ltd", "listing_price": 145.5, "listing_gain_pct": 21.3, "qib_times": None, "total_times": None},
    {"company_name": "Gaurik Fashions Limited", "listing_price": 50.0, "listing_gain_pct": None, "qib_times": None, "total_times": None},
]


def test_build_listing_day_body_shows_gain_and_final_subscription():
    rows = [{"company_name": "Acme", "listing_price": 807.4, "listing_gain_pct": 49.8, "qib_times": 226.58, "total_times": 103.27}]
    body = notifier.build_listing_day_body(rows)
    assert "807.4 (+49.8%)" in body
    assert "QIB 226.6× · Total 103.3×" in body
    assert "Final subscription: QIB n/a · Total n/a" in notifier.build_listing_day_body(LISTING_DAY_ROWS)


def test_build_listing_day_subject():
    assert notifier.build_listing_day_subject(LISTING_DAY_ROWS) == "IPO Watcher: 2 IPOs listed"
    assert notifier.build_listing_day_subject(LISTING_DAY_ROWS[:1]) == "IPO Watcher: 1 IPO listed"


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
    {"company_name": "Acme Robotics Ltd", "status": "open", "close_date": "2026-12-10", "days_to_close": 5,
     "qib_times": 142.3, "nii_times": 61.0, "retail_times": None, "total_times": 74.9},
]


def test_build_watch_digest_subject():
    assert notifier.build_watch_digest_subject(WATCH_DIGEST_ROWS) == "IPO Watcher: daily watch update for 1 IPO"


def test_build_watch_digest_body_shows_close_date_and_subscription():
    body = notifier.build_watch_digest_body(WATCH_DIGEST_ROWS)
    assert "Acme Robotics Ltd" in body
    assert "2026-12-10" in body
    assert "QIB 142.3× · NII 61.0× · Retail n/a · Total 74.9×" in body
    assert "GMP" not in body


def test_build_watch_digest_upcoming_or_all_none_says_not_yet_available():
    up = dict(WATCH_DIGEST_ROWS[0], status="upcoming")
    nones = dict(WATCH_DIGEST_ROWS[0], qib_times=None, nii_times=None, total_times=None)
    for r in (up, nones):
        assert "Subscription not yet available" in notifier.build_watch_digest_body([r])
        assert "Subscription not yet available" in notifier.build_watch_digest_html([r])


def test_build_watch_digest_body_falls_back_when_close_date_missing():
    rows = [dict(WATCH_DIGEST_ROWS[0], close_date=None, days_to_close=None)]
    body = notifier.build_watch_digest_body(rows)
    assert "Acme Robotics Ltd: closing date not yet announced" in body


def test_build_watch_digest_html_falls_back_when_close_date_missing():
    rows = [dict(WATCH_DIGEST_ROWS[0], close_date=None, days_to_close=None)]
    html_body = notifier.build_watch_digest_html(rows)
    assert "Closing date not yet announced" in html_body


def test_build_watch_digest_body_shows_days_to_close():
    body = notifier.build_watch_digest_body(WATCH_DIGEST_ROWS)
    assert "closes 2026-12-10 (5 days to close)" in body


def test_build_watch_digest_html_shows_days_to_close():
    html_body = notifier.build_watch_digest_html(WATCH_DIGEST_ROWS)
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


def test_subscription_figures_text_formats_and_handles_none():
    r = {"qib_times": 142.34, "nii_times": 61.0, "retail_times": None, "total_times": 74.9}
    assert notifier.subscription_figures_text(r) == "QIB 142.3× · NII 61.0× · Retail n/a · Total 74.9×"


def test_threshold_alert_body_contains_crossing_figures_and_final():
    rows = [{
        "company_name": "Acme Ltd", "crossed": ["QIB crossed 100×", "Total crossed 50×"],
        "qib_times": 142.3, "nii_times": 61.0, "retail_times": 18.4, "total_times": 74.9,
        "close_date": "2026-12-29", "is_final": True,
    }]
    assert notifier.build_subscription_threshold_subject(rows) == "IPO Watcher: 1 IPO crossed a subscription level"
    body = notifier.build_subscription_threshold_body(rows)
    assert "Acme Ltd — QIB crossed 100×, Total crossed 50× · QIB 142.3× · NII 61.0× · Retail 18.4× · Total 74.9× · closes 2026-12-29 (final)" in body
    page = notifier.build_subscription_threshold_html(rows)
    assert "QIB crossed 100×" in page
    assert notifier.CREDIT_TEXT not in body and "ipoguru" not in page


def test_send_email_appends_credit_line():
    with patch("ipo_watcher.notifier.requests.post") as mock_post:
        notifier._send_email("s", "plain", "<html><body><p>x</p></body></html>")
    sent = mock_post.call_args.kwargs["json"]
    assert sent["text"].endswith(notifier.CREDIT_TEXT)
    assert sent["html"].index('href="https://www.ipoguru.in"') < sent["html"].index("</body>")
    with patch("ipo_watcher.notifier.requests.post") as mock_post:
        notifier._send_email("s", "plain", "<p>no body tag</p>")
    assert notifier.CREDIT_HTML in mock_post.call_args.kwargs["json"]["html"]


def test_threshold_email_posted_text_has_credit_exactly_once():
    rows = [{
        "company_name": "Acme Ltd", "crossed": ["QIB crossed 100×"],
        "qib_times": 142.3, "nii_times": 61.0, "retail_times": 18.4, "total_times": 74.9,
        "close_date": "2026-12-29", "is_final": False,
    }]
    with patch("ipo_watcher.notifier.requests.post") as mock_post:
        notifier.send_subscription_threshold_alert(rows)
    sent = mock_post.call_args.kwargs["json"]
    assert sent["text"].count(notifier.CREDIT_TEXT) == 1
    assert sent["html"].count("IPO Data By IPO Guru") == 1


def test_threshold_line_without_close_date_says_not_yet_announced():
    rows = [{
        "company_name": "Acme Ltd", "crossed": ["QIB crossed 100×"],
        "qib_times": 142.3, "nii_times": 61.0, "retail_times": 18.4, "total_times": 74.9,
        "close_date": None, "is_final": False,
    }]
    body = notifier.build_subscription_threshold_body(rows)
    assert "closing date not yet announced" in body
    assert "None" not in body


def test_build_watch_digest_body_omits_negative_days_to_close():
    rows = [dict(WATCH_DIGEST_ROWS[0], close_date="2026-12-04", days_to_close=-2)]
    body = notifier.build_watch_digest_body(rows)
    assert "closes 2026-12-04" in body
    assert "days to close" not in body


def test_listing_day_says_listed_on_date_when_not_today(monkeypatch):
    today = datetime.datetime.now(notifier.config.IST).date().isoformat()
    late = dict(LISTING_DAY_ROWS[0], listing_date="2026-12-18")
    on_time = dict(LISTING_DAY_ROWS[0], listing_date=today)
    assert "Acme Robotics Ltd listed on 2026-12-18 at 145.5" in notifier.build_listing_day_body([late])
    assert "Acme Robotics Ltd listed today at 145.5" in notifier.build_listing_day_body([on_time])


def test_threshold_body_has_no_trailing_blank_lines():
    rows = [{
        "company_name": "Acme Ltd", "crossed": ["QIB crossed 50×"],
        "qib_times": 60.0, "nii_times": None, "retail_times": None, "total_times": None,
        "close_date": "2026-12-29", "is_final": False,
    }]
    body = notifier.build_subscription_threshold_body(rows)
    assert body.endswith("\n") and not body.endswith("\n\n")
