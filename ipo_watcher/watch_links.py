import hashlib
import hmac

from . import config


def _build_url(action, company_id):
    if not config.WATCH_LINK_SECRET or not config.WATCH_WORKER_URL:
        return None
    message = f"{action}:{company_id}".encode()
    sig = hmac.new(config.WATCH_LINK_SECRET.encode(), message, hashlib.sha256).hexdigest()[:16]
    return f"{config.WATCH_WORKER_URL.rstrip('/')}/{action}?company_id={company_id}&sig={sig}"


def build_watch_url(company_id):
    return _build_url("watch", company_id)


def build_unwatch_url(company_id):
    return _build_url("unwatch", company_id)
