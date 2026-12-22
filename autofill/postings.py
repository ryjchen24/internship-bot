"""Finds a posting's description and its actual application form.

Only talks to the public job-board APIs, using IDs parsed from the link; it
never fetches an arbitrary URL that a link handed us."""

import html
import logging
import re
from html.parser import HTMLParser
from urllib.parse import parse_qs, quote, unquote, urlparse

import requests

import sources

log = logging.getLogger(__name__)
SLUG = re.compile(r"^[\w.%-]{1,80}$")


class _Text(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "tr", "section"}

    def __init__(self):
        super().__init__()
        self.parts, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        if tag in self.BLOCK:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("• ")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def to_text(markup: str) -> str:
    if "&lt;" in markup and "<" not in markup:  # Greenhouse double-escapes
        markup = html.unescape(markup)
    parser = _Text()
    parser.feed(markup or "")
    text = re.sub(r"[ \t\xa0]+", " ", "".join(parser.parts))
    return re.sub(r"\n\s*\n+", "\n\n", re.sub(r" *\n *", "\n", text)).replace("• \n", "• ").strip()


def _json(url: str):
    resp = requests.get(url, timeout=15, headers={"Accept": "application/json"})
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    return resp.json()


def _host_is(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def parse(url: str) -> dict:
    """{ats, apply_url, ...ids} from the link alone."""
    u = urlparse(url)
    host, seg, q = u.netloc.lower(), [s for s in u.path.split("/") if s], parse_qs(u.query)
    key = sources.normalize_url(url)
    if key.startswith("greenhouse:"):
        jid = key.split(":")[1]
        slug = None
        if _host_is(host, "greenhouse.io"):
            slug = (q.get("for") or [None])[0] if seg[:1] == ["embed"] else (seg[0] if seg else None)
        slug = slug if slug and SLUG.match(slug) else None
        return {"ats": "greenhouse", "job": jid, "slug": slug,
                "apply_url": f"https://boards.greenhouse.io/embed/job_app?token={jid}" + (f"&for={slug}" if slug else "")}
    if key.startswith("ashby:") and _host_is(host, "ashbyhq.com") and SLUG.match(seg[0]):
        jid = key.split(":")[1]
        return {"ats": "ashby", "job": jid, "slug": seg[0], "apply_url": f"https://jobs.ashbyhq.com/{seg[0]}/{jid}/application"}
    if key.startswith("lever:") and SLUG.match(seg[0]):
        jid = key.split(":")[1]
        return {"ats": "lever", "job": jid, "slug": seg[0], "apply_url": f"https://{host}/{seg[0]}/{jid}/apply"}
    if _host_is(host, "myworkdayjobs.com") or _host_is(host, "myworkdaysite.com"):
        path = re.sub(r"/apply(/.*)?$", "", u.path.rstrip("/"))
        return {"ats": "workday", "apply_url": f"https://{host}{path}/apply", "wd_host": host, "wd_path": path}
    return {"ats": "other", "apply_url": url}


def company_from(url: str) -> str:
    """Best guess at the company when only a link was given."""
    info, host = parse(url), urlparse(url).netloc.lower().split(":")[0]
    if info.get("slug"):
        for b in sources.load_boards():
            if b["ats"] == info["ats"] and b["slug"].lower() == unquote(info["slug"]).lower():
                return b["company"]
        name = unquote(info["slug"])
    elif info["ats"] == "workday":
        name = host.split(".")[0] if _host_is(host, "myworkdayjobs.com") else ""
    else:
        name = host.split(".")[-2] if host.count(".") else host
    return re.sub(r"[-_.%]+", " ", name).strip().title() or host


def _board_slug(company: str) -> list[str]:
    return [b["slug"] for b in sources.load_boards()
            if b["ats"] == "greenhouse" and b["company"].lower() == (company or "").lower()]


def details(url: str, company: str = "") -> dict:
    """Best-effort {title, locations, description, closed} from public APIs."""
    info = parse(url)
    try:
        if info["ats"] == "greenhouse":
            for slug in [info["slug"]] if info["slug"] else _board_slug(company):
                d = _json(f"https://boards-api.greenhouse.io/v1/boards/{quote(slug)}/jobs/{info['job']}")
                if d:
                    return {"title": d.get("title"), "locations": [(d.get("location") or {}).get("name") or ""],
                            "description": to_text(d.get("content") or "")}
            return {"closed": True} if info["slug"] else {}
        if info["ats"] == "ashby":
            d = _json(f"https://api.ashbyhq.com/posting-api/job-board/{quote(unquote(info['slug']))}")
            for j in (d or {}).get("jobs", []):
                if j.get("id", "").lower() == info["job"]:
                    return {"title": j.get("title"),
                            "locations": [j.get("location") or ""] + [s.get("location", "") for s in j.get("secondaryLocations") or []],
                            "description": j.get("descriptionPlain") or to_text(j.get("descriptionHtml") or "")}
            if d is None:  # this company turned the API off; its public page still works
                j = sources.ashby_page(f"{quote(unquote(info['slug']))}/{info['job']}").get("posting")
                if j:
                    return {"title": j.get("title"), "locations": [j.get("locationName") or "", *(j.get("secondaryLocationNames") or [])],
                            "description": to_text(j.get("descriptionHtml") or "")}
            return {}  # unlisted postings are missing here but can still be open
        if info["ats"] == "lever":
            api = "api.eu.lever.co" if ".eu." in urlparse(url).netloc else "api.lever.co"
            d = _json(f"https://{api}/v0/postings/{quote(info['slug'])}/{info['job']}?mode=json")
            if not d:
                return {"closed": True}
            lists = "\n\n".join(f"{x.get('text', '')}\n{to_text(x.get('content', ''))}" for x in d.get("lists", []))
            return {"title": d.get("text"), "locations": [(d.get("categories") or {}).get("location") or ""],
                    "description": "\n\n".join(x for x in (d.get("descriptionPlain"), lists, d.get("additionalPlain")) if x)}
        if info["ats"] == "workday" and _host_is(info["wd_host"], "myworkdayjobs.com"):
            m = re.match(r"^(?:/[a-z]{2}-[A-Z]{2})?/([^/]+)(/job/.+)$", info["wd_path"])
            if m:
                tenant = info["wd_host"].split(".")[0]
                d = _json(f"https://{info['wd_host']}/wday/cxs/{tenant}/{m.group(1)}{m.group(2)}")
                j = (d or {}).get("jobPostingInfo")
                if j:
                    return {"title": j.get("title"), "locations": [j.get("location") or "", *(j.get("additionalLocations") or [])],
                            "description": to_text(j.get("jobDescription") or ""), "closed": j.get("canApply") is False}
    except (requests.RequestException, ValueError, KeyError, AttributeError) as exc:
        log.warning("No details for %s: %s", url, exc)
    return {}
