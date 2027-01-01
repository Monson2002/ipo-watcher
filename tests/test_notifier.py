import datetime
import html

import pytest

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


def _cfg(monkeypatch, key="xkeysib-test", sender="owner@gmail.com"):
    monkeypatch.setattr(notifier.config, "BREVO_API_KEY", key, raising=False)
    monkeypatch.setattr(notifier.config, "ALERT_FROM", sender)


def _resp(status=201):
    r = MagicMock()
    r.status_code = status
    return r


def _http_error(status, body_text="", message="", code="bad_request"):
    r = MagicMock()
    r.status_code = status
    r.text = body_text
    r.json.return_value = {"code": code, "message": message}
    r.raise_for_status.side_effect = requests.exceptions.HTTPError(f"{status} error", response=r)
    return r


def test_send_email_posts_to_brevo(monkeypatch):
    _cfg(monkeypatch)
    with patch("ipo_watcher.notifier.requests.post", return_value=_resp(201)) as mock_post:
        out = notifier._send_email("a@x.com", "S", "t", "<html><body>h</body></html>")
    assert out == notifier.SENT
    assert mock_post.call_args[0][0] == "https://api.brevo.com/v3/smtp/email"
    kw = mock_post.call_args[1]
    assert kw["headers"]["api-key"] == "xkeysib-test"
    assert kw["json"]["sender"] == {"name": "IPO Watcher", "email": "owner@gmail.com"}
    assert kw["json"]["to"] == [{"email": "a@x.com"}]
    assert kw["json"]["subject"] == "S"
    assert notifier.CREDIT_TEXT in kw["json"]["textContent"]
    assert "headers" not in kw["json"]


def test_send_email_4xx_is_permanent(monkeypatch):
    _cfg(monkeypatch)
    with patch("ipo_watcher.notifier.requests.post", return_value=_http_error(400)):
        assert notifier._send_email("a@x.com", "S", "t", "<p>h</p>") == notifier.PERMANENT


@pytest.mark.parametrize("status", [401, 402, 403])
def test_send_email_account_level_status_is_transient(monkeypatch, status):
    _cfg(monkeypatch)
    with patch("ipo_watcher.notifier.requests.post", return_value=_http_error(status)):
        assert notifier._send_email("a@x.com", "S", "t", "<p>h</p>") == notifier.TRANSIENT


def test_send_email_400_with_account_code_is_transient(monkeypatch):
    _cfg(monkeypatch)
    with patch("ipo_watcher.notifier.requests.post", return_value=_http_error(400, code="not_enough_credits")):
        assert notifier._send_email("a@x.com", "S", "t", "<p>h</p>") == notifier.TRANSIENT


def test_send_email_429_is_transient(monkeypatch):
    _cfg(monkeypatch)
    with patch("ipo_watcher.notifier.requests.post", return_value=_http_error(429)):
        assert notifier._send_email("a@x.com", "S", "t", "<p>h</p>") == notifier.TRANSIENT


def test_send_email_5xx_is_transient(monkeypatch):
    _cfg(monkeypatch)
    with patch("ipo_watcher.notifier.requests.post", return_value=_http_error(503)):
        assert notifier._send_email("a@x.com", "S", "t", "<p>h</p>") == notifier.TRANSIENT


def test_send_email_connection_error_is_transient(monkeypatch):
    _cfg(monkeypatch)
    with patch("ipo_watcher.notifier.requests.post", side_effect=requests.ConnectionError("boom")):
        assert notifier._send_email("a@x.com", "S", "t", "<p>h</p>") == notifier.TRANSIENT


def test_send_email_missing_key_is_transient_without_network(monkeypatch):
    for key, sender in (("", "owner@gmail.com"), ("xkeysib-test", "")):
        _cfg(monkeypatch, key, sender)
        with patch("ipo_watcher.notifier.requests.post") as mock_post:
            assert notifier._send_email("a@x.com", "S", "t", "<p>h</p>") == notifier.TRANSIENT
        mock_post.assert_not_called()


def test_send_email_failure_log_never_contains_recipient(monkeypatch, caplog):
    _cfg(monkeypatch)
    err = _http_error(400, body_text="bad a@x.com", message="invalid a@x.com")
    with patch("ipo_watcher.notifier.requests.post", return_value=err):
        with caplog.at_level("DEBUG"):
            notifier._send_email("a@x.com", "S", "t", "<p>h</p>")
    assert "Brevo send failed" in caplog.text
    assert "a@x.com" not in caplog.text


def test_send_email_adds_unsubscribe_footer_and_headers(monkeypatch):
    _cfg(monkeypatch)
    url = "https://w.dev/unsubscribe?subscriber_id=7&sig=x"
    with patch("ipo_watcher.notifier.requests.post", return_value=_resp()) as mock_post:
        notifier._send_email("a@x.com", "S", "t", "<html><body>h</body></html>", unsubscribe_url=url)
    j = mock_post.call_args[1]["json"]
    assert j["headers"] == {
        "List-Unsubscribe": f"<{url}>",
        "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
    }
    assert f"Stop these emails: {url}" in j["textContent"]
    assert html.escape(url) in j["htmlContent"]


def test_send_email_appends_credit_line(monkeypatch):
    _cfg(monkeypatch)
    with patch("ipo_watcher.notifier.requests.post", return_value=_resp()) as mock_post:
        notifier.send_alert("a@x.com", ROWS)
    j = mock_post.call_args[1]["json"]
    assert j["textContent"].endswith(notifier.CREDIT_TEXT)
    assert j["htmlContent"].index(notifier.CREDIT_HTML) < j["htmlContent"].index("</body>")


def test_send_email_puts_footer_inside_the_card(monkeypatch):
    _cfg(monkeypatch)
    url = "https://w.dev/unsubscribe?subscriber_id=7&sig=x"
    with patch("ipo_watcher.notifier.requests.post", return_value=_resp()) as mock_post:
        notifier.send_alert("a@x.com", ROWS, url)
    body = mock_post.call_args[1]["json"]["htmlContent"]
    card_close = body.index("    </div>\n  </body>")
    assert body.index(notifier.CREDIT_HTML) < card_close
    assert body.index(html.escape(url)) < card_close
    assert body.count(notifier.CREDIT_HTML) == 1
    assert "<!--footer-->" not in body


def test_send_alert_empty_rows_returns_sent_without_post():
    with patch("ipo_watcher.notifier.requests.post") as mock_post:
        assert notifier.send_alert("a@x.com", []) == notifier.SENT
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
        ok = notifier.send_listing_day_alert("a@x.com", [])
    assert ok == notifier.SENT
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
        ok = notifier.send_watch_digest_email("a@x.com", [])
    assert ok == notifier.SENT
    mock_post.assert_not_called()


def test_build_watch_rejected_subject_and_body():
    assert notifier.build_watch_rejected_subject("Acme Robotics Ltd") == "IPO Watcher: can't watch Acme Robotics Ltd"
    body = notifier.build_watch_rejected_body("Acme Robotics Ltd", "it's already listed")
    assert body == "Acme Robotics Ltd can't be watched: it's already listed.\n"


def test_send_watch_rejected_email_posts_to_brevo(monkeypatch):
    _cfg(monkeypatch)
    fake_response = MagicMock()
    fake_response.status_code = 201
    with patch("ipo_watcher.notifier.requests.post", return_value=fake_response) as mock_post:
        ok = notifier.send_watch_rejected_email("a@x.com", "Acme Robotics Ltd", "it's already listed")
    assert ok == notifier.SENT
    mock_post.assert_called_once()


def test_send_application_open_alert_returns_true_and_sends_nothing_when_no_rows():
    with patch("ipo_watcher.notifier.requests.post") as mock_post:
        ok = notifier.send_application_open_alert("a@x.com", [])
    assert ok == notifier.SENT
    mock_post.assert_not_called()


def test_send_application_open_alert_posts_to_brevo(monkeypatch):
    _cfg(monkeypatch)

    fake_response = MagicMock()
    fake_response.status_code = 201

    with patch("ipo_watcher.notifier.requests.post", return_value=fake_response) as mock_post:
        ok = notifier.send_application_open_alert("a@x.com", APPLICATION_OPEN_ROWS)

    assert ok == notifier.SENT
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


def test_send_email_credit_line_without_body_tag(monkeypatch):
    _cfg(monkeypatch)
    with patch("ipo_watcher.notifier.requests.post", return_value=_resp()) as mock_post:
        notifier._send_email("a@x.com", "s", "plain", "<p>no body tag</p>")
    assert notifier.CREDIT_HTML in mock_post.call_args.kwargs["json"]["htmlContent"]


def test_threshold_email_posted_text_has_credit_exactly_once(monkeypatch):
    _cfg(monkeypatch)
    rows = [{
        "company_name": "Acme Ltd", "crossed": ["QIB crossed 100×"],
        "qib_times": 142.3, "nii_times": 61.0, "retail_times": 18.4, "total_times": 74.9,
        "close_date": "2026-12-29", "is_final": False,
    }]
    with patch("ipo_watcher.notifier.requests.post") as mock_post:
        notifier.send_subscription_threshold_alert("a@x.com", rows)
    sent = mock_post.call_args.kwargs["json"]
    assert sent["textContent"].count(notifier.CREDIT_TEXT) == 1
    assert sent["htmlContent"].count("IPO Data By IPO Guru") == 1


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


def test_welcome_email_content(monkeypatch):
    calls = []
    monkeypatch.setattr(notifier, "_send_email", lambda *a, **k: calls.append((a, k)) or notifier.SENT)
    assert notifier.send_welcome_email("f@x.com", "Priya", "Monson", "https://w/u") == notifier.SENT
    (to, subject, text, html_body, *rest), kw = calls[0]
    unsub = rest[0] if rest else kw["unsubscribe_url"]
    assert to == "f@x.com"
    assert subject == "IPO Watcher: Monson added you to IPO alerts"
    for body in (text, html_body):
        for phrase in ("Hi Priya", "new SEBI filings", "opens for bidding", "QIB", "Watch this IPO", "spam", "not spam"):
            assert phrase in body
    assert unsub == "https://w/u"
