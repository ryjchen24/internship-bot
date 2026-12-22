"""The alerts sent to Discord, in order, for the dashboard to show.

alerts.jsonl holds one alert per line, newest last. The dashboard reads it from
GitHub, so its list is the Discord channel's list."""

import json
import logging
import os
import subprocess
import time

log = logging.getLogger(__name__)

FILE = os.environ.get("ALERTS_FILE", "alerts.jsonl")
KEEP = 4000  # about five weeks


def entry(listing: dict, at: int | None = None) -> dict:
    return {
        "at": int(at or time.time()), "company": listing["company"], "title": listing["title"],
        "locations": listing["locations"][:12], "url": listing["url"], "sources": listing["source_repos"],
        "star": bool(listing.get("is_target")), "posted": listing.get("date_posted"),
    }


def record(listing: dict) -> None:
    """Call right after an alert is posted. A problem here never stops alerts."""
    try:
        with open(FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry(listing), ensure_ascii=False, separators=(",", ":")) + "\n")
    except (OSError, TypeError, ValueError) as exc:
        log.error("Could not record alert in %s: %s", FILE, exc)


def publish() -> None:
    """Drop the oldest alerts now and then, and stage the file so the
    workflow's next state commit carries it."""
    try:
        with open(FILE, encoding="utf-8") as f:
            lines = f.readlines()
        if len(lines) > KEEP + 1000:
            with open(FILE + ".tmp", "w", encoding="utf-8") as f:
                f.writelines(lines[-KEEP:])
            os.replace(FILE + ".tmp", FILE)
        if os.environ.get("GITHUB_ACTIONS") == "true":
            subprocess.run(["git", "add", FILE], check=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        log.error("Could not publish %s: %s", FILE, exc)
