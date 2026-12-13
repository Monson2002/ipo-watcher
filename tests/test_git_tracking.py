import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_database_file_is_gitignored():
    # Flipped on 2026-12-13: the db no longer lives in git at all (see
    # docs/superpowers/specs/2026-12-13-d1-database-migration-design.md) -
    # it moved to Cloudflare D1, so data/ipo_watcher.db (still used for
    # local dev) must now be ignored like every other file under data/.
    result = subprocess.run(
        ["git", "check-ignore", "data/ipo_watcher.db"],
        cwd=REPO_ROOT,
    )
    assert result.returncode == 0, "data/ipo_watcher.db must be gitignored now that D1 is the source of truth"


def test_pdf_directory_is_still_gitignored():
    result = subprocess.run(
        ["git", "check-ignore", "data/pdfs/example.pdf"],
        cwd=REPO_ROOT,
    )
    assert result.returncode == 0, "data/pdfs/ must remain gitignored"
