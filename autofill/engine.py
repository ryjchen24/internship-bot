"""Runs applications in Chrome and stops before Submit.

Forms open in your own Chrome once it's connected on the Profile page (see
own_chrome.py), and otherwise in a separate Chrome window."""

import asyncio
import logging
import re
import subprocess
import time

import requests
from playwright.async_api import Browser, Error as PWError, Page, async_playwright

from . import answers, config, filler, letter, own_chrome, policy, postings, profile as profile_mod
from .store import Store

log = logging.getLogger("engine")

CLOSED = re.compile(r"no longer (available|accepting|open|active)|position has been filled|job (posting )?(is|has been) (closed|removed)|"
                    r"page (you.re looking for )?(doesn.t|does not) exist|job not found", re.I)
NEXT_BUTTON = ('[data-automation-id="pageFooterNextButton"], [data-automation-id="bottom-navigation-next-button"], '
               '[data-automation-id="continueButton"]')
WD_LOGIN = '[data-automation-id="signInSubmitButton"], [data-automation-id="createAccountSubmitButton"], input[type="password"]'
WD_STEP = '[data-automation-id="progressBarActiveStep"]'
WD_ERROR = '[data-automation-id="errorBanner"], [data-automation-id="errorMessage"], [data-automation-id="inputAlert"]'
SUBMITTED = re.compile(r"(application|submission) (has been |was |is )?(successfully )?(submitted|received)|successfully (submitted|applied)|"
                       r"thank(s| you)( so much| very much)? for (applying|submitting|your (application|submission))", re.I)
WD_UPLOADED = '[data-automation-id="file-upload-successful"]'
WD_FILE = WD_UPLOADED + ', [data-automation-id="file-upload-item"], [data-automation-id="file-upload-item-name"], [data-automation-id="delete-file"]'
CARRY_WAIT = 10  # seconds for Workday to show the resume it read at the start
OUT_OF_REACH = ("The autofill app lost touch with this form's tab. If it's still open in Chrome, finish it there and press "
                "\u201cI submitted it\u201d. If not, press Fill again")
UPLOAD_WAIT = 40  # seconds
# Buttons that only move to the next page of a form. Anything else is yours to press.
NEXT = re.compile(r"^\W*(next|next (step|page|section)|continue|continue to (the )?next (step|page|section)|save (and|&) (continue|next)|"
                  r"proceed to (the )?next (step|page|section))\W*$", re.I)
# ...unless the page says that pressing it sends the application.
NEXT_SENDS = re.compile(r"\b(click|press|select|choos|hit|continu|proceed)\w*\b[^.?!\n]{0,80}\b(submit(s|ting)?|send(s|ing)?)\b[^.?!\n]{0,40}\bapplication", re.I)
LOGIN_WAIT = 30 * 60  # seconds
RESUME_PARSE_MS = 3500  # many sites read the resume and pre-fill other boxes


# Is this button below the first question, and not part of a slideshow or calendar?
AFTER_QUESTIONS = """e => {
  const q = document.querySelector('[data-af]');
  return !!q && !!(q.compareDocumentPosition(e) & Node.DOCUMENT_POSITION_FOLLOWING) &&
    !e.closest('[class*="cookie" i],[id*="cookie" i],[class*="carousel" i],[class*="slick" i],[class*="swiper" i],[class*="calendar" i],[class*="datepicker" i]');
}"""


class Stop(Exception):
    """Ends a run with a status the dashboard shows."""

    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def _bring_forward(marker: str | None) -> None:
    """Activate a Chrome by process, since two copies share one name: the one
    started with `marker`, or else your everyday one."""
    ps = subprocess.run(["/bin/ps", "-axo", "pid=,command="], capture_output=True, text=True, timeout=10).stdout
    for line in ps.splitlines():
        pid, _, command = line.strip().partition(" ")
        if command.startswith(config.CHROME) and "--type=" not in command and (
                marker in command if marker else "--user-data-dir=" not in command):
            script = ("ObjC.import('AppKit'); function run(argv){"
                      "$.NSRunningApplication.runningApplicationWithProcessIdentifier(parseInt(argv[0])).activateWithOptions(3);}")
            subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", script, pid], capture_output=True, timeout=10)
            return


class Engine:
    def __init__(self, store: Store):
        self.store = store
        self.browser: Browser | None = None
        self.pw = None
        self.pages: dict[str, Page] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self.locks: dict[str, asyncio.Lock] = {}
        self.slots = asyncio.Semaphore(2)
        self.launch_lock = asyncio.Lock()
        # Anything mid-run when the app last stopped can simply be retried.
        for job in store.list():
            if job["status"] in ("queued", "filling", "login"):
                store.set(job["id"], status="error", message="Interrupted by a restart. Press Fill again")
        if own_chrome.load():
            self._lose_tabs(job["id"] for job in store.list())

    # ---------------------------------------------------------------- browser

    async def connect(self) -> Browser:
        """Attach to Chrome, starting it if needed. It runs on its own, so
        filled-in tabs survive this app restarting."""
        async with self.launch_lock:
            if self.browser and self.browser.is_connected():
                return self.browser
            self._forget_pages()
            self.pw = self.pw or await async_playwright().start()
            if settings := own_chrome.load():
                return await self._connect_own(settings)
            port_file = config.CHROME_DIR / "DevToolsActivePort"
            for attempt in range(2):
                port = await asyncio.to_thread(self._running_port, port_file)
                if port:
                    try:
                        self.browser = await self.pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=15000)
                        await self._readopt()
                        return self.browser
                    except PWError as e:
                        # Chrome is up, so keep its address: starting it again
                        # would only hand over to the one already running.
                        log.warning("Couldn't attach to Chrome: %s", str(e)[:300])
                        raise Stop("error", "Couldn't connect to the autofill Chrome. Quit it (Cmd+Q) and try again") from e
                port_file.unlink(missing_ok=True)
                if attempt:
                    break
                args = [config.CHROME, f"--user-data-dir={config.CHROME_DIR}", "--remote-debugging-port=0",
                        "--no-first-run", "--no-default-browser-check",
                        "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
                        "--disable-backgrounding-occluded-windows"]
                if config.HEADLESS:
                    args.append("--headless=new")
                subprocess.Popen(args + ["about:blank"], start_new_session=True,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                for _ in range(75):
                    await asyncio.sleep(0.2)
                    if port_file.exists() and port_file.read_text().strip():
                        break
            raise Stop("error", "Couldn't open the autofill Chrome. If it's already running, quit it (Cmd+Q) and try again")

    async def _connect_own(self, settings: dict) -> Browser:
        try:
            self.browser = await self.pw.chromium.connect_over_cdp(**own_chrome.connection(settings))
        except PWError as e:
            text = str(e).split("\n")[0].replace(settings["token"], "[token]")
            log.warning("Couldn't connect to your Chrome: %s", text[:300])
            raise Stop("error", "Couldn't connect to your Chrome. Check that the Playwright Extension is on, "
                                "then paste its token again on the Profile page") from None
        return self.browser

    def _lose_tabs(self, jids) -> None:
        for jid in jids:
            job = self.store.get(jid)
            if job and job["status"] in ("ready", "needs_you"):
                self.store.set(jid, message=OUT_OF_REACH)

    def _forget_pages(self) -> None:
        """Tabs in your own Chrome can't be found again on a new connection."""
        if own_chrome.load():
            self._lose_tabs(self.pages)
        self.pages.clear()

    async def disconnect(self) -> None:
        """Let go of Chrome. Its tabs stay open."""
        async with self.launch_lock:
            browser, self.browser = self.browser, None
            self._forget_pages()
            if browser and browser.is_connected():
                await browser.close()

    async def try_own(self) -> None:
        """Prove your Chrome can be reached. Raises Stop if it can't."""
        await self.disconnect()
        await self.connect()
        await self._drop_blank_tabs()
        await self._release()

    def _spare_tabs(self) -> list[Page]:
        """Blank tabs that come with a new connection to your Chrome."""
        used = list(self.pages.values())
        return [p for p in self.browser.contexts[0].pages if p.url == "about:blank" and p not in used]

    async def _drop_blank_tabs(self) -> None:
        for page in self._spare_tabs():
            try:
                await page.close()
            except PWError:
                pass  # already gone

    async def _release(self) -> None:
        """Disconnect from your Chrome when no form is waiting in it, which also
        takes down its "started debugging this browser" bar."""
        if not own_chrome.load() or not self.browser or any(self.busy(j) for j in self.tasks) or self.launch_lock.locked():
            return
        for jid, page in list(self.pages.items()):
            job = self.store.get(jid)
            if page.is_closed() or not job or job["status"] == "submitted":
                del self.pages[jid]
        if not self.pages:
            await self.disconnect()

    def tab_open(self, jid: str) -> bool:
        page = self.pages.get(jid)
        return bool(page and not page.is_closed())

    @staticmethod
    def _running_port(port_file) -> int | None:
        """The debugging port of the autofill Chrome, or None if it isn't
        running. Closing the last window on a Mac leaves Chrome running with
        nothing to attach to, so give it a window again."""
        try:
            port, path = port_file.read_text().split()[:2]
            base = f"http://127.0.0.1:{int(port)}/json"
            if not requests.get(f"{base}/version", timeout=5).json()["webSocketDebuggerUrl"].endswith(path):
                return None  # something else has that port now
            if not any(t.get("type") == "page" for t in requests.get(f"{base}/list", timeout=5).json()):
                requests.put(f"{base}/new?about:blank", timeout=10)
            return int(port)
        except (OSError, ValueError, KeyError):  # requests' errors are OSErrors
            return None

    @staticmethod
    async def _target(page: Page) -> str:
        cdp = await page.context.new_cdp_session(page)
        try:
            return (await cdp.send("Target.getTargetInfo"))["targetInfo"]["targetId"]
        finally:
            await cdp.detach()

    async def _readopt(self) -> None:
        """Match open tabs back to their jobs after a restart."""
        tabs = {}
        for ctx in self.browser.contexts:
            for page in ctx.pages:
                try:
                    tabs[await self._target(page)] = page
                except PWError:
                    continue
        for job in self.store.list():
            if job.get("target") in tabs:
                self.pages[job["id"]] = tabs[job["target"]]

    async def page_for(self, jid: str) -> Page | None:
        own = own_chrome.load()
        if own and not self.tab_open(jid):
            return None  # don't open anything in your Chrome just to look
        try:
            await self.connect()
        except Stop:
            if own:
                raise
            return None
        page = self.pages.get(jid)
        if page and not page.is_closed():
            return page
        if own:
            await self._drop_blank_tabs()
        return None

    async def _new_page(self, jid: str) -> Page:
        own = own_chrome.load()
        for attempt in range(2):
            browser = await self.connect()
            try:
                spare = self._spare_tabs() if own else []
                page = spare[0] if spare else await browser.contexts[0].new_page()
                break
            except PWError:
                # That account's last window was closed. Connecting again opens one.
                if not own or attempt or any(self.busy(j) for j in self.tasks if j != jid):
                    raise
                await self.disconnect()
        self.pages[jid] = page
        if not own:
            self.store.set(jid, target=await self._target(page))
        return page

    async def show(self, jid: str) -> bool:
        """Bring this job's tab to the front."""
        page = await self.page_for(jid)
        if not page:
            return False
        await page.bring_to_front()
        await self._activate()
        return True

    async def show_browser(self) -> None:
        browser = await self.connect()
        pages = browser.contexts[0].pages
        await (pages[-1] if pages else await browser.contexts[0].new_page()).bring_to_front()
        await self._activate()

    @staticmethod
    async def _activate() -> None:
        """Make the right Chrome the frontmost app."""
        if not config.HEADLESS:
            await asyncio.to_thread(_bring_forward, f"--user-data-dir={config.CHROME_DIR}" if not own_chrome.load() else None)

    async def close(self, jid: str) -> None:
        page = self.pages.pop(jid, None)
        if page and not page.is_closed():
            await page.close()

    async def notice_submitted(self) -> list[str]:
        """Jobs you have just submitted yourself: the form is gone from their
        tab and the site is thanking you for applying."""
        done = []
        await self._release()
        for jid, page in list(self.pages.items()):
            job = self.store.get(jid)
            if not job or job["status"] not in ("ready", "needs_you") or self.busy(jid) or page.is_closed():
                continue
            try:
                if any([await f.locator("[data-af]").count() for f in filler.frames(page)]):
                    continue
                if SUBMITTED.search(await self._body(page)):
                    self.store.set(jid, status="submitted", message="", applied=time.time())
                    done.append(jid)
            except PWError:
                continue  # mid-navigation; look again next time
        return done

    # ------------------------------------------------------------------- runs

    def busy(self, jid: str) -> bool:
        return jid in self.tasks and not self.tasks[jid].done()

    def start(self, jid: str, resume: bool = False) -> None:
        """Begin filling (or, with resume, carry on in the open tab)."""
        if self.busy(jid):
            return
        self.store.set(jid, status="queued", message="Waiting to start")
        self.tasks[jid] = asyncio.create_task(self._run(jid, resume))

    def cancel(self, jid: str) -> None:
        if self.busy(jid):
            self.tasks[jid].cancel()

    async def _run(self, jid: str, resume: bool) -> None:
        async with self.slots:
            page = None
            try:
                missing = profile_mod.missing_basics(profile_mod.load())
                if missing:
                    raise Stop("error", f"Add your {', '.join(missing)} in Profile first, then press Fill again")
                job = self.store.get(jid)
                self.store.set(jid, status="filling", message="Opening the application")
                page = await self.page_for(jid) if resume or own_chrome.load() else None
                if resume and not page:
                    raise Stop("error", "That tab was closed. Press Fill again")
                if not resume:
                    await self.close(jid)
                    page = await self._new_page(jid)
                    self.store.set(jid, fields=[], cost=0)
                    info = postings.parse(job["url"])
                    await page.goto(info["apply_url"], wait_until="domcontentloaded", timeout=45000)
                if postings.parse(page.url)["ats"] == "workday" or await self._is_workday(page):
                    await self._workday(jid, page)
                else:
                    await self._single(jid, page)
            except Stop as s:
                self.store.set(jid, status=s.status, message=s.message)
                if s.status in ("needs_you", "ready"):
                    self._notify(jid, s.message)
            except asyncio.CancelledError:
                raise
            except (PWError, OSError) as e:
                log.exception("Run failed for %s", jid)
                self.store.set(jid, status="error", message="The page didn't cooperate: " + str(e).split("\n")[0][:160])
            except Exception:
                log.exception("Run failed for %s", jid)
                self.store.set(jid, status="error", message="Something broke while filling. Details are in the log")
            finally:
                if page and not page.is_closed():
                    await filler.guard(page, False)  # hand the form over to you

    def _notify(self, jid: str, message: str) -> None:
        if config.HEADLESS:
            return
        job = self.store.get(jid)
        script = "on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run"
        subprocess.Popen(["/usr/bin/osascript", "-e", script, f"{job['company']}: {job['title']}"[:120], message[:200]],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    async def _body(self, page: Page) -> str:
        parts = []
        for f in filler.frames(page):
            try:
                parts.append(await f.evaluate("() => document.body ? document.body.innerText.slice(0, 40000) : ''"))
            except PWError:
                continue
        return "\n".join(parts)

    async def _wait_for_form(self, page: Page, seconds: float = 12) -> list[dict]:
        """Wait until the number of questions stops changing."""
        last, end = -1, time.monotonic() + seconds
        fields: list[dict] = []
        while time.monotonic() < end:
            fields = await filler.extract(page)
            if fields and len(fields) == last:
                return fields
            last = len(fields)
            await page.wait_for_timeout(700)
        return fields

    # ------------------------------------------------------- one page of form

    async def _fill_page(self, jid: str, page: Page, section: str = "") -> list[dict]:
        """Answer everything on the current page. Returns its field records."""
        await filler.guard(page, True)
        job = self.store.get(jid)
        saved = job.get("edits") or {}
        old = [f for f in job.get("fields") or [] if f.get("section", "") != section]
        records: dict[str, dict] = {}
        boxes: set[str] | None = None  # upload boxes seen when the resume went in

        workday = await self._is_workday(page)
        for _ in range(3):  # answering can reveal follow-up questions
            fields = await filler.extract(page)
            if workday:  # its resume box is only labelled "Upload a file"
                for f in fields:
                    if f["kind"] == "file" and policy.classify(f)[0] == "file":
                        f["name"] += " resume"
            resumes = [f for f in fields if policy.classify(f)[0] == "resume"]
            if resumes and boxes is None:
                # First, because many sites parse it and pre-fill other boxes.
                boxes = {f["name"] for f in resumes}
                records |= await (self._resume_workday if workday else self._resume)(jid, page, resumes, old)
                fields = await filler.extract(page)
            # Once a file is in, its box often comes back empty or renamed
            # ("Replace file"). Filling that would attach a second copy.
            fields = [f for f in fields if not (f["kind"] == "file" and boxes and (f["name"] in boxes or f["name"] + " resume" in boxes))]
            fresh = [f for f in fields if f["uid"] not in records]
            if not fresh:
                break
            self.store.set(jid, message=f"Reading {len(fresh)} questions")
            for f in fresh:
                if f["kind"] in ("combobox", "listbox") and not f["value"]:
                    f["options"] = await filler.read_options(page, f)
            await filler.extract(page)
            decided, cost = await answers.decide(fresh, job, self.store.answers(), saved, await self._body(page))
            self.store.set(jid, message=f"Filling {len(fresh)} questions", cost=(self.store.get(jid).get("cost") or 0) + cost)
            for f in fresh:
                d = decided[f["uid"]]
                rec = f | {"answer": d["values"], "basis": d["basis"], "note": d["note"], "state": "blank"}
                if d["values"] and d["basis"] == "prefilled":
                    rec["state"] = "filled"
                elif d["values"]:
                    ok, note = await self._put(jid, page, rec, d["values"])
                    rec["state"], rec["note"] = ("filled", d["note"]) if ok else ("failed", note)
                records[f["uid"]] = rec
        out = []
        for rec in records.values():
            rec["section"] = section
            rec["options"] = rec.get("options", [])[:300]
            if rec["kind"] == "file" and rec["state"] == "blank" and not rec["required"]:
                continue
            out.append(rec)
        self.store.set(jid, fields=old + out)
        return out

    async def _upload_resume(self, jid: str, page: Page, f: dict, workday: bool = False) -> dict:
        path = profile_mod.resume_path()
        self.store.set(jid, message="Attaching your resume")
        before = await page.locator(WD_UPLOADED).count() if workday else 0
        ok, note = await filler.fill(page, f, [str(path)])
        if ok and workday:
            ok, note = await self._workday_uploaded(page, path.name, before)
        await page.wait_for_timeout(RESUME_PARSE_MS)
        await filler.guard(page, True)
        return f | {"answer": [path.name], "state": "filled" if ok else "failed", "basis": "profile", "note": note, "category": "resume"}

    async def _resume(self, jid: str, page: Page, resumes: list[dict], old: list[dict]) -> dict[str, dict]:
        """Put the resume in each box that doesn't have a file yet."""
        out, name = {}, profile_mod.resume_path().name
        for f in resumes:
            if f["value"] or await filler.holds(page, f["uid"], name):
                out[f["uid"]] = f | {"answer": [f["value"] or name], "state": "filled", "basis": "profile", "note": "", "category": "resume"}
            else:
                out[f["uid"]] = await self._upload_resume(jid, page, f)
        return out

    async def _resume_workday(self, jid: str, page: Page, resumes: list[dict], old: list[dict]) -> dict[str, dict]:
        """One copy per application. The one given to "Autofill with Resume" is
        carried over to a later step, where adding another would show twice."""
        name, first = profile_mod.resume_path().name, resumes[0]
        rec = {"answer": [name], "state": "filled", "basis": "profile", "note": "", "category": "resume"}
        earlier = [f for f in old if f.get("category") == "resume" and f["state"] != "blank"]
        end = time.monotonic() + (CARRY_WAIT if earlier else 2)
        listed = found = False
        while not (listed or found) and time.monotonic() < end:
            await page.wait_for_timeout(400)
            listed, found = name in await self._body(page), bool(await page.locator(WD_FILE).count())
        if listed:
            return {first["uid"]: first | rec}
        if found:
            return {first["uid"]: first | rec | {"answer": [], "note": "A file was already attached here, so yours wasn't added. Check it's the right one"}}
        if any(not re.search("autofill", f.get("section", ""), re.I) for f in earlier):
            return {first["uid"]: first | rec | {"answer": [], "state": "blank", "note": "Your resume is already on this application, so it wasn't added again"}}
        return {first["uid"]: await self._upload_resume(jid, page, first, workday=True)}

    async def _put(self, jid: str, page: Page, rec: dict, values: list[str]) -> tuple[bool, str]:
        """Fill one record; cover letters may need typing into a box or a PDF."""
        if rec["kind"] == "file" and rec.get("category") == "cover_letter":
            if rec.get("manual"):
                box = await filler.find(page, rec["uid"])
                button = box.locator("xpath=ancestor::*[.//button[normalize-space()='Enter manually']][1]").get_by_role("button", name="Enter manually")
                if await button.count():
                    await filler.click(button.first)
                    area = page.locator("textarea[id*=cover_letter], textarea[name*=cover_letter]").first
                    for frame in filler.frames(page):
                        candidate = frame.locator("textarea[id*=cover_letter], textarea[name*=cover_letter]")
                        if await candidate.count():
                            area = candidate.first
                    await area.fill(values[0], timeout=4000)
                    return True, ""
            p = profile_mod.load()
            contact = "  |  ".join(x for x in (p["email"], p["phone"], p["linkedin"]) if x)
            path = await asyncio.to_thread(letter.render, values[0], f"{p['first_name']} {p['last_name']}", contact, config.FILES_DIR / "letters" / jid)
            return await filler.fill(page, rec, [str(path)])
        return await filler.fill(page, rec, values)

    @staticmethod
    def _waiting(fields: list[dict]) -> list[dict]:
        return [f for f in fields if f["required"] and f["state"] != "filled"]

    @staticmethod
    def _left(waiting: list[dict]) -> str:
        names = "; ".join(f["label"][:50] for f in waiting[:3]) + (" and more" if len(waiting) > 3 else "")
        return f"{len(waiting)} required question{'s' if len(waiting) > 1 else ''} left for you ({names})"

    # --------------------------------------------------- ordinary application

    async def _single(self, jid: str, page: Page) -> None:
        fields = await self._wait_for_form(page)
        if len(fields) < 3:
            if CLOSED.search((await self._body(page))[:3000]):
                raise Stop("error", "This posting looks closed")
            href = await self._apply_link(page)
            if href:
                await page.goto(href, wait_until="domcontentloaded", timeout=45000)
                if await self._is_workday(page):
                    return await self._workday(jid, page)
                fields = await self._wait_for_form(page)
        if not fields:
            raise Stop("needs_you", "Get to the application form in the open tab (sign in or press Apply), then press Keep filling")
        for _ in range(15):
            if await self._is_workday(page):
                return await self._workday(jid, page)
            waiting = self._waiting(await self._fill_page(jid, page, await self._section(jid, page, fields)))
            if await self._visible(page, 'input[type="password"]'):
                raise Stop("needs_you", "This site wants an account. Sign in or create one in the open tab, then press Keep filling")
            button = await self._next(page)
            if waiting:
                raise Stop("needs_you", self._left(waiting) + (", then press Keep filling" if button else ""))
            if not button:
                raise Stop("ready", "Filled in. Review it and submit")
            fields = await self._press_next(jid, page, button, fields)
            if not fields:
                raise Stop("ready", "Every page is filled. Check it in the open tab and submit")
        raise Stop("needs_you", "More pages than expected. Continue in the open tab")

    async def _section(self, jid: str, page: Page, fields: list[dict]) -> str:
        """A name for this page of the form: the one it had last time, if it
        was seen before, so filling it again replaces its answers."""
        known = {f["uid"]: f.get("section", "") for f in self.store.get(jid).get("fields") or []}
        for f in fields:
            if f["uid"] in known:
                return known[f["uid"]]
        title, pages = await page.title(), len(set(known.values()))
        return f"{title} (page {pages + 1})" if pages else title

    async def _press_next(self, jid: str, page: Page, button, fields: list[dict]) -> list[dict]:
        """Go to the form's next page. Returns its questions; [] is a page with
        nothing to fill, such as a summary to check."""
        self.store.set(jid, message="Going to the next page")
        before, url = {f["uid"] for f in fields}, page.url
        await filler.guard(page, False)  # Next may be a form submit; _next checked what it says
        await filler.click(button)
        for _ in range(40):
            await page.wait_for_timeout(500)
            now = {f["uid"] for f in await filler.extract(page)}
            # Same questions plus a few more is this page asking for something, not the next one.
            if page.url.split("#")[0] != url.split("#")[0] or not now & before:
                await filler.guard(page, True)
                return await self._wait_for_form(page, 6)
        raise Stop("needs_you", "The form didn't move on after Next. Fix anything it marks in the open tab, then press Keep filling")

    async def _apply_link(self, page: Page) -> str | None:
        """An <a> to the form. Buttons are left alone: on an unknown site an
        Apply button might send something."""
        for link in await page.locator("a[href]").all():
            try:
                text = (await link.inner_text(timeout=500)).strip()
                if re.fullmatch(r"apply( now| here| online| for this (job|position|role))?\W*", text, re.I) and await link.is_visible():
                    href = await link.evaluate("e => e.href")
                    if href.startswith("https://") and href.split("#")[0] != page.url.split("#")[0]:
                        return href
            except PWError:
                continue
        return None

    async def _next(self, page: Page):
        """The form's own Next button, or None. Never one on a page that can
        also submit, or that says continuing sends the application."""
        found = None
        if NEXT_SENDS.search(await self._body(page)):
            return None
        for f in filler.frames(page):
            try:
                for b in await f.get_by_role("button", name=filler.SUBMIT).all():
                    if await b.is_visible() and await b.evaluate(AFTER_QUESTIONS):
                        return None
                for b in await f.get_by_role("button", name=NEXT).all():
                    if await b.is_visible() and await b.is_enabled() and await b.evaluate(AFTER_QUESTIONS):
                        found = b
            except PWError:
                continue
        return found

    # ---------------------------------------------------------------- workday

    async def _is_workday(self, page: Page) -> bool:
        return bool(re.search(r"myworkday(jobs|site)\.com", page.url))

    async def _visible(self, page: Page, selector: str) -> bool:
        for el in await page.locator(selector).all():
            if await el.is_visible():
                return True
        return False

    async def _workday(self, jid: str, page: Page) -> None:
        await page.wait_for_timeout(1500)
        for _ in range(25):  # page shell renders late
            if await self._visible(page, f"{NEXT_BUTTON}, {WD_LOGIN}, [data-automation-id=autofillWithResume], [data-automation-id=applyManually]"):
                break
            if CLOSED.search((await self._body(page))[:3000]):
                raise Stop("error", "This posting looks closed")
            await page.wait_for_timeout(600)
        for choice in ("autofillWithResume", "applyManually"):
            button = page.locator(f"[data-automation-id={choice}]")
            if await button.count() and await button.first.is_visible():
                await button.first.click()
                await page.wait_for_timeout(2500)
                break

        done: list[dict] = []
        for _ in range(15):
            await self._workday_login(jid, page)
            section = await self._workday_step(page)
            button = await self._workday_next(page)
            if not button:
                raise Stop("needs_you", "Couldn't find the next step. Continue in the open tab, then press Keep filling")
            label = (await button.inner_text()).strip()
            if filler.SUBMIT.search(label) or re.fullmatch(r"review", section, re.I):
                raise Stop("ready", "On the Review page. Check it and submit")
            self.store.set(jid, message=f"Workday: {section or 'filling'}")
            await self._wait_for_form(page, 5)  # the step's name shows before its questions do
            done = await self._fill_page(jid, page, section)
            waiting = self._waiting(done)
            if waiting:
                raise Stop("needs_you", f"{section or 'This step'}: {self._left(waiting)}, then press Keep filling")
            button = await self._workday_next(page) or button  # it may have been redrawn
            before = (section, await self._body(page))
            await filler.guard(page, False)  # Next may be a form submit; its label was checked above
            await filler.click(button)
            for tick in range(80):  # reading a resume can take a while
                await page.wait_for_timeout(500)
                if await self._visible(page, WD_LOGIN) or await self._workday_step(page) != section:
                    break
                if tick >= 3 and await self._visible(page, WD_ERROR):  # not one left from last time
                    text = (await page.locator(WD_ERROR).first.inner_text()).strip().replace("\n", " ")
                    raise Stop("needs_you", f"Workday wants a fix on {section or 'this step'}: {text[:160]}. Then press Keep filling")
            else:
                if (section, await self._body(page)) == before:
                    raise Stop("needs_you", f"Stuck on {section or 'this step'}. Finish it in the open tab, then press Keep filling")
            await page.wait_for_timeout(1000)
        raise Stop("needs_you", "More steps than expected. Continue in the open tab")

    async def _workday_uploaded(self, page: Page, name: str, before: int) -> tuple[bool, str]:
        """Wait for Workday to finish taking the file; Next fails until it has."""
        end, steady = time.monotonic() + UPLOAD_WAIT, 0
        while time.monotonic() < end:
            await page.wait_for_timeout(500)
            if await page.locator(WD_UPLOADED).count() > before:
                return True, ""
            # Or the file is listed, with nothing still loading beside it.
            busy = await self._visible(page, '[role="progressbar"]:not([data-automation-id*="progressBar"]), [data-automation-id*="uploading" i]')
            steady = steady + 1 if name in await self._body(page) and not busy else 0
            if steady >= 6:
                return True, ""
        return False, "Workday didn't confirm the upload. Attach your resume in the form, then press Keep filling"

    async def _workday_step(self, page: Page) -> str:
        step = page.locator(WD_STEP)
        if await step.count():
            text = re.sub(r"(current )?step \d+ of \d+", " ", await step.first.inner_text(), flags=re.I)
            return re.sub(r"\s+", " ", text).strip()
        return ""

    async def _workday_next(self, page: Page):
        for el in await page.locator(NEXT_BUTTON).all():
            if await el.is_visible():
                return el
        return None

    async def _workday_login(self, jid: str, page: Page) -> None:
        """Every company's Workday has its own account. Wait while you sign in
        or create one in the open tab, then carry on by itself."""
        if not await self._visible(page, WD_LOGIN):
            return
        email = page.locator('input[data-automation-id="email"]')
        if await email.count() and not await email.first.input_value():
            await email.first.fill(profile_mod.load()["email"])
        message = "Sign in to (or create) this company's Workday account in the open tab. Filling continues by itself"
        self.store.set(jid, status="login", message=message)
        self._notify(jid, message)
        end = time.monotonic() + LOGIN_WAIT
        while await self._visible(page, WD_LOGIN):
            if page.is_closed():
                raise Stop("error", "That tab was closed. Press Fill again")
            if time.monotonic() > end:
                raise Stop("needs_you", "Still waiting for the Workday sign-in. Sign in, then press Keep filling")
            await asyncio.sleep(2)
        self.store.set(jid, status="filling", message="Signed in")
        await page.wait_for_timeout(3000)

    # ------------------------------------------------------------------ edits

    async def edit(self, jid: str, uid: str, values: list[str], remember: bool) -> tuple[bool, str]:
        """Put your corrected answer into the live form."""
        async with self.locks.setdefault(jid, asyncio.Lock()):
            job = self.store.get(jid)
            rec = next((f for f in job.get("fields") or [] if f["uid"] == uid), None)
            if not rec:
                return False, "Unknown question"
            if remember and rec["kind"] != "file" and rec.get("category") != "blocked":
                self.store.remember(rec["label"], "; ".join(values))
            ok, note = False, "Saved, but the tab is closed. Press Fill again to use it"
            try:
                page = await self.page_for(jid)
            except Stop as s:
                page, note = None, f"Saved, but not in the form. {s.message}"
            if page:
                await filler.guard(page, True)
                try:
                    ok, note = await self._put(jid, page, rec | {"basis": "you"}, values)
                except PWError as e:
                    note = "Couldn't update the form: " + str(e).split("\n")[0][:120]
                finally:
                    await filler.guard(page, False)
            job = self.store.get(jid)
            fields = job["fields"]
            for f in fields:
                if f["uid"] == uid:
                    f |= {"answer": values, "basis": "you", "note": "" if ok else note, "state": "filled" if ok else "failed"}
            changes = {"fields": fields, "edits": (job.get("edits") or {}) | {uid: values}}
            left = self._waiting(fields)
            if job["status"] == "needs_you" and not left and "Keep filling" not in job["message"]:
                changes |= {"status": "ready", "message": "Filled in. Review it and submit"}
            elif job["status"] == "needs_you" and left and "Keep filling" not in job["message"]:
                changes["message"] = f"{len(left)} required question{'s' if len(left) > 1 else ''} left for you"
            self.store.set(jid, **changes)
            return ok, note
