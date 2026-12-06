import datetime

from . import config, db, run as _run


def main(event_type, company_id):
    conn = db.connect(config.DB_PATH)
    db.init_db(conn)
    try:
        if event_type == "watch-ipo":
            today = datetime.datetime.now(config.IST).date().isoformat()
            is_listed = db.get_latest_is_listed(conn, company_id)
            close_date = db.get_latest_close_date(conn, company_id)
            if is_listed or (close_date is not None and close_date < today):
                company_row = conn.execute(
                    "SELECT name FROM companies WHERE id = ?", (company_id,)
                ).fetchone()
                reason = "it's already listed" if is_listed else f"its application window closed on {close_date}"
                _run.send_watch_rejected(company_row["name"], reason)
            else:
                db.add_watch(conn, company_id)
        elif event_type == "unwatch-ipo":
            db.remove_watch(conn, company_id)
    finally:
        conn.close()


if __name__ == "__main__":
    import sys
    main(sys.argv[1], int(sys.argv[2]))
