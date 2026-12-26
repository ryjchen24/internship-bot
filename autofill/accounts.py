"""Gets past sign-in pages by itself: signs in, or makes the account.

In order: the password it made for this site before, one Chrome has already
filled in, "Continue with Google", then a new account with its own random
password (kept in your Keychain), confirming the email if the site asks. Each
way is tried once, so an account is never locked by repeated guesses.

It stops for you only at what it can't or shouldn't do: a robot check, Google
asking for your password, a code sent to your phone, or an account you made
yourself whose password it doesn't have."""

import asyncio
import logging
import re
import time
from urllib.parse import urlparse

from playwright.async_api import Error as PWError, Page

from . import filler, inbox, policy, vault

log = logging.getLogger("accounts")

GOOGLE_HOST = "accounts.google.com"
LOGIN = re.compile(r"\b(sign|log)[ -]?(in|on)\b|\blogin\b", re.I)
SIGNUP = re.compile(r"\bcreate (an? |your |my )?(new )?(\w+ )?(account|\w*id|profile)\b|\bsign ?up\b|\bregist(er|ration)\b", re.I)
CODE_ASKED = re.compile(r"verification code|one.?time (pass)?(code|password)|(security|confirmation|access|\d.?digit) code|enter (the|your) code", re.I)
VERIFY = re.compile(r"(verify|confirm|activate) your (e-?mail|account)|check your (e-?mail|inbox)|(sent|emailed) (you )?(an? )?(e-?mail|link|message|verification)|"
                    r"(verification|confirmation|activation) (e-?mail|link)|account .{0,30}(not|n't) (been )?(verified|activated)", re.I)
EXISTS = re.compile(r"already (exist|registered|have an|in use|been (used|registered|taken)|taken|associated)|(account|e-?mail|user) .{0,40}\b(exists|in use|is taken|registered)", re.I)
LOCKED = re.compile(r"\block(ed)?\b|too many (failed |sign.?in |login )?attempts|account .{0,20}(suspended|disabled)", re.I)
RISKY = re.compile(r"\b(gmail|google (drive|calendar|contacts|photos)|see, edit|read, compose|send e-?mail|delete)\b|additional access", re.I)

_ICON = r"((google|g) ?)?(icon|logo)"  # a picture's own name, read out as part of the button's
GOOGLE_NAME = re.compile(rf"^\W*({_ICON}\W*)?((sign|log)[ -]?(in|on|up)|continue|register|apply|join)? ?((with|using|via) )?google(\W*{_ICON})?\W*$", re.I)
SIGNIN_BUTTON = re.compile(r"^\W*((sign|log)[ -]?(in|on)|login|continue|next|submit|proceed)\W*$", re.I)
SIGNUP_BUTTON = re.compile(r"^\W*(create( an?| your| my)?( new)?( \w+)?|register( now)?|sign ?up|join( now)?|continue|next|submit|get started|"
                           r"save (and|&) continue|(agree|accept) (and|&) (continue|join|register|create( an?)? account))\W*$", re.I)
CODE_BUTTON = re.compile(r"^\W*(verify|confirm|continue|next|submit|activate)( (code|e-?mail|account))?\W*$", re.I)
TO_SIGNUP = re.compile(r"^\W*(create( an?| your| my)?( new)?( \w+)?|register( (now|here))?|sign ?up( (now|here))?|new user\W*|don.?t have an account\W.*)\W*$", re.I)
TO_SIGNIN = re.compile(r"^\W*((sign|log)[ -]?(in|on)|login|already (have|registered).{0,60}|(sign|log)[ -]?in (here|instead)|returning user.{0,30})\W*$", re.I)
WITH_EMAIL = re.compile(r"^\W*((sign|log)[ -]?(in|on|up)|continue) (with|using) (e-?mail|username).{0,20}$", re.I)

# One host serves many employers, each with separate accounts.
SHARED_HOST = re.compile(r"(ultipro|ukg|adp|paylocity|dayforcehcm|paycomonline|smartrecruiters|taleo|successfactors)\.\w+$", re.I)
MANY_TENANTS = re.compile(r"(myworkday(jobs|site)|icims|oraclecloud|avature|eightfold|jobvite|taleo|successfactors|phenompeople|brassring|"
                          r"ultipro|ukg|adp|paylocity|dayforcehcm|paycomonline|smartrecruiters|greenhouse|lever|ashbyhq|workable)\.\w+$", re.I)

LOOK = """() => {
  const shown = e => { const r = e.getBoundingClientRect(), c = getComputedStyle(e);
    return r.width > 1 && r.height > 1 && c.visibility !== 'hidden' && c.display !== 'none' && c.opacity !== '0'; };
  const chrome = 'header,nav,footer,[role=search],[role=navigation]';
  const bait = /beecatcher|honeypot/i;
  const real = [...document.querySelectorAll('input,select,textarea')].filter(e => shown(e) && !e.disabled && !e.closest(chrome) &&
    !bait.test((e.dataset.automationId || '') + e.name + e.id + e.className));
  const type = e => (e.type || '').toLowerCase();
  const boxes = real.filter(e => !['password', 'checkbox', 'radio', 'hidden', 'submit', 'button', 'image', 'reset', 'search', 'file'].includes(type(e)));
  const pw = real.filter(e => type(e) === 'password');
  const says = e => [e.getAttribute('aria-label'), e.placeholder, e.name, e.id, e.autocomplete, ...[...(e.labels || [])].map(l => l.innerText)].join(' ');
  const text = s => [...document.querySelectorAll(s)].filter(shown).map(e => (e.innerText || '').trim()).filter(Boolean);
  const wd = id => [...document.querySelectorAll(`[data-automation-id="${id}"]`)].some(shown);
  return { boxes: boxes.length, sig: real.map(e => e.name || e.id || type(e)).join(',').slice(0, 300),
    pw: pw.length, fresh: pw.some(e => /new/.test(e.autocomplete || '')) || wd('createAccountSubmitButton'),
    code: boxes.some(e => e.autocomplete === 'one-time-code') || boxes.length > 0 && boxes.length <= 8 && !pw.length && boxes.every(e => /code|otp|digit|\\bpin\\b/i.test(says(e))),
    chooser: wd('SignInWithEmailButton') || wd('GoogleSignInButton') && !pw.length,
    long: [...document.querySelectorAll('input[type=file]')].length > 0 || real.some(e => e.tagName === 'TEXTAREA') || boxes.length > 8,
    who: boxes.some(e => type(e) === 'email' || /user|e-?mail|log-?in|\\b\\w*id\\b/i.test(says(e))),
    heads: [document.title, ...text('h1,h2')].join(' | ').slice(0, 600),
    errors: text('[role=alert],[data-automation-id=errorMessage],[data-automation-id=errorBanner],[data-automation-id=inputAlert],[class*="error" i]:not(input):not(body):not(html):not(form)').filter(t => t.length < 300).join(' ').replace(/\\s+/g, ' ').slice(0, 500),
    body: (document.body ? document.body.innerText : '').slice(0, 4000), ready: document.readyState === 'complete' };
}"""

ROBOT = """() => [...document.querySelectorAll('iframe')].some(f => { const r = f.getBoundingClientRect(), c = getComputedStyle(f);
  const seen = r.width > 60 && r.height > 40 && r.bottom > 0 && r.top > -500 && c.visibility !== 'hidden' && c.display !== 'none' && c.opacity !== '0';
  return seen && (/recaptcha\\/(api2|enterprise)\\/(anchor|bframe)/.test(f.src) && !/size=invisible/.test(f.src) || /hcaptcha\\.com/.test(f.src) || /challenges\\.cloudflare\\.com|arkoselabs|funcaptcha/.test(f.src)); })"""


class NeedsYou(Exception):
    """Something only you can do. The message says what."""


def site_of(url: str) -> str:
    """What an account belongs to: the host, plus the employer's part of the
    address on systems that serve many employers from one host."""
    parts = urlparse(url)
    host = (parts.hostname or "").lower()
    first = parts.path.strip("/").split("/")[0]
    return f"{host}/{first}" if SHARED_HOST.search(host) and re.fullmatch(r"[\w.-]{2,60}", first) else host


def known_site(site: str, sites: list[str]) -> str | None:
    """The saved account that works here: this site's, or one at the same
    company (login.ibm.com and careers.ibm.com share one)."""
    if site in sites:
        return site
    host = site.split("/")[0]
    if MANY_TENANTS.search(host) or re.fullmatch(r"[\d.]+|localhost", host):
        return None
    return next((s for s in sites if inbox.base_domain(s.split("/")[0]) == inbox.base_domain(host)), None)


class Look(dict):
    __getattr__ = dict.get


async def look(page: Page, workday: bool = False) -> Look:
    """What kind of page this is. kind is "" when it isn't about signing in."""
    if (urlparse(page.url).hostname or "") == GOOGLE_HOST:
        return Look(kind="google", sig="google", errors="", body="", ready=True)
    found = Look(kind="", sig="", errors="", body="", ready=False)
    for frame in filler.frames(page):
        try:
            d = Look(await frame.evaluate(LOOK))
        except PWError:
            continue
        d["frame"] = frame
        path = urlparse(frame.url).path
        if d.chooser:
            kind = "choose"
        elif d.pw and not d.long:
            kind = "signup" if d.pw > 1 or d.fresh else "signin"
        elif d.code and not d.long and CODE_ASKED.search(d.body):
            kind = "code"
        elif workday or d.long:
            kind = "verify" if workday and not d.boxes and VERIFY.search(d.body) and SIGNUP.search(d.body) else ""
        elif d.boxes >= 2 and d.who and SIGNUP.search(d.heads):
            kind = "signup"
        elif d.boxes == 1 and d.who and (LOGIN.search(d.heads) or re.search(r"(log|sign)[-_]?(in|on)\b", path, re.I)):
            kind = "signin"
        elif not d.boxes and VERIFY.search(d.heads + " " + d.body[:1500]) and not re.search(r"\bappl(y|ied|ication)\b", d.heads, re.I):
            kind = "verify"
        else:
            kind = ""
        d["kind"] = kind
        if kind:
            return d
        if frame == page.main_frame:
            found = d
    return found


async def robot_check(page: Page) -> bool:
    for frame in filler.frames(page):
        try:
            if await frame.evaluate(ROBOT):
                return True
        except PWError:
            continue
    return False


class SignIn:
    def __init__(self, page: Page, store, job: dict, profile: dict, *, fill, say, side: set, emails: list[str], own: bool, workday: bool):
        """`fill` answers the questions on the current page; `emails` are the
        Google accounts that may be used, best first."""
        self.page, self.store, self.job, self.p = page, store, job, profile
        self.fill, self.say, self.side, self.emails, self.own, self.workday = fill, say, side, emails, own, workday
        self.start_url, self.began = page.url, time.time()
        self.tried: set[str] = set()
        self.how, self.site, self.why = "", "", ""
        self.exists = self.confirmed = False  # there was an account already; ours is confirmed

    # ------------------------------------------------------------- the loop

    async def run(self) -> None:
        """Returns once past the sign-in. Raises NeedsYou if it can't."""
        for _ in range(24):
            now = await self._settled()
            if not now.kind:
                if self.how:
                    self.store.keep_account(self.site or site_of(self.start_url), self.job["company"], self.p["email"], self.how)
                return
            if now.kind != "google":
                self.site = site_of(now.frame.url)
            try:
                await getattr(self, "_" + now.kind)(now)
            except NeedsYou:
                await self._leave_email()
                raise
        raise NeedsYou("The sign-in kept going in circles. Finish it in the open tab")

    async def _leave_email(self) -> None:
        """Before handing over, at least have the email typed in."""
        try:
            now = await look(self.page, self.workday)
            boxes = await self._boxes(now, False) if now.kind in ("signin", "signup") else []
            if boxes and not await boxes[0].input_value():
                await boxes[0].fill(self.p["email"], timeout=3000)
        except PWError:
            pass

    async def _settled(self, seconds: float = 20) -> Look:
        """Wait for the page to stop changing, then say what it is."""
        end, last, same = time.monotonic() + seconds, None, 0
        while True:
            now = await look(self.page, self.workday)
            key = (now.kind, now.sig, self.page.url)
            same = same + 1 if key == last and now.ready and now.body.strip() + now.kind else 0
            # "Not a sign-in page" is believed only after a longer look.
            if same >= (1 if now.kind else 3) or time.monotonic() > end:
                return now
            last = key
            await self.page.wait_for_timeout(500)

    def _once(self, way: str) -> bool:
        """True the first time only."""
        if way in self.tried:
            return False
        self.tried.add(way)
        return True

    def _give_up(self, now: Look) -> NeedsYou:
        if self.exists:
            text = "You already have an account here, and its password isn\u2019t saved. Sign in once in the open tab and let Chrome save it"
        else:
            text = "Couldn\u2019t get past the sign-in here. Finish it in the open tab"
        said = f" (the site says: {now.errors[:140]})" if now.errors else ""
        return NeedsYou(". ".join(x for x in (self.why, text + said) if x))

    # ------------------------------------------------------------- controls

    async def _click(self, loc) -> None:
        await filler.guard(self.page, False)  # these buttons only ever sign in
        await loc.click(timeout=6000)

    async def _named(self, frame, pattern, after_boxes: bool = False, roles=("button", "link")):
        """The first visible button or link whose whole name fits."""
        for role in roles:
            for el in await frame.get_by_role(role, name=pattern).all():
                try:
                    if await el.is_visible() and await el.evaluate("""(e, after) => {
                            if (e.closest('header,nav,footer,[role=navigation]')) return false;
                            if (!after) return true;
                            const b = [...document.querySelectorAll('input:not([type=hidden]):not([type=checkbox]):not([type=search]),select')]
                              .filter(x => x.offsetParent && !x.closest('header,nav,footer') && !/beecatcher|honeypot/i.test((x.dataset.automationId || '') + x.name));
                            return !b.length || !!(b[b.length - 1].compareDocumentPosition(e) & Node.DOCUMENT_POSITION_FOLLOWING); }""", after_boxes):
                        return el
                except PWError:
                    continue
        return None

    async def _press(self, now: Look, pattern) -> None:
        """Press the form's own button and wait for something to happen."""
        for wd in ("signInSubmitButton", "createAccountSubmitButton"):  # Workday lays a click-catcher over the real one
            real = now.frame.locator(f'[data-automation-id="{wd}"]:visible')
            if await real.count():
                cover = real.first.locator('xpath=../descendant::*[@data-automation-id="click_filter"]')
                button = cover.first if await cover.count() and await cover.first.is_visible() else real.first
                break
        else:
            button = await self._named(now.frame, pattern, after_boxes=True, roles=("button",))
        if button:
            await self._click(button)
        else:
            await filler.guard(self.page, False)
            await self.page.keyboard.press("Enter")
        await self._changed(now)

    async def _changed(self, before: Look, seconds: float = 20) -> None:
        end = time.monotonic() + seconds
        url = self.page.url
        while time.monotonic() < end:
            await self.page.wait_for_timeout(500)
            now = await look(self.page, self.workday)
            if (now.kind, now.sig) != (before.kind, before.sig) or self.page.url != url or (now.errors and now.errors != before.errors):
                break
        await self.page.wait_for_timeout(700)

    async def _boxes(self, now: Look, passwords: bool) -> list:
        kind = "input[type=password]" if passwords else "input:not([type=password]):not([type=checkbox]):not([type=radio]):not([type=hidden]):not([type=submit]):not([type=button]):not([type=search])"
        out = []
        for el in await now.frame.locator(kind).all():
            if await el.is_visible() and await el.is_enabled() and await el.evaluate(
                    "e => !e.closest('header,nav,footer') && !/beecatcher|honeypot/i.test((e.dataset.automationId || '') + e.name + e.id)"):
                out.append(el)
        return out

    @staticmethod
    def _safe(now: Look) -> None:
        """Passwords only go to a secure page."""
        parts = urlparse(now.frame.url)
        if parts.scheme != "https" and parts.hostname not in ("127.0.0.1", "localhost"):
            raise NeedsYou("This sign-in page isn\u2019t secure (no https), so no password was typed")

    def _saved_site(self) -> str | None:
        return known_site(self.site, [a["site"] for a in self.store.accounts() if a["how"] in ("made", "saved", "trying")])

    # -------------------------------------------------------------- signing in

    async def _choose(self, now: Look) -> None:
        """A page of buttons: Google, LinkedIn, email."""
        if not self._saved_site() and await self._google_button(now):
            return
        email = now.frame.locator('[data-automation-id="SignInWithEmailButton"]:visible')
        button = email.first if await email.count() else await self._named(now.frame, WITH_EMAIL)
        if not button or not self._once("choose"):
            raise self._give_up(now)
        await self._click(button)
        await self._changed(now)

    async def _signin(self, now: Look) -> None:
        self._check_stuck(now)
        if VERIFY.search(now.errors):  # the account is made but not confirmed yet
            return await self._verify(now)
        site = self._saved_site()
        mine = await asyncio.to_thread(vault.load, site) if site and "vault" not in self.tried else ""
        if mine:
            if await self._enter(now, mine, "vault"):
                self.how = next((a["how"] for a in self.store.accounts() if a["site"] == site and a["how"] != "trying"), "made")
                self.site = site
            return
        if now.pw and "chrome" not in self.tried:
            # Chrome shows what it saved, but a page can read it only after a click.
            box = (await self._boxes(now, True))[0]
            await box.click(timeout=4000)
            await self.page.wait_for_timeout(400)
            if await box.evaluate("e => e.value.length > 0"):
                self.tried.add("chrome")
                self.say("Signing in with the password Chrome saved")
                for name in (await self._boxes(now, False))[:1]:
                    if not await name.input_value():
                        await name.fill(self.p["email"])
                self.how = "chrome"
                return await self._press(now, SIGNIN_BUTTON)
        if await self._google_button(now):
            return
        if not self.exists and "create" not in self.tried:
            link = now.frame.locator('[data-automation-id="createAccountLink"]:visible')
            link = link.first if await link.count() else await self._named(now.frame, TO_SIGNUP)
            if link and self._once("to_signup"):
                await self._click(link)
                return await self._changed(now)
        shared = await asyncio.to_thread(vault.load, vault.SHARED)
        if shared and await self._enter(now, shared, "saved"):
            self.how = "saved"
            if "saved" in self.tried:
                await self._keep_if_in(shared)
            return
        if not now.pw and self._once("identify"):  # the password may be on the next page
            boxes = await self._boxes(now, False)
            if boxes:
                await boxes[0].fill(self.p["email"])
                return await self._press(now, SIGNIN_BUTTON)
        raise self._give_up(now)

    async def _enter(self, now: Look, password: str, way: str) -> bool:
        """Type the email and password, on one page or two. False if this way
        was already used up."""
        if way in self.tried:
            return False
        self._safe(now)
        self.say("Signing in")
        names = await self._boxes(now, False)
        if names and not (now.pw and await names[0].input_value() == self.p["email"]):
            await names[0].fill(self.p["email"])
        if not now.pw:
            if not names or not self._once(way + " name"):
                return False
            await self._press(now, SIGNIN_BUTTON)  # the password is asked next
            return True
        self.tried |= {way, "chrome"}  # what's in the box from here on is ours, not Chrome's
        await (await self._boxes(now, True))[0].fill(password)
        await self._press(now, SIGNIN_BUTTON)
        return True

    async def _keep_if_in(self, password: str) -> None:
        if not (await self._settled(8)).kind:
            await asyncio.to_thread(vault.save, self.site, password)

    # ------------------------------------------------------ making an account

    async def _signup(self, now: Look) -> None:
        self._check_stuck(now)
        if now.errors and EXISTS.search(now.errors):
            self.exists = True
        # You may have an account already, so look at the sign-in side first.
        if (self.exists or "create" not in self.tried) and "to_signin" not in self.tried:
            link = now.frame.locator('[data-automation-id="signInLink"]:visible')
            link = link.first if await link.count() else await self._named(now.frame, TO_SIGNIN)
            self.tried.add("to_signin")
            if link and "to_signup" not in self.tried:
                await self._click(link)
                return await self._changed(now)
        if self.exists or self.confirmed:
            link = now.frame.locator('[data-automation-id="signInLink"]:visible')
            link = link.first if await link.count() else await self._named(now.frame, TO_SIGNIN)
            if link and self._once("back_to_signin"):
                await self._click(link)
                return await self._changed(now)
            raise self._give_up(now)
        if await self._google_button(now):
            return
        if not self._once("create:" + now.sig) and not self._once("create again:" + now.sig):
            raise self._give_up(now)
        if not self.p["accept_terms"]:
            raise NeedsYou("Making an account means accepting this site\u2019s terms. Turn on \u201cAccept privacy, terms\u201d in Profile, or make it in the open tab")
        self._safe(now)
        self.tried.add("create")
        self.say("Making an account")
        boxes = await self._boxes(now, False)
        if len(boxes) == 1 and not await now.frame.locator("select:visible").count():
            await boxes[0].fill(self.p["email"])
        else:
            await self.fill()
            now = await look(self.page, self.workday)  # answering may have redrawn it
            if now.kind != "signup":
                return
        fields = await self._boxes(now, True)
        if fields:
            word = await asyncio.to_thread(vault.load, self.site) or vault.new_password()
            await asyncio.to_thread(vault.save, self.site, word)  # before it's used, so it can't be lost
            self.store.keep_account(self.site, self.job["company"], self.p["email"], "trying")
            for box in fields:
                await box.fill(word)
            self.how = "made"
        await self._accept(now)
        if await robot_check(self.page):
            raise NeedsYou("The new account is filled in. Do the robot check in the open tab and press the button below it")
        await self._press(now, SIGNUP_BUTTON)
        after = await look(self.page, self.workday)
        if EXISTS.search(after.errors):
            self.exists = True
            if fields and next((a["how"] for a in self.store.accounts() if a["site"] == self.site), "") == "trying":
                self.store.drop_account(self.site)  # so this password opens nothing
                await asyncio.to_thread(vault.delete, self.site)
        else:
            self.tried.discard("vault")  # some sites then ask you to sign in with it

    async def _accept(self, now: Look) -> None:
        """Tick the terms, never the marketing."""
        for box in await now.frame.locator("input[type=checkbox]").all():
            words = await box.evaluate("""e => [...(e.labels || [])].map(l => l.innerText).join(' ') || e.getAttribute('aria-label') ||
                (e.closest('[data-automation-id^=formField],label,div') || e).parentElement.innerText.slice(0, 400)""")
            terms = await box.get_attribute("data-automation-id") == "createAccountCheckbox"
            if (terms or policy.ATTEST.search(words) and not policy.OPT_IN.search(words)) and not await box.is_checked():
                try:
                    await box.check(timeout=2500)
                except PWError:
                    await box.evaluate("e => { if (!e.checked) e.click(); }")

    # ---------------------------------------------------- confirming the email

    async def _mail(self, now: Look) -> dict:
        if not self.own:
            raise NeedsYou("This site emailed you to confirm the account. Do that, then sign in in the open tab")
        if not self.p["read_codes"]:
            raise NeedsYou("This site emailed you to confirm the account. Do that in the open tab (or let the app do it in Profile)")
        self.say("Waiting for the confirmation email")
        try:
            return await inbox.fetch(self.page.context, self.p["email"], self.site, self.job["company"], self.began, self.side)
        except inbox.NoMail as e:
            raise NeedsYou(f"This site wants to confirm your email. {e}. Do it in the open tab") from e

    async def _code(self, now: Look) -> None:
        if not self._once("code") or re.search(r"authenticator|text(ed)? (message|you)|\bsms\b|to your phone", now.body, re.I):
            raise NeedsYou("This site wants a code only you can get. Type it in the open tab")
        code = (await self._mail(now)).get("code")
        boxes = await self._boxes(now, False)
        if not code or not boxes:
            raise NeedsYou("This site emailed you a code. Type it in the open tab")
        if len(boxes) == len(code) > 1:
            for box, digit in zip(boxes, code):
                await box.fill(digit)
        else:
            await boxes[0].fill(code)
        await self._press(now, CODE_BUTTON)

    async def _verify(self, now: Look) -> None:
        if not self._once("verify"):
            raise NeedsYou("This site emailed you a link to confirm the account. Open it, then sign in in the open tab")
        link = (await self._mail(now)).get("link")
        if not link:
            raise NeedsYou("This site emailed you to confirm the account. Do that, then sign in in the open tab")
        tab = await self.page.context.new_page()
        self.side.add(tab)
        try:
            await tab.goto(link, wait_until="domcontentloaded", timeout=45000)
            await tab.wait_for_timeout(5000)
        finally:
            self.side.discard(tab)
            await tab.close()
        self.tried.discard("vault")
        self.confirmed = True
        await self.page.goto(self.start_url, wait_until="domcontentloaded", timeout=45000)

    # ------------------------------------------------------------------ google

    async def _google_button(self, now: Look) -> bool:
        """Press "Continue with Google" if there is one. True if it was pressed."""
        if not self.p["use_google"] or "google" in self.tried:
            return False
        wd = now.frame.locator('[data-automation-id="GoogleSignInButton"]:visible')
        button = wd.first if await wd.count() else await self._named(now.frame, GOOGLE_NAME)
        if not button:
            frame = now.frame.locator('iframe[src*="accounts.google.com/gsi/button"]:visible')
            button = frame.first if await frame.count() else None
        if not button:
            return False
        self.tried.add("google")
        self.say("Signing in with Google")
        popups: list[Page] = []

        def opened(p):
            self.side.add(p)
            popups.append(p)
        self.page.context.on("page", opened)
        try:
            before = self.page.url
            await self._click(button)
            for _ in range(30):
                await self.page.wait_for_timeout(500)
                if popups or self.page.url != before:
                    break
            if popups:
                await self._through_google(popups[0])
                if not popups[0].is_closed():
                    await popups[0].close()
                await self._changed(now)
            elif self.page.url != before:
                await self._google(now)
        finally:
            self.page.context.remove_listener("page", opened)
            self.side.difference_update(popups)
        return True

    async def _google(self, now: Look) -> None:
        """This tab is at Google (or on its way there)."""
        self.tried.add("google")
        if not await self._through_google(self.page):
            await self.page.goto(self.start_url, wait_until="domcontentloaded", timeout=45000)

    async def _through_google(self, page: Page) -> bool:
        """Pick your account and agree to share your name and email. Never
        types a Google password, and never grants anything more."""
        end, seen = time.monotonic() + 45, False
        while time.monotonic() < end:
            if page.is_closed():
                break
            host = urlparse(page.url).hostname or ""
            if host != GOOGLE_HOST:
                if seen or (host and page is not self.page):
                    break
                await page.wait_for_timeout(500)
                if time.monotonic() > end - 30:  # it never went to Google
                    break
                continue
            seen = True
            try:
                text = await page.evaluate("() => document.body ? document.body.innerText : ''")
                if RISKY.search(text):
                    self.why = "Google asked to share more than your name and email, so it was turned down"
                    return False
                if await page.locator("input[type=password]:visible, input[type=email]:visible, #identifierId:visible").count():
                    self.why = "Google wants you to sign in again"
                    return False
                if not await self._pick_google(page):
                    go = page.get_by_role("button", name=re.compile(r"^(continue|confirm)( as .*)?$", re.I))
                    if await go.count() and await go.first.is_visible():
                        await go.first.click(timeout=4000)
                if page is not self.page and not (await look(self.page, self.workday)).kind:
                    break  # signed in, though the popup hasn't closed
            except PWError:
                pass  # moving between pages
            if not page.is_closed():
                try:
                    await page.wait_for_timeout(700)
                except PWError:
                    break
        else:
            self.why = "Google\u2019s sign-in didn\u2019t finish"
            return False
        self.how = "google"
        return True

    async def _pick_google(self, page: Page) -> bool:
        tiles = page.locator("[data-identifier]:visible, [data-email]:visible")
        there = {}
        for tile in await tiles.all():
            who = (await tile.get_attribute("data-identifier") or await tile.get_attribute("data-email") or "").lower()
            there.setdefault(who, tile)
        for email in self.emails:
            if email.lower() in there and "/consent" not in page.url:
                await there[email.lower()].click(timeout=4000)
                return True
        return False

    # -------------------------------------------------------------------------

    def _check_stuck(self, now: Look) -> None:
        if now.errors and LOCKED.search(now.errors):
            raise NeedsYou(f"This site has locked the account: {now.errors[:140]}")


async def set_password(page: Page, store, job: dict, profile: dict) -> bool:
    """For an application that asks for a password to go with it, further down
    the same page. True if every password box is now filled."""
    filled = False
    for frame in filler.frames(page):
        boxes = [b for b in await frame.locator("input[type=password]").all() if await b.is_visible()]
        parts = urlparse(frame.url)
        if not boxes:
            continue
        fresh = len(boxes) > 1 or "new" in (await boxes[0].get_attribute("autocomplete") or "")
        if not fresh or not profile["accept_terms"] or parts.scheme != "https" and parts.hostname not in ("127.0.0.1", "localhost"):
            return False
        if not all([await b.input_value() for b in boxes]):
            site = site_of(frame.url)
            word = await asyncio.to_thread(vault.load, site) or vault.new_password()
            await asyncio.to_thread(vault.save, site, word)
            store.keep_account(site, job["company"], profile["email"], "made")
            for b in boxes:
                await b.fill(word)
        filled = True
    return filled
