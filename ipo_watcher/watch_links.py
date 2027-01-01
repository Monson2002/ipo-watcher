import hashlib
import hmac

from . import config


def _signed_url(path, message, query):
    if not config.WATCH_LINK_SECRET or not config.WATCH_WORKER_URL:
        return None
    sig = hmac.new(config.WATCH_LINK_SECRET.encode(), message.encode(), hashlib.sha256).hexdigest()[:16]
    return f"{config.WATCH_WORKER_URL.rstrip('/')}/{path}?{query}&sig={sig}"


def _build_url(action, company_id, subscriber_id):
    return _signed_url(
        action,
        f"{action}:{company_id}:{subscriber_id}",
        f"company_id={company_id}&subscriber_id={subscriber_id}",
    )


def build_watch_url(company_id, subscriber_id):
    return _build_url("watch", company_id, subscriber_id)


def build_unwatch_url(company_id, subscriber_id):
    return _build_url("unwatch", company_id, subscriber_id)


def build_unsubscribe_url(subscriber_id):
    return _signed_url("unsubscribe", f"unsubscribe:{subscriber_id}", f"subscriber_id={subscriber_id}")
