"""Owner-run CLI: add / remove / list subscribers. Prints emails locally only, never logs them."""
import argparse
import os
import re
import sys

from . import config, db, notifier, watch_links

_EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def _add(conn, name, email):
    if not config.ALERT_TO.strip():
        print("ALERT_TO is not set; refusing to add subscribers", file=sys.stderr)
        return 2
    owner = db.get_owner(conn)
    if owner["name"] == "Owner" and email.strip().lower() != owner["email"]:
        print(
            'Set your name first: python -m ipo_watcher.subscribers add "Your Name" <your ALERT_TO address>',
            file=sys.stderr,
        )
        return 2
    sub_id, outcome = db.add_subscriber(conn, name, email)
    line = f"{outcome} #{sub_id} {email}"
    if outcome != "updated":
        result = notifier.send_welcome_email(
            email.strip().lower(), name, db.get_owner(conn)["name"], watch_links.build_unsubscribe_url(sub_id)
        )
        if result != notifier.SENT:
            line += f" (welcome email failed: {result})"
    print(line)
    return 0


def _remove(conn, email):
    sub = db.get_subscriber_by_email(conn, email)
    if sub is None:
        print("no such subscriber", file=sys.stderr)
        return 1
    owner = db.get_owner(conn)
    db.deactivate_subscriber(conn, sub["id"])
    print(f"removed #{sub['id']}")
    if owner is not None and owner["id"] == sub["id"]:
        print(
            "Warning: that's you (the owner). With nobody active, runs will report failure. "
            'Re-add yourself with: python -m ipo_watcher.subscribers add "Your Name" <your ALERT_TO address>',
            file=sys.stderr,
        )
    return 0


def _list(conn):
    for s in db.list_subscribers(conn):
        print(f"{s['id']}\t{s['name']}\t{s['email']}\t{'active' if s['active'] else 'inactive'}")
    return 0


def main(argv):
    p = argparse.ArgumentParser(prog="ipo_watcher.subscribers")
    p.add_argument("--local", action="store_true", help="use the local SQLite DB (testing only)")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add")
    a.add_argument("name")
    a.add_argument("email")
    r = sub.add_parser("remove")
    r.add_argument("email")
    sub.add_parser("list")
    args = p.parse_args(argv)
    # Validate before touching the DB, so bad input never reaches D1.
    if args.cmd == "add":
        if not _EMAIL_RE.fullmatch(args.email):
            print("invalid email address", file=sys.stderr)
            return 2
        if not args.name.strip():
            print("name must not be blank", file=sys.stderr)
            return 2

    d1_vars = ("CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_D1_DATABASE_ID", "CLOUDFLARE_API_TOKEN")
    if not args.local and not all(getattr(config, v) for v in d1_vars):
        print(f"Refusing to use a local DB: set {', '.join(d1_vars)} (or pass --local for testing)", file=sys.stderr)
        return 2
    os.makedirs(os.path.dirname(config.DB_PATH) or ".", exist_ok=True)
    conn = db.connect(config.DB_PATH)
    try:
        db.init_db(conn)
        if args.cmd == "add":
            return _add(conn, args.name, args.email)
        if args.cmd == "remove":
            return _remove(conn, args.email)
        return _list(conn)
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
