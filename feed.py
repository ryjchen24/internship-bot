"""The alerts in the Discord channel, in order, for the dashboard to show.

alerts.jsonl holds one alert per line, newest last, and nothing is ever dropped.
It is read back from the channel itself, so it can't differ from what Discord
shows: an alert missed by one check is picked up by the next."""

import json
import logging
import os
import re
import subprocess
import time
from datetime import datetime

import requests

log = logging.getLogger(__name__)

FILE = os.environ.get("ALERTS_FILE", "alerts.jsonl")
API = "https://discord.com/api/v10"
HEADER = re.compile(r"^(⭐)?🚨 \*\*(.+?)\*\* — (.*)$", re.M)


def parse(message: dict, places: dict | None = None) -> dict | None:
    """The alert in a Discord message (see bot.format_message), or None.
    `places` maps a link to its full location list, which Discord shortens."""
    text = message["content"]
    head, link = HEADER.search(text), re.search(r"^🔗 (\S+)", text, re.M)
    if not (head and link and message["author"].get("bot")):
        return None
    where, srcs = re.search(r"^📍 (.+)$", text, re.M), re.search(r"^📦 Source: (.+)$", text, re.M)
    posted = re.search(r"^🕐 Posted <t:(\d+)", text, re.M)
    return {
        "msg": message["id"], "at": int(datetime.fromisoformat(message["timestamp"]).timestamp()),
        "company": head[2], "title": head[3],
        "locations": (places or {}).get(link[1]) or ([where[1]] if where else []),
        "url": link[1], "sources": srcs[1].split(", ") if srcs else [],
        "star": bool(head[1]), "posted": int(posted[1]) if posted else None,
    }


def load() -> dict[int, dict]:
    """Saved alerts by message id. Lines without one didn't come from the channel."""
    rows = {}
    try:
        with open(FILE, encoding="utf-8") as f:
            for line in f:
                try:
                    row = json.loads(line)
                    rows[int(row["msg"])] = row
                except (ValueError, KeyError, TypeError):
                    continue
    except FileNotFoundError:
        pass
    return rows


def save(rows: dict[int, dict]) -> None:
    text = "".join(json.dumps(rows[k], ensure_ascii=False, separators=(",", ":")) + "\n" for k in sorted(rows))
    with open(FILE + ".tmp", "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(FILE + ".tmp", FILE)


def messages_after(token: str, channel_id: str, after: int):
    """Channel messages newer than `after`, a page at a time."""
    while True:
        resp = requests.get(f"{API}/channels/{channel_id}/messages", timeout=30,
                            headers={"Authorization": f"Bot {token}"}, params={"limit": 100, "after": after})
        if resp.status_code == 429:
            time.sleep(float(resp.json().get("retry_after", 2)) + 0.5)
            continue
        resp.raise_for_status()
        page = resp.json()
        yield from page
        if len(page) < 100:
            return
        after = max(int(m["id"]) for m in page)


def sync(token: str, channel_id: str, listings: list[dict]) -> None:
    """Add the channel's new alerts to the file, and stage it so the workflow's
    next state commit carries it. A problem here never stops alerts."""
    try:
        rows = load()
        places = {l["url"]: l["locations"][:12] for l in listings}
        for message in messages_after(token, channel_id, max(rows, default=0)):
            if row := parse(message, places):
                rows[int(row["msg"])] = row
        save(rows)
        if os.environ.get("GITHUB_ACTIONS") == "true":
            subprocess.run(["git", "add", FILE], check=True, timeout=30)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        # requests' own errors are OSErrors
        log.error("Could not update %s from Discord: %s", FILE, exc)
