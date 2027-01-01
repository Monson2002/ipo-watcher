import os

# Runs before any test module imports ipo_watcher.config. load_dotenv() never
# overrides a variable that is already set (even to ""), so blanking these here
# keeps a developer's real .env credentials out of the suite: tests must only
# ever touch throwaway SQLite and mocked email, never production D1 or Brevo.
for _name in ("CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_D1_DATABASE_ID", "CLOUDFLARE_API_TOKEN", "BREVO_API_KEY"):
    os.environ[_name] = ""
