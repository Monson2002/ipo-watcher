# ipo_watcher/config.py
import os
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

IST = ZoneInfo("Asia/Kolkata")  # all timestamps (logs, DB) are recorded in this timezone


def _env(name, default=""):
    # An unconfigured GitHub Actions secret expands to "", not an absent
    # variable - os.environ.get(name, default) would return "" instead of
    # default in that case, so empty is treated the same as unset here.
    return os.environ.get(name) or default


RESEND_API_KEY = _env("RESEND_API_KEY")
ALERT_FROM = _env("ALERT_FROM", "onboarding@resend.dev")
ALERT_TO = _env("ALERT_TO")

IPO_GURU_API_KEY = _env("IPO_GURU_API_KEY")

DB_PATH = _env("IPO_WATCHER_DB_PATH", "data/ipo_watcher.db")
PDF_DIR = _env("IPO_WATCHER_PDF_DIR", "data/pdfs")
LOG_PATH = _env("IPO_WATCHER_LOG_PATH", "logs/ipo_watcher.log")

# Percentage points, absolute - how much GMP % has to move before
# send_gmp_update_alerts fires a follow-up email. A tunable business
# rule (changed from 5.0 to 3.0 on 2026-12-05), not a secret or a
# deployment path, but still worth an env override so it can be
# re-tuned without a code change.
GMP_MOVEMENT_THRESHOLD = float(_env("GMP_MOVEMENT_THRESHOLD", "3.0"))

# Signs/verifies the one-click watch/unwatch email links; the Cloudflare
# Worker that owns the click must have the identical secret value.
WATCH_LINK_SECRET = _env("WATCH_LINK_SECRET")
# The deployed Worker's base URL - not a secret, just unknown until the
# one-time Cloudflare deploy happens.
WATCH_WORKER_URL = _env("WATCH_WORKER_URL")

# Cloudflare D1 connection settings for ipo_watcher.d1_connection.D1Connection.
# When all three are set, db.connect() talks to D1 over its REST API
# instead of opening a local sqlite3 file - production (GitHub Actions)
# only. Local dev and the test suite never set these, so they always get
# plain sqlite3.
CLOUDFLARE_ACCOUNT_ID = _env("CLOUDFLARE_ACCOUNT_ID")
CLOUDFLARE_D1_DATABASE_ID = _env("CLOUDFLARE_D1_DATABASE_ID")
CLOUDFLARE_API_TOKEN = _env("CLOUDFLARE_API_TOKEN")
