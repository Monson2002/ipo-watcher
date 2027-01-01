import datetime
import html
import logging

import requests

from . import config

log = logging.getLogger("ipo_watcher.notifier")

_HTML_WRAPPER = """<!doctype html>
<html>
  <body style="margin:0;padding:24px;background:#f3f4f6;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;">
    <div style="max-width:640px;margin:0 auto;background:#ffffff;border-radius:8px;padding:24px;">
      <h2 style="margin:0 0 4px;color:#111827;font-size:20px;">IPO Watcher</h2>
      <p style="margin:0 0 16px;color:#6b7280;font-size:13px;">{subtitle}</p>
      {cards}
      <!--footer-->
    </div>
  </body>
</html>"""


CREDIT_TEXT = "IPO Data By IPO Guru — https://www.ipoguru.in"
CREDIT_HTML = '<a href="https://www.ipoguru.in">IPO Data By IPO Guru</a>'
_CREDIT_DIV = f'<div style="font-size:12px;color:#9ca3af;margin-top:16px;">{CREDIT_HTML}</div>'


def _watch_link_text_fragment(r):
    url = r.get("watch_link_url")
    if not url:
        return ""
    return f"{r['watch_link_text']}: {url}"


def _watch_link_html_fragment(r):
    url = r.get("watch_link_url")
    if not url:
        return ""
    return f'<div style="font-size:13px;margin-top:8px;"><a href="{html.escape(url)}" style="color:#2563eb;text-decoration:none;">{html.escape(r["watch_link_text"])}</a></div>'


def build_email_subject(rows):
    count = len(rows)
    plural = "" if count == 1 else "s"
    return f"IPO Watcher: {count} new SEBI filing{plural}"


def build_email_body(rows):
    lines = []
    for r in rows:
        header = "New company" if r["is_first_filing"] else "Existing company"
        lines.append(f"{header}: {r['company_name']}")
        lines.append(f"  {r['filing_type']} filed {r['filing_date']}")
        lines.append(f"  {r['document_url']}")
        lines.append(f"  (source: {r['source_page_url']})")
        link_fragment = _watch_link_text_fragment(r)
        if link_fragment:
            lines.append(link_fragment)
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def build_email_html(rows):
    cards = []
    for r in rows:
        header = "New company" if r["is_first_filing"] else "Existing company"
        accent = "#2563eb" if r["is_first_filing"] else "#6b7280"
        cards.append(f"""
      <div style="border-bottom:1px solid #e5e7eb;padding:16px 0;">
        <div style="font-size:12px;font-weight:600;color:{accent};text-transform:uppercase;letter-spacing:0.04em;">{html.escape(header)}</div>
        <div style="font-size:16px;font-weight:600;color:#111827;margin:4px 0 2px;">{html.escape(r['company_name'])}</div>
        <div style="font-size:14px;color:#374151;">{html.escape(r['filing_type'])} filed {html.escape(r['filing_date'])}</div>
        <div style="font-size:14px;margin-top:8px;"><a href="{html.escape(r['document_url'])}" style="color:#2563eb;text-decoration:none;">View filing PDF</a></div>
        <div style="font-size:12px;color:#9ca3af;margin-top:4px;">source: <a href="{html.escape(r['source_page_url'])}" style="color:#9ca3af;">{html.escape(r['source_page_url'])}</a></div>
        {_watch_link_html_fragment(r)}
      </div>""")
    count = len(rows)
    subtitle = f"{count} new SEBI filing{'' if count == 1 else 's'}"
    return _HTML_WRAPPER.format(subtitle=subtitle, cards="".join(cards))


SENT = "sent"
PERMANENT = "permanent"  # the recipient/request will never succeed; do not retry
TRANSIENT = "transient"  # retry on a later run

_ACCOUNT_CODES = {"unauthorized", "permission_denied", "not_enough_credits"}
BREVO_URL = "https://api.brevo.com/v3/smtp/email"


def _send_email(to_email, subject, text_body, html_body, unsubscribe_url=None):
    """Sends one email via Brevo. Returns SENT, PERMANENT (4xx other than
    429 and account-level 401/402/403: bad address, rejected request) or
    TRANSIENT (429, 5xx, network error, or missing config). Never logs the
    recipient address."""
    if not config.BREVO_API_KEY or not config.ALERT_FROM:
        log.error("Brevo send skipped: BREVO_API_KEY or ALERT_FROM is not configured")
        return TRANSIENT
    footer_html = ""
    if unsubscribe_url:
        text_body = text_body + f"\n\nStop these emails: {unsubscribe_url}"
        footer_html = (
            '<div style="font-size:12px;color:#9ca3af;margin-top:16px;">'
            f'<a href="{html.escape(unsubscribe_url)}">Stop these emails</a></div>'
        )
    text_body = text_body + "\n" + CREDIT_TEXT
    footer_html += _CREDIT_DIV
    if "<!--footer-->" in html_body:
        html_body = html_body.replace("<!--footer-->", footer_html, 1)
    elif "</body>" in html_body:
        html_body = html_body.replace("</body>", footer_html + "</body>", 1)
    else:
        html_body += footer_html
    payload = {
        "sender": {"name": "IPO Watcher", "email": config.ALERT_FROM},
        "to": [{"email": to_email}],
        "subject": subject,
        "textContent": text_body,
        "htmlContent": html_body,
    }
    if unsubscribe_url:
        payload["headers"] = {
            "List-Unsubscribe": f"<{unsubscribe_url}>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        }
    try:
        response = requests.post(
            BREVO_URL,
            headers={"api-key": config.BREVO_API_KEY, "accept": "application/json"},
            json=payload,
            timeout=30,
        )
        response.raise_for_status()
        return SENT
    except requests.RequestException as exc:
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
        code = None
        if response is not None:
            try:
                code = response.json().get("code")
            except (ValueError, AttributeError):
                pass
        # Only status and Brevo's error code: message text can echo the address.
        log.warning("Brevo send failed: status=%s code=%s", status, code)
        # Account-level refusals hit every recipient at once: retry, never "done".
        if status in (401, 402, 403) or code in _ACCOUNT_CODES:
            return TRANSIENT
        if status is not None and 400 <= status < 500 and status != 429:
            return PERMANENT
        return TRANSIENT


def send_alert(to_email, rows, unsubscribe_url=None):
    """Sends one batched email for all rows. Returns SENT, PERMANENT or
    TRANSIENT; the caller retries (by not marking these filings as
    notified) only on TRANSIENT."""
    if not rows:
        return SENT
    return _send_email(
        to_email, build_email_subject(rows), build_email_body(rows), build_email_html(rows),
        unsubscribe_url,
    )


def build_application_open_subject(rows):
    count = len(rows)
    noun = "IPO" if count == 1 else "IPOs"
    verb = "opens" if count == 1 else "open"
    return f"IPO Watcher: {count} {noun} {verb} for bidding today"


def _application_open_fragment(r):
    return f"{r['company_name']} opens for bidding today"


def build_application_open_body(rows):
    lines = []
    for r in rows:
        lines.append(_application_open_fragment(r))
        link_fragment = _watch_link_text_fragment(r)
        if link_fragment:
            lines.append(link_fragment)
    return "\n".join(lines).strip() + "\n"


def build_application_open_html(rows):
    cards = []
    for r in rows:
        cards.append(f"""
      <div style="border-bottom:1px solid #e5e7eb;padding:16px 0;">
        <div style="font-size:16px;font-weight:600;color:#111827;margin:0 0 4px;">{html.escape(r['company_name'])}</div>
        <div style="font-size:14px;color:#374151;">Opens for bidding today</div>
        {_watch_link_html_fragment(r)}
      </div>""")
    count = len(rows)
    subtitle = f"{count} IPO{'' if count == 1 else 's'} open{'s' if count == 1 else ''} for bidding today"
    return _HTML_WRAPPER.format(subtitle=subtitle, cards="".join(cards))


def send_application_open_alert(to_email, rows, unsubscribe_url=None):
    """Sends one batched email for all application-window-opens-today
    rows. Same outcome contract as send_alert."""
    if not rows:
        return SENT
    return _send_email(
        to_email,
        build_application_open_subject(rows),
        build_application_open_body(rows),
        build_application_open_html(rows),
        unsubscribe_url,
    )


def build_listing_day_subject(rows):
    count = len(rows)
    noun = "IPO" if count == 1 else "IPOs"
    return f"IPO Watcher: {count} {noun} listed"


def _listed_when(listing_date):
    # The alert can arrive days late (e.g. polls failed in between), so only
    # say "today" when it really is; a missing date keeps the old wording.
    today = datetime.datetime.now(config.IST).date().isoformat()
    return "listed today" if listing_date in (None, today) else f"listed on {listing_date}"


def _listing_day_fragment(r):
    gain = r["listing_gain_pct"]
    gain_text = "gain % not yet available" if gain is None else f"{gain:+.1f}%"
    def f(v):
        return "n/a" if v is None else f"{v:.1f}×"
    return (
        f"{r['company_name']} {_listed_when(r.get('listing_date'))} at {r['listing_price']:.1f} ({gain_text})\n"
        f"Final subscription: QIB {f(r.get('qib_times'))} · Total {f(r.get('total_times'))}"
    )


def build_listing_day_body(rows):
    return "\n".join(_listing_day_fragment(r) for r in rows).strip() + "\n"


def build_listing_day_html(rows):
    cards = [f"""
      <div style="border-bottom:1px solid #e5e7eb;padding:16px 0;">
        <div style="font-size:16px;font-weight:600;color:#111827;margin:0 0 4px;">{html.escape(r['company_name'])}</div>
        <div style="font-size:14px;color:#374151;white-space:pre-line;">{html.escape(_listing_day_fragment(r))}</div>
      </div>""" for r in rows]
    count = len(rows)
    subtitle = f"{count} IPO{'' if count == 1 else 's'} listed today"
    return _HTML_WRAPPER.format(subtitle=subtitle, cards="".join(cards))


def send_listing_day_alert(to_email, rows, unsubscribe_url=None):
    if not rows:
        return SENT
    return _send_email(to_email, build_listing_day_subject(rows), build_listing_day_body(rows), build_listing_day_html(rows), unsubscribe_url)


def build_watch_digest_subject(rows):
    count = len(rows)
    noun = "IPO" if count == 1 else "IPOs"
    return f"IPO Watcher: daily watch update for {count} {noun}"


def _watch_digest_close_date_fragment(r):
    if r["close_date"] is None:
        return "closing date not yet announced"
    days = r.get("days_to_close")
    # A negative count means IPO Guru's status lags past close_date; say nothing rather than "-1 days".
    suffix = f" ({days} days to close)" if days is not None and days >= 0 else ""
    return f"closes {r['close_date']}{suffix}"


def _watch_digest_subscription_fragment(r):
    keys = ("qib_times", "nii_times", "retail_times", "total_times")
    if r["status"] == "upcoming" or all(r[k] is None for k in keys):
        return "Subscription not yet available"
    return subscription_figures_text(r)


def build_watch_digest_body(rows):
    lines = []
    for r in rows:
        lines.append(f"{r['company_name']}: {_watch_digest_close_date_fragment(r)}")
        lines.append(_watch_digest_subscription_fragment(r))
        link_fragment = _watch_link_text_fragment(r)
        if link_fragment:
            lines.append(link_fragment)
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def build_watch_digest_html(rows):
    cards = [f"""
      <div style="border-bottom:1px solid #e5e7eb;padding:16px 0;">
        <div style="font-size:16px;font-weight:600;color:#111827;margin:0 0 4px;">{html.escape(r['company_name'])}</div>
        <div style="font-size:14px;color:#374151;">{html.escape(_watch_digest_close_date_fragment(r).capitalize())}</div>
        <div style="font-size:14px;color:#374151;">{html.escape(_watch_digest_subscription_fragment(r))}</div>
        {_watch_link_html_fragment(r)}
      </div>""" for r in rows]
    count = len(rows)
    subtitle = f"Daily watch update for {count} IPO{'' if count == 1 else 's'}"
    return _HTML_WRAPPER.format(subtitle=subtitle, cards="".join(cards))


def send_watch_digest_email(to_email, rows, unsubscribe_url=None):
    if not rows:
        return SENT
    return _send_email(to_email, build_watch_digest_subject(rows), build_watch_digest_body(rows), build_watch_digest_html(rows), unsubscribe_url)


def build_watch_rejected_subject(company_name):
    return f"IPO Watcher: can't watch {company_name}"


def build_watch_rejected_body(company_name, reason):
    return f"{company_name} can't be watched: {reason}.\n"


def build_watch_rejected_html(company_name, reason):
    return _HTML_WRAPPER.format(
        subtitle="Watch request couldn't be completed",
        cards=f"""
      <div style="padding:16px 0;">
        <div style="font-size:16px;font-weight:600;color:#111827;">{html.escape(company_name)}</div>
        <div style="font-size:14px;color:#374151;margin-top:4px;">can't be watched: {html.escape(reason)}.</div>
      </div>""",
    )


def send_watch_rejected_email(to_email, company_name, reason, unsubscribe_url=None):
    return _send_email(
        to_email,
        build_watch_rejected_subject(company_name),
        build_watch_rejected_body(company_name, reason),
        build_watch_rejected_html(company_name, reason),
        unsubscribe_url,
    )


def subscription_figures_text(r):
    def f(v):
        return "n/a" if v is None else f"{v:.1f}×"
    return (
        f"QIB {f(r['qib_times'])} · NII {f(r['nii_times'])} · "
        f"Retail {f(r['retail_times'])} · Total {f(r['total_times'])}"
    )


def build_subscription_threshold_subject(rows):
    n = len(rows)
    return f"IPO Watcher: {n} IPO{'s' if n != 1 else ''} crossed a subscription level"


def _threshold_line(r):
    if r["close_date"]:
        closes = f"closes {r['close_date']}" + (" (final)" if r["is_final"] else "")
    else:
        closes = "closing date not yet announced"
    return (
        f"{r['company_name']} — {', '.join(r['crossed'])} · "
        f"{subscription_figures_text(r)} · {closes}"
    )


def build_subscription_threshold_body(rows):
    lines = []
    for r in rows:
        lines.append(_threshold_line(r))
        link = _watch_link_text_fragment(r)
        if link:
            lines.append(link)
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def build_subscription_threshold_html(rows):
    cards = []
    for r in rows:
        cards.append(f"""
      <div style="border-bottom:1px solid #e5e7eb;padding:16px 0;">
        <div style="font-size:14px;color:#374151;">{html.escape(_threshold_line(r))}</div>
        {_watch_link_html_fragment(r)}
      </div>""")
    n = len(rows)
    subtitle = f"{n} IPO{'s' if n != 1 else ''} crossed a subscription level"
    return _HTML_WRAPPER.format(subtitle=subtitle, cards="".join(cards))


def send_subscription_threshold_alert(to_email, rows, unsubscribe_url=None):
    """One batched email. Same outcome contract as send_alert."""
    if not rows:
        return SENT
    return _send_email(
        to_email,
        build_subscription_threshold_subject(rows),
        build_subscription_threshold_body(rows),
        build_subscription_threshold_html(rows),
        unsubscribe_url,
    )


def build_welcome_subject(owner_name):
    return f"IPO Watcher: {owner_name} added you to IPO alerts"


_WELCOME_POINTS = [
    "new SEBI filings (DRHP, RHP and addenda) as they appear",
    "the day an IPO opens for bidding",
    "alerts when QIB or total subscription crosses a big level (for example 50x or 100x)",
    'a "Watch this IPO" link in each email, for a daily update and the listing-day price on the ones you pick',
]


def build_welcome_body(name, owner_name):
    points = "\n".join(f"- {p}" for p in _WELCOME_POINTS)
    return (
        f"Hi {name},\n\n{owner_name} added you to IPO Watcher. You will get:\n{points}\n\n"
        "These emails may land in spam at first. If they do, please mark them as "
        '"not spam" so the next ones reach your inbox.\n'
    )


def build_welcome_html(name, owner_name):
    items = "".join(f'<li style="margin:4px 0;">{html.escape(p)}</li>' for p in _WELCOME_POINTS)
    return _HTML_WRAPPER.format(
        subtitle="Welcome",
        cards=f"""
      <div style="padding:16px 0;font-size:14px;color:#374151;">
        <p>Hi {html.escape(name)},</p>
        <p>{html.escape(owner_name)} added you to IPO Watcher. You will get:</p>
        <ul>{items}</ul>
        <p>These emails may land in spam at first. If they do, please mark them as "not spam" so the next ones reach your inbox.</p>
      </div>""",
    )


def send_welcome_email(to_email, name, owner_name, unsubscribe_url=None):
    return _send_email(
        to_email,
        build_welcome_subject(owner_name),
        build_welcome_body(name, owner_name),
        build_welcome_html(name, owner_name),
        unsubscribe_url,
    )
