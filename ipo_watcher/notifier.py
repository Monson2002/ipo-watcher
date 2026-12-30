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


def _send_email(subject, text_body, html_body):
    text_body = text_body + "\n" + CREDIT_TEXT
    if "</body>" in html_body:
        html_body = html_body.replace("</body>", _CREDIT_DIV + "</body>", 1)
    else:
        html_body += _CREDIT_DIV
    try:
        response = requests.post(
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {config.RESEND_API_KEY}"},
            json={
                "from": config.ALERT_FROM,
                "to": [config.ALERT_TO],
                "subject": subject,
                "text": text_body,
                "html": html_body,
            },
            timeout=30,
        )
        response.raise_for_status()
        return True
    except requests.RequestException as exc:
        response = getattr(exc, "response", None)
        detail = f" - {response.text}" if response is not None else ""
        log.warning("Resend send failed: %s%s", exc, detail)
        return False


def send_alert(rows):
    """Sends one batched email for all rows. Returns True on success, False
    on any send failure — caller decides whether to retry (by not marking
    these filings as notified)."""
    if not rows:
        return True
    return _send_email(
        build_email_subject(rows), build_email_body(rows), build_email_html(rows)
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


def send_application_open_alert(rows):
    """Sends one batched email for all application-window-opens-today
    rows. Same True/False-on-failure contract as send_alert."""
    if not rows:
        return True
    return _send_email(
        build_application_open_subject(rows),
        build_application_open_body(rows),
        build_application_open_html(rows),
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


def send_listing_day_alert(rows):
    if not rows:
        return True
    return _send_email(build_listing_day_subject(rows), build_listing_day_body(rows), build_listing_day_html(rows))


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


def send_watch_digest_email(rows):
    if not rows:
        return True
    return _send_email(build_watch_digest_subject(rows), build_watch_digest_body(rows), build_watch_digest_html(rows))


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


def send_watch_rejected_email(company_name, reason):
    return _send_email(
        build_watch_rejected_subject(company_name),
        build_watch_rejected_body(company_name, reason),
        build_watch_rejected_html(company_name, reason),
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


def send_subscription_threshold_alert(rows):
    """One batched email. Same True/False-on-failure contract as send_alert."""
    if not rows:
        return True
    return _send_email(
        build_subscription_threshold_subject(rows),
        build_subscription_threshold_body(rows),
        build_subscription_threshold_html(rows),
    )
