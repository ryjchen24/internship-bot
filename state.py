"""Persistent 'already alerted' state: a JSON list of normalized URLs."""

import json
import logging
import os
import time

import sources

log = logging.getLogger(__name__)

STATE_FILE = os.environ.get("SEEN_URLS_FILE", "seen_urls.json")


def state_exists() -> bool:
    return os.path.exists(STATE_FILE)


def load_seen() -> set[str]:
    if not state_exists():
        return set()
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return set(json.load(f))
    except (OSError, ValueError) as exc:
        log.error("Could not read %s (%s); starting with empty state", STATE_FILE, exc)
        return set()


def save_seen(seen: set[str]) -> None:
    tmp_path = STATE_FILE + ".tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(sorted(seen), f, indent=0)
        os.replace(tmp_path, STATE_FILE)
    except OSError as exc:
        log.error("Could not write %s: %s", STATE_FILE, exc)


# ---------------------------------------------------------------------------
# Rollout bookkeeping, stored as marker strings alongside the URLs
# ---------------------------------------------------------------------------

KEYS_V2 = "__keys_v2__"
# When a career board is added, postings older than this are recorded silently
# instead of all pinging at once; fresher ones still alert.
NEW_BOARD_ALERT_DAYS = 3


def _board_marker(board: str) -> str:
    return f"board:{board}"


def _known_boards() -> set[str]:
    return {_board_marker(f"{b['ats']}/{b['slug']}") for b in sources.load_boards()}


def baseline(listings: list[dict]) -> set[str]:
    """Everything to record on a very first run (no alerts sent)."""
    return {l["normalized_url"] for l in listings} | _known_boards() | {KEYS_V2}


def can_select(seen: set[str]) -> bool:
    """False while the one-time re-key is still due but a tracker failed to
    fetch: re-keying without its listings would re-post them later."""
    return KEYS_V2 in seen or all(
        name in sources.LAST_STATS for name in (sources.SIMPLIFY_NAME, sources.VANSH_NAME))


def prepare(seen: set[str], listings: list[dict]) -> dict:
    """Bring `seen` up to date before selecting new matches. Mutates `seen`.

    1. One time only: re-key the state to the job-id-aware dedup keys, so
       nothing already alerted on is posted again.
    2. For career boards polled for the first time: silently record their
       older postings. Returns {"boards": n, "recorded": [listings]}."""
    if KEYS_V2 not in seen:
        old = set(seen)
        seen.update(sources.normalize_url(u) for u in old)
        for l in listings:
            if sources.legacy_normalize_url(l["url"]) in old:
                seen.add(l["normalized_url"])
        seen.add(KEYS_V2)
        log.info("Migrated state to job-id-aware keys (%d -> %d)", len(old), len(seen))

    new_boards = _known_boards() - seen
    recorded = []
    if new_boards:
        cutoff = time.time() - NEW_BOARD_ALERT_DAYS * 86400
        for l in listings:
            if not l.get("board") or _board_marker(l["board"]) not in new_boards:
                continue
            if l["normalized_url"] in seen or (l.get("date_posted") or 0) > cutoff:
                continue
            seen.add(l["normalized_url"])
            recorded.append(l)
        # A board that is down right now must stay "new" until it answers.
        failed = {_board_marker(b) for b in sources.LAST_STATS.get("failed_slugs", [])}
        seen.update(new_boards - failed)
    return {"boards": len(new_boards), "recorded": recorded}
