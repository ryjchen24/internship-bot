"""Reads a job posting off any web page.

Four ways, best first: the job data sites publish for search engines (JSON-LD,
then microdata), the data a page carries for its own scripts, and the page's
main text. Pages that are empty until their scripts run are opened in a hidden
Chrome that has none of your sign-ins, and read the same four ways."""

import asyncio
import html
import json
import logging
import re
from html.parser import HTMLParser
from urllib.parse import urlparse

import lxml.html
import requests
from playwright.async_api import Error as PWError, async_playwright

from . import config, fetch

log = logging.getLogger("reader")
MIN_TEXT = 350  # characters; less than this is a stub, not a posting
SETTLE = 14  # seconds a page gets to show its posting
IDLE = 60  # seconds before the hidden Chrome quits

CLOSED = re.compile(r"no longer (available|accepting|open|active|posted)|(position|job|role) (has been|is|was) (already )?(filled|closed|removed|expired)|"
                    r"(job|posting|position|requisition)( you.{0,40})? (is|was|could|can)(n.t| ?not) (be )?(found|available|exist)|job not found|"
                    r"page (you.{0,30} )?(doesn.t|does not|no longer) exists?|(this|the) (job|posting|position) is currently unavailable|"
                    r"couldn.t find the (page|job)|can.t view this job|(job|posting|position).{0,40} no longer exists|"
                    r"(intern|co-?op|job|posting|position)\b.{0,60} has expired|(job|posting|position).{0,40} cannot be displayed", re.I)
BOARD = re.compile(r"greenhouse\.io/(?:embed/job_board(?:/js)?\?(?:[\w=]+&(?:amp;)?)*for=|v1/boards/)([\w-]+)")
# A posting talks about several of these. A search page or a cookie notice doesn't.
SIGNS = [re.compile(p, re.I) for p in (
    r"responsibilit|what you.ll (do|be doing|work on)|you will|your role|day[- ]to[- ]day|duties|key tasks",
    r"qualification|requirement|what (we.re|you.ll|you) (looking|need|bring)|must have|who you are|eligib",
    r"degree|bachelor|undergraduate|pursuing|enrolled|university|college|students?\b|gpa",
    r"experience|skills|knowledge of|familiar|proficien|programming",
    r"salary|compensation|pay range|hourly|per hour|benefits|stipend",
    r"about (us|the (role|team|job|position|company|opportunity))|job (description|summary|overview)|position (summary|overview|description)|our team|equal opportunity")]
FILLER = set("a an and at co coop for full in intern interns internship internships job jobs of op or part position program role "
             "student the time to with summer fall spring winter autumn year term months month remote hybrid us usa".split())


class _Text(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section", "article", "dt", "dd"}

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
    if "&lt;" in markup and "<" not in markup:  # some sites double-escape
        markup = html.unescape(markup)
    parser = _Text()
    parser.feed(markup or "")
    text = re.sub(r"[ \t\xa0]+", " ", "".join(parser.parts))
    return re.sub(r"\n\s*\n+", "\n\n", re.sub(r" *\n *", "\n", text)).replace("• \n", "• ").strip()


# ---------------------------------------------------------- is this the job?

def words(title: str) -> set[str]:
    found = re.findall(r"[a-z][a-z+#]*", (title or "").lower())
    return {w for w in found if w not in FILLER and (len(w) > 1 or w in "cr")}


def title_match(title: str, text: str) -> float:
    """How much of the title turns up in the text, from 0 to 1. Endings don't
    count: trackers write "Engineer" where the site says "Engineering"."""
    want = {w[:6] for w in words(title)}
    have = {w[:6] for w in re.findall(r"[a-z][a-z+#]*", (text or "").lower())}
    return len(want & have) / len(want) if want else 1.0


def looks_like_posting(text: str, signs: int = 3) -> bool:
    return len(text) >= MIN_TEXT and sum(bool(s.search(text)) for s in SIGNS) >= signs


# ------------------------------------------------------- the four ways to read

def _walk(data):
    """Every object inside some JSON, outermost first."""
    stack, count = [data], 0
    while stack and count < 200_000:
        item, count = stack.pop(), count + 1
        if isinstance(item, dict):
            yield item
            stack.extend(reversed(list(item.values())))
        elif isinstance(item, list):
            stack.extend(reversed(item))


def _place(spot) -> str:
    address = spot.get("address") if isinstance(spot, dict) else spot
    if isinstance(address, str):
        return address.strip()
    if not isinstance(address, dict):
        return ""
    bits = [address.get(k) for k in ("addressLocality", "addressRegion", "addressCountry")]
    bits = [b.get("name") if isinstance(b, dict) else b for b in bits]
    return ", ".join(b.strip() for b in bits if isinstance(b, str) and b.strip())


def _from_json_ld(tree, title: str) -> dict:
    found = []
    for script in tree.xpath('//script[contains(@type, "ld+json")]'):
        try:
            data = json.loads((script.text_content() or "").strip().rstrip(";"), strict=False)
        except ValueError:
            continue
        for item in _walk(data):
            kind = item.get("@type")
            if "JobPosting" in (kind if isinstance(kind, list) else [kind]):
                found.append(item)
    if not found:
        return {}
    name = lambda j: str(j.get("title") or j.get("name") or "")  # noqa: E731
    job = max(found, key=lambda j: title_match(title, name(j)))
    if len(found) > 1 and title_match(title, name(job)) < 0.5:
        return {}  # a list of other jobs
    parts = [job.get(k) for k in ("description", "responsibilities", "qualifications", "experienceRequirements", "skills")]
    texts = []
    for text in (to_text(p) for p in parts if isinstance(p, str)):
        if text and not any(text in t for t in texts):
            texts.append(text)
    spots = job.get("jobLocation") or []
    return {"via": "json-ld", "title": html.unescape(name(job)).strip(), "locations": [p for p in map(_place, spots if isinstance(spots, list) else [spots]) if p],
            "description": "\n\n".join(texts)}


def _markup(el) -> str:
    return lxml.html.tostring(el, encoding="unicode", with_tail=False)


def _from_microdata(tree) -> dict:
    scopes = tree.xpath('//*[contains(@itemtype, "schema.org/JobPosting")]')
    if len(scopes) != 1:
        return {}
    wanted = {"description", "responsibilities", "qualifications", "skills", "experienceRequirements", "educationRequirements", "incentives"}
    texts = []
    for el in scopes[0].xpath(".//*[@itemprop]"):
        if el.get("itemprop") in wanted and not any(a.get("itemprop") in wanted for a in el.iterancestors()):
            text = to_text(_markup(el)) if el.tag != "meta" else to_text(el.get("content") or "")
            if text and text not in texts:
                texts.append(text)
    return {"via": "microdata", "description": "\n\n".join(texts)}


NAMES = ("title", "jobtitle", "job_title", "name", "postingtitle", "posting_title", "requisitiontitle", "jobname", "text")
PROSE = re.compile(r"desc|content|qualif|responsib|require|summary|overview|body|duties|about|benefit|role|company|html|text", re.I)


def _prose(value) -> list[str]:
    if isinstance(value, str):
        text = to_text(value) if len(value) > 80 and not value.startswith("http") else ""
        return [text] if len(text) > 80 and " " in text else []
    if isinstance(value, dict):
        return [t for v in value.values() for t in _prose(v)]
    if isinstance(value, list) and len(value) < 40:
        return [t for v in value for t in _prose(v)]
    return []


def _script_data(source: str):
    """JSON in a script: all of it, or a big object handed to a variable or function."""
    decoder, source = json.JSONDecoder(strict=False), source.strip()
    if source[:1] in "{[":
        try:
            yield decoder.raw_decode(source)[0]
            return
        except ValueError:
            pass
    end = 0
    for m in re.finditer(r"[=(:]\s*(?=[{\[]\s*[\"{\[])", source):
        if m.end() < end:
            continue  # inside the last one
        try:
            data, end = decoder.raw_decode(source, m.end())
        except (ValueError, RecursionError):
            continue
        if end - m.end() > MIN_TEXT:
            yield data


def _from_scripts(tree, title: str) -> dict:
    if not words(title):
        return {}  # nothing to tell the right job by
    found = {}
    for script in tree.xpath("//script[not(@src)]"):
        source = script.text_content() or ""
        if len(source) < MIN_TEXT or "ld+json" in (script.get("type") or ""):
            continue
        for data in _script_data(source):
            for item in _walk(data):
                name = next((v for k, v in item.items() if k.lower() in NAMES and isinstance(v, str) and 3 < len(v) < 200), "")
                match = title_match(title, name) if name else 0
                if not match:
                    continue
                texts = list(dict.fromkeys(t for k, v in item.items() if PROSE.search(k) for t in _prose(v)))
                text = "\n\n".join(t for t in texts if not any(t != o and t in o for o in texts))
                if looks_like_posting(text):
                    found.setdefault(text, (match, {"via": "scripts", "title": html.unescape(name).strip(), "description": text}))
    match, best = max(found.values(), key=lambda f: f[0], default=(0, {}))
    return best if match >= 0.6 or len(found) == 1 else {}  # a page with one posting is about that one


JUNK = ("script style noscript template svg nav header footer aside button select option input textarea iframe dialog video audio head").split()
JUNK_NAME = re.compile(r"cookie|consent|onetrust|breadcrumb|(similar|related|recommended|recent)[-_]?(jobs?|positions?|openings?)|share[-_]?(job|buttons?|links?)|"
                       r"social[-_]?(share|media|links?)|skip[-_]?(link|nav|to)|site[-_]?(header|footer|nav)|talent[-_]?(network|community)|job[-_]?alerts?", re.I)


def _from_main_text(tree) -> dict:
    """The part of the page with the most writing that isn't links."""
    body = tree.find(".//body")
    if body is None:
        return {}
    for el in list(body.iter()):
        if not isinstance(el.tag, str):
            el.drop_tree() if el.getparent() is not None else None
        elif el.tag in JUNK or el.get("aria-hidden") == "true" or el.get("role") in ("navigation", "banner", "contentinfo", "dialog", "search") or (
                el.tag not in ("body", "main", "article") and JUNK_NAME.search(f"{el.get('id') or ''} {el.get('class') or ''}")
                and len(el.text_content()) < 4000):
            if el is not body and el.getparent() is not None:
                el.drop_tree()

    def weight(el) -> float:
        return len(" ".join(el.text_content().split())) - 1.5 * sum(len(" ".join(a.text_content().split())) for a in el.iter("a"))

    spot, size = body, weight(body)
    while True:
        kids = [(weight(k), i, k) for i, k in enumerate(spot) if isinstance(k.tag, str)]
        top = max(kids, default=None, key=lambda t: t[0])
        if not top or top[0] < 0.75 * size or top[2].tag in ("p", "li", "ul", "span"):
            break
        size, _, spot = top
    return {"description": to_text(_markup(spot))}


def from_html(page: bytes | str, title: str = "", charset: str = "") -> dict:
    """{title, locations, description}, {closed: True}, or {} if there's no posting here."""
    try:
        if isinstance(page, bytes):
            tree = lxml.html.document_fromstring(page, parser=lxml.html.HTMLParser(encoding=charset or _charset(page)))
        else:
            tree = lxml.html.document_fromstring(re.sub(r"^\s*<\?xml[^>]*>", "", page))
    except (lxml.etree.LxmlError, ValueError, LookupError):
        return {}
    ld = _from_json_ld(tree, title)
    if len(ld.get("description", "")) >= MIN_TEXT:
        return ld
    for way in (lambda: _from_microdata(tree), lambda: _from_scripts(tree, title)):
        found = way()
        if looks_like_posting(found.get("description", "")):
            return ld | found
    whole = " ".join(" ".join(tree.xpath("//body//text()[not(ancestor::script or ancestor::style or ancestor::noscript)]")).split())
    heads = " ".join(h.text_content() for h in tree.xpath("//title | //h1 | //h2"))
    board = BOARD.search(_markup(tree))
    text = _from_main_text(tree).get("description", "")
    named = bool(words(title)) and title_match(title, heads) >= 0.8  # the page is headed with this job
    if title_match(title, heads + " " + whole) >= 0.6 and looks_like_posting(text, 2 if named else 3):
        return ld | {"via": "page text", "description": text}
    if CLOSED.search(text[:3000]) or (len(whole) < 1500 and CLOSED.search(whole)):
        return {"closed": True}
    return {"board": board[1]} if board else {}


def _charset(page: bytes) -> str:
    m = re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", page[:4096], re.I)
    return m[1].decode() if m else "utf-8"


def read(url: str, title: str = "") -> dict:
    """What a plain request gets. {"render": True} means only a browser can tell."""
    try:
        status, _, page, charset = fetch.get(url)
    except (requests.RequestException, UnicodeError) as e:
        log.info("Couldn't fetch %s: %s", urlparse(url).netloc, str(e)[:200])
        down = isinstance(e, (fetch.Busy, requests.ConnectTimeout)) or "NewConnection" in repr(e) or "NameResolution" in repr(e)
        return {"why": "busy"} | ({} if down else {"render": True})  # Chrome can't reach a site that's down either
    if status in (404, 410):
        return {"closed": True}
    if status >= 400:
        return {"render": True, "why": "blocked"}
    found = from_html(page, title, charset)
    if found.get("description"):
        return found
    # "No longer available" may be a hidden message the page keeps for later,
    # so what a person would see decides.
    return {k: v for k, v in found.items() if k != "closed"} | {"render": True}


# ------------------------------------------------------------- hidden browser

# Pages can keep text in shadow roots, which outerHTML leaves out.
HTML_NOW = """() => {
  const out = [document.documentElement.outerHTML];
  const walk = root => { for (const e of root.querySelectorAll('*')) if (e.shadowRoot) { out.push(e.shadowRoot.innerHTML); walk(e.shadowRoot); } };
  walk(document);
  return out.join('\\n').slice(0, 6000000);
}"""
SKIP = {"image", "media", "font"}
# Names and addresses that only mean something on this Mac or its network.
PRIVATE = ["localhost", "*.localhost", "*.local", "*.internal", "127.*", "10.*", "192.168.*", "169.254.*", "0.*", "[*]",
           *(f"172.{n}.*" for n in range(16, 32)), *(f"100.{n}.*" for n in range(64, 128))]


class Browser:
    """A Chrome with no window and no sign-ins, started when needed."""

    def __init__(self):
        self.pw = self.chrome = self.quitting = None
        self.lock, self.slots, self.open = asyncio.Lock(), asyncio.Semaphore(3), 0

    async def _start(self):
        async with self.lock:
            if not self.chrome or not self.chrome.is_connected():
                self.pw = self.pw or await async_playwright().start()
                self.chrome = await self.pw.chromium.launch(executable_path=config.CHROME, headless=True, args=[
                    "--host-resolver-rules=" + ", ".join(f"MAP {p} ~NOTFOUND" for p in PRIVATE)])
            return self.chrome

    async def close(self) -> None:
        async with self.lock:
            chrome, pw, self.chrome, self.pw = self.chrome, self.pw, None, None
            if chrome:
                await chrome.close()
            if pw:
                await pw.stop()

    async def _quit_when_idle(self) -> None:
        await asyncio.sleep(IDLE)
        if not self.open:
            self.quitting = None  # past the point where a new page cancels this
            await self.close()

    @staticmethod
    async def _gate(route) -> None:
        """Nothing heavy, and nothing that isn't on the public internet."""
        req = route.request
        url = urlparse(req.url)
        ok = req.resource_type not in SKIP and (url.scheme in ("data", "blob") or (
            url.scheme in ("http", "https") and await asyncio.to_thread(fetch.host_is_public, url.hostname or "")))
        try:
            await (route.continue_() if ok else route.abort())
        except PWError:
            pass  # the page closed first

    async def read(self, url: str, title: str = "") -> dict:
        self.open += 1
        if self.quitting:
            self.quitting.cancel()
            self.quitting = None
        try:
            async with self.slots:
                return await asyncio.wait_for(self._read(url, title), SETTLE + 30)
        except (PWError, TimeoutError, OSError) as e:
            log.info("Hidden Chrome couldn't read %s: %s", urlparse(url).netloc, str(e).split("\n")[0][:200])
            return {"why": "busy"}
        finally:
            self.open -= 1
            if not self.open:
                self.quitting = asyncio.create_task(self._quit_when_idle())

    async def _read(self, url: str, title: str) -> dict:
        chrome = await self._start()
        context = await chrome.new_context(service_workers="block", accept_downloads=False, locale="en-US")
        try:
            await context.route("**/*", self._gate)
            page = await context.new_page()
            resp = await page.goto(url, wait_until="domcontentloaded", timeout=25000)
            where = await resp.server_addr() if resp else None
            if where and not fetch.is_public(where["ipAddress"].strip("[]")):
                return {}  # a redirect led somewhere private
            status, before, same, found = resp.status if resp else 200, "", 0, {}
            for _ in range(SETTLE * 2):
                await asyncio.sleep(0.5)
                found = {}
                for frame in page.frames:
                    try:
                        got = await asyncio.to_thread(from_html, await frame.evaluate(HTML_NOW), title)
                        if got.get("closed") and not CLOSED.search(await frame.evaluate("document.body ? document.body.innerText : ''")):
                            got = {}
                    except PWError:
                        continue  # it moved on to another page
                    if len(got.get("description", "")) > len(found.get("description", "")) or (got.get("closed") and not found):
                        found = got
                now = found.get("description", "")
                same = same + 1 if found and now == before else 0
                if same >= (1 if now else 6):  # it has stopped changing; "not found" can show while a job loads
                    return found
                before = now
            found.pop("board", None)
            return found or ({"closed": True} if status in (404, 410) else {"why": "blocked"} if status >= 400 else {})
        finally:
            await context.close()
