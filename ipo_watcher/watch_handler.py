import datetime
import logging

from . import config, db, notifier, run as _run

log = logging.getLogger("ipo_watcher.watch_handler")


def main(event_type, company_id, subscriber_id=None):
    conn = db.connect(config.DB_PATH)
    db.init_db(conn)
    try:
        if event_type == "unsubscribe" and subscriber_id is None:
            # Never fall back to the owner: that would unsubscribe them.
            log.warning("Ignoring unsubscribe with no subscriber id")
            return
        if event_type in ("watch-ipo", "unwatch-ipo") and company_id is None:
            log.warning("Ignoring %s with no company id", event_type)
            return
        # No subscriber_id means a legacy 2-part link, which only the owner has.
        sub = db.get_owner(conn) if subscriber_id is None else db.get_subscriber(conn, subscriber_id)
        if event_type == "unsubscribe":
            if sub is not None:
                db.deactivate_subscriber(conn, sub["id"])
            return
        if sub is None or not sub["active"]:
            log.warning("Ignoring %s for unknown or inactive subscriber %s", event_type, subscriber_id)
            return
        if event_type == "watch-ipo":
            today = datetime.datetime.now(config.IST).date().isoformat()
            is_listed = db.get_latest_is_listed(conn, company_id)
            close_date = db.get_latest_close_date(conn, company_id)
            if is_listed or (close_date is not None and close_date < today):
                company_row = conn.execute(
                    "SELECT name FROM companies WHERE id = ?", (company_id,)
                ).fetchone()
                reason = "it's already listed" if is_listed else f"its application window closed on {close_date}"
                outcome = _run.send_watch_rejected(conn, sub, company_row["name"], reason)
                if outcome != notifier.SENT:
                    log.warning("Watch rejection email to subscriber %s not sent (%s)", sub["id"], outcome)
            else:
                db.add_watch(conn, sub["id"], company_id)
        elif event_type == "unwatch-ipo":
            db.remove_watch(conn, sub["id"], company_id)
    finally:
        conn.close()


if __name__ == "__main__":
    import sys

    def _int_arg(i):
        return int(sys.argv[i]) if len(sys.argv) > i and sys.argv[i] else None

    main(sys.argv[1], _int_arg(2), _int_arg(3))
