"""Fetch + normalize all listing sources into one shape.

Sources: the two tracker JSONs (SimplifyJobs + vanshb03) plus direct
career-board APIs (Greenhouse/Lever/Ashby) for the companies in
direct_boards.json.

Common internal shape:
    {id, company, title, url, normalized_url, locations, source_repo,
     category, degrees, date_posted}
category/degrees are None for sources that don't provide them.
"""

import json
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import parse_qsl, quote, urlencode, urlparse, urlunparse

import requests

log = logging.getLogger(__name__)

# Populated by fetch_all() so the heartbeat can report a source breakdown.
LAST_STATS: dict = {}

SIMPLIFY_URL = (
    "https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships"
    "/dev/.github/scripts/listings.json"
)
# NOTE: both repos are renamed each year (Summer2026 -> Summer2027 -> ...).
# GitHub redirects old names for a while; if one 404s, check the owner's page.
VANSH_URL = (
    "https://raw.githubusercontent.com/vanshb03/Summer2027-Internships"
    "/dev/.github/scripts/listings.json"
)

SIMPLIFY_NAME = "SimplifyJobs"
VANSH_NAME = "vanshb03"

FETCH_TIMEOUT = 30


# Query params that identify WHICH job a URL points at. Everything else (utm_*,
# ref, source...) is tracking noise and is dropped. Without these, every job on
# e.g. stripe.com/jobs/search?gh_jid=... looks like one single listing.
JOB_ID_PARAMS = {
    "gh_jid", "token", "ashby_jid", "opportunityid", "jobid", "job_id", "job",
    "jobreqid", "reqid", "requisitionid", "pid", "id",
}

_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_GREENHOUSE_PATH = re.compile(r"/jobs/(\d+)")
_UUID_PATH = re.compile(rf"/({_UUID})(?:/|$)", re.IGNORECASE)


def normalize_url(url: str) -> str:
    """Dedup key for a job posting.

    Greenhouse/Ashby/Lever jobs collapse to "<ats>:<job id>" because the same
    job is linked in many shapes (boards.greenhouse.io/x/jobs/1,
    company.com/careers?gh_jid=1, .../embed/job_app?token=1). Anything else is
    the URL minus tracking params, fragment and trailing slash."""
    try:
        parts = urlparse(url.strip())
    except ValueError:
        return url.strip().lower()
    host, path = parts.netloc.lower(), parts.path.rstrip("/")
    ids = {k.lower(): v for k, v in parse_qsl(parts.query) if k.lower() in JOB_ID_PARAMS}

    if ids.get("gh_jid", "").isdigit():
        return f"greenhouse:{ids['gh_jid']}"
    if ids.get("ashby_jid"):
        return f"ashby:{ids['ashby_jid'].lower()}"
    if host.endswith("greenhouse.io"):
        m = _GREENHOUSE_PATH.search(path)
        if m:
            return f"greenhouse:{m.group(1)}"
        if ids.get("token", "").isdigit():
            return f"greenhouse:{ids['token']}"
    if host.endswith("ashbyhq.com") or host.endswith("lever.co"):
        m = _UUID_PATH.search(path)
        if m:
            return f"{'ashby' if 'ashby' in host else 'lever'}:{m.group(1).lower()}"
    return urlunparse((parts.scheme.lower(), host, path, "", urlencode(sorted(ids.items())), ""))


def legacy_normalize_url(url: str) -> str:
    """The pre-December-2026 key (all query params dropped). Only used to
    migrate seen_urls.json so the key change doesn't re-post old alerts."""
    try:
        parts = urlparse(url.strip())
    except ValueError:
        return url.strip().lower()
    return urlunparse(
        (parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), "", "", "")
    )


# vanshb03 wraps every link in this shortener, which hides the real job URL and
# so defeats cross-source dedup until it is unwrapped.
REDIRECT_HOSTS = {"go.vansh.nyc"}


def resolve_redirect(listing: dict) -> dict:
    """Unwrap a tracker short link in place. Reads only the shortener's
    Location header; never visits the destination."""
    if urlparse(listing["url"]).netloc.lower() not in REDIRECT_HOSTS:
        return listing
    try:
        resp = requests.head(listing["url"], allow_redirects=False, timeout=FETCH_TIMEOUT)
        target = resp.headers.get("Location", "")
    except requests.RequestException as exc:
        log.warning("Could not unwrap %s: %s", listing["url"], exc)
        return listing
    if target.startswith(("https://", "http://")):
        listing["url"] = target
        listing["normalized_url"] = normalize_url(target)
    return listing


def _fetch_json(url: str) -> list | None:
    try:
        resp = requests.get(url, timeout=FETCH_TIMEOUT)
        resp.raise_for_status()
        return resp.json()
    except requests.RequestException as exc:
        log.error("Fetch failed for %s: %s", url, exc)
        return None
    except ValueError as exc:
        log.error("Invalid JSON from %s: %s", url, exc)
        return None


def _normalize(raw: dict, source_repo: str) -> dict | None:
    url = raw.get("url") or ""
    if not url:
        return None
    return {
        "id": raw.get("id"),
        "company": raw.get("company_name") or "",
        "title": raw.get("title") or "",
        "url": url,
        "normalized_url": normalize_url(url),
        "locations": raw.get("locations") or [],
        "source_repo": source_repo,
        "category": raw.get("category"),   # None for vansh
        "degrees": raw.get("degrees"),     # None for vansh
        "date_posted": raw.get("date_posted") or raw.get("date_updated"),
    }


def _fetch_source(url: str, source_repo: str) -> list[dict]:
    """Fetch one source; returns [] on any failure so one bad fetch never
    takes down the whole poll."""
    data = _fetch_json(url)
    if data is None:
        return []
    listings = []
    for raw in data:
        if not isinstance(raw, dict):
            continue
        if not raw.get("active", True) or not raw.get("is_visible", True):
            continue
        normalized = _normalize(raw, source_repo)
        if normalized:
            listings.append(normalized)
    LAST_STATS[source_repo] = len(listings)
    log.info("Fetched %d active listings from %s", len(listings), source_repo)
    return listings


def fetch_simplify() -> list[dict]:
    return _fetch_source(SIMPLIFY_URL, SIMPLIFY_NAME)


def fetch_vansh() -> list[dict]:
    return _fetch_source(VANSH_URL, VANSH_NAME)


# ---------------------------------------------------------------------------
# Direct career-board APIs (Greenhouse / Lever / Ashby)
# ---------------------------------------------------------------------------

DIRECT_BOARDS_FILE = os.path.join(os.path.dirname(__file__), "direct_boards.json")

# Career boards list ALL jobs, not just internships — keep intern/co-op only.
# \bintern\b does not match "internal"/"international".
INTERN_TITLE = re.compile(r"\bintern(?:ship)?s?\b|\bco-?op\b", re.IGNORECASE)


def _parse_when(val) -> int | None:
    """ISO-8601 string or epoch-milliseconds -> unix seconds."""
    if not val:
        return None
    try:
        if isinstance(val, (int, float)):
            return int(val / 1000) if val > 1e12 else int(val)
        return int(datetime.fromisoformat(str(val).replace("Z", "+00:00"))
                   .astimezone(timezone.utc).timestamp())
    except (ValueError, OSError):
        return None


def _direct_listing(company, title, url, locations, when, ats, board):
    return {
        "id": None,
        "company": company,
        "title": title or "",
        "url": url,
        "normalized_url": normalize_url(url),
        "locations": [l for l in locations if l],
        "source_repo": f"{ats} (direct)",
        "board": board,
        "category": None,
        "degrees": None,
        "date_posted": _parse_when(when),
    }


BOARD_WORKERS = {"greenhouse": 4, "ashby": 8, "lever": 4}
GREENHOUSE_PAUSE = 0.4  # seconds each worker waits; it 429s above ~8 requests/s


def _get_board_json(url: str):
    """GET with one polite retry when the board API rate-limits us."""
    if "greenhouse.io" in url:
        time.sleep(GREENHOUSE_PAUSE)
    resp = requests.get(url, timeout=FETCH_TIMEOUT)
    if resp.status_code == 429:
        try:
            wait = float(resp.headers.get("Retry-After", 5))
        except ValueError:
            wait = 5.0
        time.sleep(min(wait, 30))
        resp = requests.get(url, timeout=FETCH_TIMEOUT)
    resp.raise_for_status()
    return resp.json()


def ashby_page(path: str) -> dict:
    """The data inside a public jobs.ashbyhq.com page, for the few companies
    (Whatnot) that turn off Ashby's posting API. {} if the page is gone."""
    resp = requests.get(f"https://jobs.ashbyhq.com/{path}", timeout=FETCH_TIMEOUT)
    if resp.status_code == 404:
        return {}
    resp.raise_for_status()
    start = re.search(r"window\.__appData\s*=\s*", resp.text)
    if not start:
        raise ValueError("no data in the Ashby page")
    return json.JSONDecoder().raw_decode(resp.text, start.end())[0]


def _ashby_board(slug: str) -> dict:
    """The posting API's {"jobs": [...]}, or the same read from the board's page."""
    path = quote(slug)
    try:
        return _get_board_json(f"https://api.ashbyhq.com/posting-api/job-board/{path}")
    except requests.HTTPError as exc:
        if exc.response is None or exc.response.status_code != 404:
            raise
        board = ashby_page(path).get("jobBoard")
        if not board:
            raise
    return {"jobs": [{
        "title": j["title"], "jobUrl": f"https://jobs.ashbyhq.com/{path}/{j['id']}",
        "location": j.get("locationName") or "",
        "secondaryLocations": [{"location": s.get("locationName") or ""} for s in j.get("secondaryLocations") or []],
    } for j in board["jobPostings"]]}


def _fetch_board(cfg: dict) -> list[dict] | None:
    """Intern/co-op postings on one board, or None if the board is down."""
    company, ats, slug = cfg["company"], cfg["ats"], cfg["slug"]
    board = f"{ats}/{slug}"
    path = quote(slug)
    out = []
    try:
        if ats == "greenhouse":
            data = _get_board_json(f"https://boards-api.greenhouse.io/v1/boards/{path}/jobs")
            for j in data.get("jobs", []):
                if INTERN_TITLE.search(j.get("title", "")):
                    out.append(_direct_listing(
                        company, j["title"], j["absolute_url"],
                        [(j.get("location") or {}).get("name", "")],
                        j.get("first_published") or j.get("updated_at"), ats, board))
        elif ats == "lever":
            data = _get_board_json(f"https://api.lever.co/v0/postings/{path}?mode=json")
            for p in data:
                if INTERN_TITLE.search(p.get("text", "")):
                    out.append(_direct_listing(
                        company, p["text"], p["hostedUrl"],
                        [(p.get("categories") or {}).get("location", "")],
                        p.get("createdAt"), ats, board))
        elif ats == "ashby":
            data = _ashby_board(slug)
            for j in data.get("jobs", []):
                if INTERN_TITLE.search(j.get("title", "")):
                    locs = [j.get("location", "")] + [
                        s.get("location", "") for s in j.get("secondaryLocations") or []]
                    out.append(_direct_listing(
                        company, j["title"], j.get("jobUrl") or j.get("applyUrl"),
                        locs, j.get("publishedAt"), ats, board))
    except (requests.RequestException, ValueError, KeyError) as exc:
        log.warning("Direct board %s failed: %s", board, exc)
        return None
    if cfg.get("software_titles"):  # generic titles known to be software here
        generic = re.compile(cfg["software_titles"], re.IGNORECASE)
        for l in out:
            if generic.search(l["title"].strip()):
                l["category"] = "Software"
    return [l for l in out if l["url"]]


def load_boards() -> list[dict]:
    """[{company, ats, slug}, ...]; a company may have several boards."""
    try:
        with open(DIRECT_BOARDS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as exc:
        log.error("Could not read %s: %s", DIRECT_BOARDS_FILE, exc)
        return []


def fetch_direct() -> list[dict]:
    """Poll every company career board; one bad board never breaks the rest.
    Returns intern/co-op postings only."""
    boards = load_boards()
    listings: list[dict] = []
    failed: list[dict] = []
    # One small pool per host: each API has its own rate limit, and they don't
    # slow each other down.
    pools = {ats: ThreadPoolExecutor(max_workers=n) for ats, n in BOARD_WORKERS.items()}
    try:
        futures = [(cfg, pools[cfg["ats"]].submit(_fetch_board, cfg)) for cfg in boards]
        for cfg, future in futures:
            found = future.result()
            if found is None:
                failed.append(cfg)
            else:
                listings.extend(found)
    finally:
        for pool in pools.values():
            pool.shutdown()
    LAST_STATS["direct_boards"] = len(boards)
    LAST_STATS["direct_listings"] = len(listings)
    LAST_STATS["failed_boards"] = [b["company"] for b in failed]
    LAST_STATS["failed_slugs"] = [f"{b['ats']}/{b['slug']}" for b in failed]
    log.info("Fetched %d intern postings from %d direct career boards (%d failed)",
             len(listings), len(boards), len(failed))
    return listings


def fetch_all() -> list[dict]:
    """Fetch trackers + direct boards, de-duplicated by normalized URL. When
    the same job appears in several sources, keep the richer (Simplify) entry
    and record every source name in `source_repos`."""
    merged: dict[str, dict] = {}
    for listing in fetch_simplify() + fetch_vansh() + fetch_direct():
        key = listing["normalized_url"]
        if key in merged:
            existing = merged[key]
            if listing["source_repo"] not in existing["source_repos"]:
                existing["source_repos"].append(listing["source_repo"])
            # Prefer Simplify's category/degrees metadata if we saw vansh first.
            if existing["category"] is None and listing["category"] is not None:
                existing["category"] = listing["category"]
                existing["degrees"] = listing["degrees"]
        else:
            listing["source_repos"] = [listing["source_repo"]]
            merged[key] = listing
    return list(merged.values())
