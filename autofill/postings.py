"""Finds a posting's description and its actual application form.

Job systems with a public API are asked directly, using IDs parsed from the
link. Anything else is read off the page itself (see reader.py)."""

import logging
import re
from urllib.parse import parse_qs, quote, unquote, urlparse

import requests

import sources

from . import fetch, reader
from .reader import to_text

log = logging.getLogger(__name__)
SLUG = re.compile(r"^[\w.%-]{1,80}$")


def _json(url: str):
    return fetch.get_json(url)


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


def _smartrecruiters(host, seg, q):
    d = _json(f"https://api.smartrecruiters.com/v1/companies/{quote(seg[0])}/postings/{re.match(r'[0-9a-f]{8}-[0-9a-f-]{27}|[0-9]+', seg[1])[0]}")
    if not d:
        return {"closed": True}
    parts = ((d.get("jobAd") or {}).get("sections") or {}).values()
    place = d.get("location") or {}
    return {"title": d.get("name"), "locations": [place.get("fullLocation") or ", ".join(x for x in (place.get("city"), place.get("region")) if x)],
            "description": "\n\n".join(f"{x.get('title') or ''}\n{to_text(x['text'])}".strip() for x in parts if isinstance(x, dict) and x.get("text"))}


def _workable(host, seg, q):
    at = seg.index("j")
    d = _json(f"https://apply.workable.com/api/v2/accounts/{quote(seg[at - 1])}/jobs/{quote(seg[at + 1])}")
    if not d:
        return {"closed": True}
    places = [", ".join(x for x in (p.get("city"), p.get("region"), p.get("country")) if x) for p in d.get("locations") or []]
    return {"title": d.get("title"), "locations": places,
            "description": "\n\n".join(f"{name}\n{to_text(d[k])}".strip() for k, name in
                                       (("description", ""), ("requirements", "Requirements"), ("benefits", "Benefits")) if d.get(k))}


def _oracle(host, seg, q):
    m = re.search(r"/sites/([\w-]+)/(?:.*/)?(?:job|preview)/([\w-]+)", "/" + "/".join(seg))
    d = _json(f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails?expand=all&onlyData=true"
              f"&finder=ById;Id=%22{m[2]}%22,siteNumber={m[1]}")
    if not (d or {}).get("items"):
        return {"closed": True}
    j = d["items"][0]
    parts = [("", "ExternalDescriptionStr"), ("Responsibilities", "ExternalResponsibilitiesStr"), ("Qualifications", "ExternalQualificationsStr"),
             ("About the company", "CorporateDescriptionStr"), ("About the team", "OrganizationDescriptionStr")]
    return {"title": j.get("Title"), "locations": [j.get("PrimaryLocation") or "", *(x.get("Name") or "" for x in j.get("secondaryLocations") or [])],
            "description": "\n\n".join(f"{name}\n{to_text(j[k])}".strip() for name, k in parts if j.get(k))}


def _bamboohr(host, seg, q):
    d = _json(f"https://{host}/careers/{next((s for s in seg if s.isdigit()), (q.get('id') or [''])[0])}/detail")
    j = ((d or {}).get("result") or {}).get("jobOpening")
    if not j:
        return {"closed": True}
    place = j.get("location") or {}
    return {"title": j.get("jobOpeningName"), "locations": [", ".join(x for x in (place.get("city"), place.get("state")) if x)],
            "description": to_text(j.get("description") or "")}


def _eightfold(host, seg, q):
    jid = next((s for s in seg if s.isdigit()), (q.get("pid") or [""])[0])
    d = _json(f"https://{host}/api/apply/v2/jobs/{int(jid)}")
    return {"title": d.get("posting_name") or d.get("name"), "locations": d.get("locations") or [d.get("location") or ""],
            "description": to_text(d.get("job_description") or "")} if d else {"closed": True}


# Sites whose pages are empty without scripts but whose data is public.
APIS = {"smartrecruiters.com": _smartrecruiters, "workable.com": _workable, "oraclecloud.com": _oracle, "bamboohr.com": _bamboohr, "eightfold.ai": _eightfold}


def details(url: str, company: str = "", title: str = "") -> dict:
    """Best-effort {title, locations, description, closed}, from any site.
    {"render": True} means the page has to be opened in a browser to tell."""
    d = _from_api(url, company)
    if d.get("description"):
        return d
    page = reader.read(url, title)
    if page.get("board"):  # a company page showing a Greenhouse job
        d = _from_api(f"https://boards.greenhouse.io/{page['board']}/jobs/{parse(url).get('job')}", company)
        if d.get("description"):
            return d
    if d.get("closed") and not page.get("description"):
        return {"closed": True}  # some open jobs are missing from the API, so the page had its say
    return {k: v for k, v in d.items() if v and k != "closed"} | page


def _from_api(url: str, company: str) -> dict:
    info, u = parse(url), urlparse(url)
    try:
        for domain, ask in APIS.items():
            if _host_is(u.netloc.lower(), domain):
                return ask(u.netloc.lower(), [s for s in u.path.split("/") if s], parse_qs(u.query))
        if info["ats"] == "greenhouse":
            guess = re.sub(r"[^a-z0-9]", "", (company or "").lower())
            for slug in [info["slug"]] if info["slug"] else [*_board_slug(company), *([guess] if guess else [])]:
                d = _json(f"https://boards-api.greenhouse.io/v1/boards/{quote(slug)}/jobs/{info['job']}")
                if d:
                    return {"title": d.get("title"), "locations": [(d.get("location") or {}).get("name") or ""],
                            "description": to_text(d.get("content") or "")}
            return {"closed": True} if info["slug"] else {}
        if info["ats"] == "ashby":
            d = _json(f"https://api.ashbyhq.com/posting-api/job-board/{quote(unquote(info['slug']))}?includeCompensation=true")
            for j in (d or {}).get("jobs", []):
                if j.get("id", "").lower() == info["job"]:
                    pay = (j.get("compensation") or {}).get("compensationTierSummary")
                    return {"title": j.get("title"),
                            "locations": [j.get("location") or ""] + [s.get("location", "") for s in j.get("secondaryLocations") or []],
                            "description": (j.get("descriptionPlain") or to_text(j.get("descriptionHtml") or "")) + (f"\n\nCompensation\n{pay}" if pay else "")}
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
        if info["ats"] == "workday":
            if _host_is(info["wd_host"], "myworkdayjobs.com"):
                m = re.match(r"^(?:/[a-z]{2}-[a-z]{2})?()/([^/]+)(/job/.+)$", info["wd_path"], re.I)
            else:
                m = re.match(r"^(?:/[a-z]{2}-[a-z]{2})?/recruiting/([^/]+)/([^/]+)(/job/.+)$", info["wd_path"], re.I)
            if m:
                tenant = m.group(1) or info["wd_host"].split(".")[0]
                d = _json(f"https://{info['wd_host']}/wday/cxs/{tenant}/{m.group(2)}{m.group(3)}")
                j = (d or {}).get("jobPostingInfo")
                if j:
                    return {"title": j.get("title"), "locations": [j.get("location") or "", *(j.get("additionalLocations") or [])],
                            "description": to_text(j.get("jobDescription") or ""), "closed": j.get("canApply") is False}
    except (requests.RequestException, ValueError, LookupError, AttributeError, TypeError) as exc:
        log.warning("No details for %s: %s", url, exc)
    return {}
