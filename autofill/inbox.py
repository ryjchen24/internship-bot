"""Finds the one email a site sends to confirm a new account.

It searches your Gmail, in your own Chrome, for a message from that company that
arrived after the account was made, and takes only the code or link out of it.
The message is somebody else's text: nothing in it is ever followed as an
instruction, and a link is only opened if it goes to the site being joined."""

import datetime
import re
import time
from urllib.parse import quote, urlparse

from playwright.async_api import BrowserContext, Error as PWError

GMAIL = "https://mail.google.com/mail/"
WAIT = 100  # seconds for the email to arrive
CODE = re.compile(r"(?:code|pin|password)\b\D{0,80}?\b(\d{4,8})\b|\b(\d{4,8})\b\D{0,40}\b(?:code|pin)\b", re.I | re.S)
ACTION = re.compile(r"verif|confirm|activat|validat|complete", re.I)

NEWEST = """() => {
  const rows = [...document.querySelectorAll('tr.zA')].filter(r => r.offsetParent);
  return rows.slice(0, 5).map((r, i) => { r.setAttribute('data-af-mail', i);
    const t = r.querySelector('td.xW span[title]'), who = r.querySelector('span[email]');
    return { i, when: t ? t.title : '', from: who ? who.getAttribute('email') : '' }; });
}"""
MESSAGE = """() => {
  const all = [...document.querySelectorAll('.a3s')].filter(e => e.offsetParent), m = all[all.length - 1];
  return m && { text: m.innerText.slice(0, 6000), links: [...m.querySelectorAll('a[href]')].map(a => [a.innerText.trim().slice(0, 100), a.href]) };
}"""


class NoMail(RuntimeError):
    """Couldn't get the email; the message says why."""


def base_domain(host: str) -> str:
    parts = host.lower().split(":")[0].split(".")
    keep = 3 if len(parts) > 2 and len(parts[-1]) == 2 and parts[-2] in ("co", "com", "ac", "org", "net", "gov") else 2
    return ".".join(parts[-keep:])


def query(site: str, company: str) -> str:
    """A Gmail search for only this company's confirmation email."""
    words = {re.sub(r"[^\w-]", "", w) for w in (site.split(".")[0], base_domain(site.split("/")[0]).split(".")[0])}
    words -= {"", "www", "careers", "jobs", "login", "apply", "account", "accounts", "recruiting"}
    if "myworkday" in site:
        words = words - {"myworkdayjobs", "myworkdaysite"} | {"workday"}
    name = re.sub(r'["{}()\n]', " ", company).strip()
    who = " ".join([f"from:{w}" for w in sorted(words)] + ([f'from:"{name}"', f'subject:"{name}"'] if name else []))
    return f"in:anywhere newer_than:1h {{{who}}} {{verify verification verified confirm code activate}}"


def arrived(title: str) -> float | None:
    """Gmail's "Fri, Dec 25, 2026, 11:42 PM" as a time."""
    text = re.sub(r"\s+", " ", title.replace("\u202f", " ").replace("\u00a0", " ")).strip()
    for form in ("%a, %b %d, %Y, %I:%M %p", "%a, %d %b %Y, %H:%M", "%a, %b %d, %Y, %H:%M"):
        try:
            return datetime.datetime.strptime(text, form).timestamp()
        except ValueError:
            continue
    return None


def find_code(text: str) -> str:
    m = CODE.search(text)
    return next((g for g in m.groups() if g), "") if m else ""


def find_link(links: list, site: str) -> str:
    """The confirm link, if it goes to the site being joined."""
    want = base_domain(site.split("/")[0])
    for text, href in links:
        parts = urlparse(href)
        if parts.scheme == "https" and base_domain(parts.netloc) == want and (ACTION.search(text) or ACTION.search(href)):
            return href
    return ""


async def fetch(context: BrowserContext, email: str, site: str, company: str, since: float, side: set) -> dict:
    """{"code": ..., "link": ...} from the newest matching email since `since`."""
    page = await context.new_page()
    side.add(page)
    try:
        address = f"{GMAIL}?authuser={quote(email)}#search/{quote(query(site, company), safe='')}"
        await page.goto(address, wait_until="domcontentloaded", timeout=45000)
        end = time.monotonic() + WAIT
        while time.monotonic() < end:
            await page.wait_for_timeout(3000)
            if urlparse(page.url).netloc != urlparse(GMAIL).netloc:
                raise NoMail(f"{email} isn't open in this Chrome's Gmail")
            for row in await page.evaluate(NEWEST):
                when = arrived(row["when"])
                if when is None or when < since - 90:  # Gmail's times are whole minutes
                    continue
                await page.locator(f'[data-af-mail="{row["i"]}"]').click(timeout=4000)
                await page.wait_for_timeout(2500)
                message = await page.evaluate(MESSAGE)
                found = {"code": find_code(message["text"]), "link": find_link(message["links"], site)} if message else {}
                if any(found.values()):
                    return found
                await page.go_back()
                break
            refresh = page.locator('div[role=button][aria-label="Refresh"]:visible')
            if await refresh.count():
                await refresh.first.click(timeout=2000)
        raise NoMail("The confirmation email hasn't arrived")
    except PWError as e:
        raise NoMail("Couldn't read the confirmation email") from e
    finally:
        side.discard(page)
        if not page.is_closed():
            await page.close()
