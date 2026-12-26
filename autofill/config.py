"""Paths and settings for the local autofill dashboard.

Everything personal (profile, resume, job queue, the signed-in browser
profile) lives in ~/.internship-autofill, NOT in this repo: the repo is public.
"""

import os
from pathlib import Path

HOME = Path(os.environ.get("AUTOFILL_HOME", "~/.internship-autofill")).expanduser()
PORT = int(os.environ.get("AUTOFILL_PORT", "8765"))
MODEL = os.environ.get("AUTOFILL_MODEL", "claude-haiku-5-5")
# Extra hostnames the dashboard may be reached by (e.g. a Tailscale name).
EXTRA_HOSTS = [h.strip().lower() for h in os.environ.get("AUTOFILL_HOSTS", "").split(",") if h.strip()]
CHROME = os.environ.get(
    "AUTOFILL_CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
HEADLESS = os.environ.get("AUTOFILL_HEADLESS") == "1"  # tests only
FAKE_KEYCHAIN = os.environ.get("AUTOFILL_FAKE_KEYCHAIN") == "1"  # tests only

PROFILE_FILE = HOME / "profile.json"
DB_FILE = HOME / "jobs.db"
FILES_DIR = HOME / "files"
CHROME_DIR = HOME / "chrome"
OWN_CHROME_FILE = HOME / "own-chrome.json"
CHROME_DATA = Path("~/Library/Application Support/Google/Chrome").expanduser()
OWN_CHROME_URL = ""  # tests only
ALERTS_FILE = HOME / "alerts.jsonl"
FEED_URL = os.environ.get(
    "AUTOFILL_FEED_URL", "https://raw.githubusercontent.com/ryjchen24/internship-bot/main/alerts.jsonl")
CLAUDE_CHECK = HOME / "claude-check.txt"


def ensure_home() -> None:
    for d in (HOME, FILES_DIR, CHROME_DIR):
        d.mkdir(parents=True, exist_ok=True)
    HOME.chmod(0o700)
