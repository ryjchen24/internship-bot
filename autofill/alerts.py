"""The Discord channel's alerts, read from the feed the bot publishes."""

import json
import logging
import time

import requests

from . import config
from .store import job_id

log = logging.getLogger("alerts")


def parse(text: str) -> list[dict]:
    """Newest first, in the channel's own order (message ids only go up).
    Skips anything that isn't a usable alert."""
    rows = {}
    for line in text.splitlines():
        try:
            r = json.loads(line)
            url = r["url"]
            if not url.startswith(("https://", "http://")):
                continue
            rows[int(r["msg"])] = {
                "id": job_id(url), "at": int(r["at"]), "company": str(r["company"]), "title": str(r["title"]), "url": url,
                "locations": [str(x) for x in r.get("locations") or []], "star": bool(r.get("star")), "posted": r.get("posted") or 0}
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return [rows[k] for k in sorted(rows, reverse=True)]


class Feed:
    def __init__(self):
        self.rows, self.etag, self.checked, self.synced, self.version = [], None, 0.0, 0.0, 0
        try:
            self.rows = parse(config.ALERTS_FILE.read_text("utf-8"))
            self.synced = config.ALERTS_FILE.stat().st_mtime
        except OSError:
            pass

    def refresh(self) -> None:
        """Blocking; keeps the last good copy when GitHub can't be reached."""
        self.checked = time.time()
        try:
            resp = requests.get(config.FEED_URL, timeout=20, headers={"If-None-Match": self.etag} if self.etag else {})
            if resp.status_code != 304:
                resp.raise_for_status()
                resp.encoding = "utf-8"
                rows = parse(resp.text)
                if not rows:
                    raise ValueError("the feed is empty")
                if rows != self.rows:
                    self.rows, self.version = rows, self.version + 1
                    tmp = config.ALERTS_FILE.with_suffix(".tmp")
                    tmp.write_text(resp.text, "utf-8")
                    tmp.replace(config.ALERTS_FILE)
                self.etag = resp.headers.get("ETag")
            self.synced = self.checked
        except (requests.RequestException, OSError, ValueError) as e:
            log.warning("Couldn't refresh the alert feed: %s", str(e)[:200])
