"""Runs applications in Chrome and stops before Submit.

Forms open in your own Chrome once it's connected on the Profile page (see
own_chrome.py), and otherwise in a separate Chrome window."""

import asyncio
import logging
import re
import subprocess
import time
from urllib.parse import urlparse

import requests
from playwright.async_api import Browser, Error as PWError, Page, async_playwright

from . import accounts, answers, config, filler, letter, own_chrome, policy, postings, profile as profile_mod
from .store import Store

log = logging.getLogger("engine")

CLOSED = re.compile(r"no longer (available|accepting|open|active)|position has been filled|job (posting )?(is|has been) (closed|removed)|"
                    r"page (you.re looking for )?(doesn.t|does not) exist|job not found", re.I)
NEXT_BUTTON = ('[data-automation-id="pageFooterNextButton"], [data-automation-id="bottom-navigation-next-button"], '
               '[data-automation-id="continueButton"]')
WD_LOGIN = ('[data-automation-id="signInSubmitButton"], [data-automation-id="createAccountSubmitButton"], input[type="password"], '
            '[data-automation-id="SignInWithEmailButton"], [data-automation-id="GoogleSignInButton"]')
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
MAX_PAGES = 30
FIXES = 2  # tries at putting right what a site won't accept, before asking you
APPLY = re.compile(r"^\W*((start|begin|continue) (your |my |an )?application|(i.m interested|apply)( now| here| online| today| manually)?( (for|to) (this|the) (job|position|role|internship))?)\W*$", re.I)
# Never pressed while looking for the form.
NOT_A_WAY = re.compile(r"\b(submit|send|easy|quick|one.?click|1.?click|withdraw|delete|remove|share|refer|save|log ?out|sign ?out|linkedin|indeed|facebook|twitter|e-?mail|download|alerts?|privacy|cookies?|unsubscribe|pay)\b", re.I)
# Sites where an Apply button may send your saved profile straight away.
ONE_CLICK = re.compile(r"(linkedin|indeed|glassdoor|ziprecruiter|joinhandshake|wellfound|monster|dice|simplyhired)\.com$", re.I)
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
        self.side: set[Page] = set()  # sign-in popups and the like, which aren't anyone's form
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
        used = [*self.pages.values(), *self.side]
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
                for attempt in range(3):
                    try:
                        if postings.parse(page.url)["ats"] == "workday" or await self._is_workday(page):
                            await self._workday(jid, page)
                        else:
                            await self._single(jid, page)
                        break
                    except PWError as e:  # a page that moved or redrew at a bad moment
                        if attempt == 2 or page.is_closed():
                            raise
                        log.warning("Carrying on after: %s", str(e).split("\n")[0][:200])
                        await asyncio.sleep(3)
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

    async def _fill_page(self, jid: str, page: Page, section: str = "", problem: str = "") -> list[dict]:
        """Answer everything on the current page. Returns its field records.
        `problem` is what the site said when it refused the page."""
        await filler.guard(page, True)
        job = self.store.get(jid)
        saved = job.get("edits") or {}
        job["applied_before"] = [j["title"] for j in self.store.list() if j["status"] == "submitted" and j["id"] != jid
                                 and j["company"].strip().lower() == job["company"].strip().lower()]
        old = [f for f in job.get("fields") or [] if f.get("section", "") != section]
        before = {f["uid"]: f for f in job.get("fields") or [] if f["state"] == "filled"}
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
                if problem and f["value"] and (f["error"] or len(f["label"]) > 2 and f["label"].lower() in problem.lower()):
                    f["rejected"], f["problem"], f["value"] = f["value"], f["error"] or problem[:300], ""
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
                    rec["state"], was = "filled", before.get(f["uid"])
                    if was and policy.same_text(f["value"], "; ".join(was["answer"])):  # it was us, on an earlier pass
                        rec |= {k: was[k] for k in ("answer", "basis", "note")}
                elif d["values"]:
                    ok, note = await self._put(jid, page, rec, d["values"])
                    rec["state"], rec["note"] = ("filled", d["note"]) if ok else ("failed", note)
                records[f["uid"]] = rec
        await self._second_try(jid, page, job, [r for r in records.values() if r["uid"] not in saved])
        out = []
        for rec in records.values():
            rec["section"] = section
            rec.pop("seen", None)
            rec["options"] = rec.get("options", [])[:300]
            if rec["kind"] == "file" and rec["state"] == "blank" and not rec["required"]:
                continue
            out.append(rec)
        self.store.set(jid, fields=old + out)
        return out

    async def _second_try(self, jid: str, page: Page, job: dict, records: list[dict]) -> None:
        """Think harder about required questions that are still open, with the
        choices the list really has and what went wrong."""
        for _ in range(2):
            left = [r for r in records if r["required"] and r["state"] != "filled" and answers.may_retry(r)]
            if not left:
                return
            self.store.set(jid, message=f"Working out {len(left)} harder question{'s' if len(left) > 1 else ''}")
            for r in left:  # a list may depend on an answer given since: schools, once there's a country
                if r["kind"] in ("combobox", "listbox"):
                    r["options"] = await filler.read_options(page, r) or r["options"]
            found, cost = await answers.think(left, job, self.store.answers(), await self._body(page))
            self.store.set(jid, cost=(self.store.get(jid).get("cost") or 0) + cost)
            for r in left:
                d = found.get(r["uid"])
                if d and d["values"]:
                    ok, note = await self._put(jid, page, r, d["values"])
                    r |= {"answer": d["values"], "basis": d["basis"], "state": "filled" if ok else "failed", "note": d["note"] if ok else note}
            if not found:
                return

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
        fields = await self._reach_form(jid, page)
        if fields is None:
            return await self._workday(jid, page)
        fixes, problem = 0, ""
        for _ in range(MAX_PAGES):
            if await self._is_workday(page):
                return await self._workday(jid, page)
            section = await self._section(jid, page, fields)
            waiting = self._waiting(await self._fill_page(jid, page, section, problem))
            if await self._visible(page, 'input[type="password"]') and not await accounts.set_password(page, self.store, self.store.get(jid), profile_mod.load()):
                await self._wait_for_you(jid, page, "This page wants a password. Sign in or choose one in the open tab", 'input[type="password"]')
                fields = await self._wait_for_form(page)
                continue
            button = await self._next(page)
            if waiting:
                raise Stop("needs_you", self._left(waiting) + (", then press Keep filling" if button else ""))
            if not button:
                raise Stop("ready", self._done(jid, "Filled in. Review it and submit"))
            moved = await self._press_next(jid, page, button, fields)
            if moved is None:  # it didn't take something, so put that right
                fixes += 1
                if fixes > FIXES:
                    raise Stop("needs_you", "The form didn't move on after Next. Fix anything it marks in the open tab, then press Keep filling")
                problem = await self._complaint(page)
                fields = await self._wait_for_form(page, 5)
                continue
            fields, fixes, problem = moved, 0, ""
            if await self._sign_in(jid, page):
                fields = await self._reach_form(jid, page)
                if fields is None:
                    return await self._workday(jid, page)
            if not fields:
                raise Stop("ready", self._done(jid, "Every page is filled. Check it in the open tab and submit"))
        raise Stop("needs_you", "More pages than expected. Continue in the open tab")

    def _done(self, jid: str, text: str) -> str:
        """The finished message, with how many answers were guesses."""
        guesses = sum(f.get("basis") == "assumed" and f["state"] == "filled" for f in self.store.get(jid).get("fields") or [])
        return f"{text}. {guesses} answer{'s are' if guesses > 1 else ' is'} a best guess, marked under Check these" if guesses else text

    async def _complaint(self, page: Page) -> str:
        """What the page says is wrong."""
        parts = [f["error"] + " " + f["label"] for f in await filler.extract(page) if f["error"]]
        parts += [(await accounts.look(page)).get("errors") or ""]
        return " ".join(p for p in parts if p)[:1500] or "The form didn't accept this page"

    async def _reach_form(self, jid: str, page: Page) -> list[dict] | None:
        """Get from wherever the link lands to the form itself: past sign-ins and
        Apply buttons. None means it turned out to be Workday."""
        went_back, pressed, target = False, set(), self.store.get(jid)["url"]
        for _ in range(10):
            if await self._is_workday(page):
                return None
            if await self._sign_in(jid, page):
                continue
            fields = await self._wait_for_form(page)
            log.info("Looking for the form: %s (%s), %d questions", page.url.split("?")[0], (await page.title())[:80], len(fields))
            if len(fields) >= 3 or any(f["kind"] == "file" for f in fields):
                return fields
            if (await accounts.look(page)).kind:  # it was still loading when first checked
                continue
            if CLOSED.search((await self._body(page))[:3000]):
                raise Stop("error", "This posting looks closed")
            here = page.url.split("#")[0]
            href = await self._apply_link(page)
            if href and href not in pressed:
                pressed.add(href)
                await page.goto(href, wait_until="domcontentloaded", timeout=45000)
                continue
            if here not in pressed and await self._press_apply(page):
                pressed.add(here)
                continue
            if await self._start_with_resume(jid, page, pressed):
                continue
            if fields:
                return fields
            if await self._find_way(jid, page, pressed):
                continue
            if not went_back and pressed:  # signing in may have dropped us on a home page
                went_back = True
                pressed.clear()
                await page.goto(postings.parse(target)["apply_url"], wait_until="domcontentloaded", timeout=45000)
                continue
            break
        log.info("No form found. On the page: %s", "; ".join(f"{c['name']} <{c['tag']}> {c['to']}" for c in await self._controls(page))[:1500])
        log.info("Its file boxes: %s", await page.evaluate("() => [...document.querySelectorAll('input[type=file],form')].map(e => [e.tagName, e.name, e.id, e.accept || '', (e.getAttribute('action') || '').split('?')[0], (e.parentElement.className || '').slice(0, 60)].join(' ')).slice(0, 12)"))
        raise Stop("needs_you", "Couldn't find the application form. Open it in the tab, then press Keep filling")

    async def _start_with_resume(self, jid: str, page: Page, pressed: set) -> bool:
        """A page that asks for your resume before showing the form, often from
        a box hidden behind "From device". Filled directly, so no file window
        opens on your Mac."""
        for frame in filler.frames(page):
            box, here = frame.locator("input[type=file]"), "resume " + frame.url.split("#")[0]
            if here in pressed or await box.count() != 1:
                continue
            pressed.add(here)
            self.store.set(jid, message="Starting with your resume")
            await filler.guard(page, False)  # taking the file may send this small form, which isn't the application
            before, body = page.url, await self._body(page)
            path = profile_mod.resume_path()
            await box.first.set_input_files({"name": path.name, "mimeType": filler.mime(path.name), "buffer": path.read_bytes()}, timeout=15000)
            for tick in range(20):
                await page.wait_for_timeout(500)
                if page.url != before or len(await filler.extract(page)) >= 3:
                    return True
                if tick == 6 and (button := await self._named_button(page, re.compile(r"^\W*(continue|next|upload( resume)?)\W*$", re.I))):
                    await button.click(timeout=4000)
            return await self._body(page) != body
        return False

    async def _named_button(self, page: Page, pattern):
        for button in await page.get_by_role("button", name=pattern).all():
            if await button.is_visible() and await button.is_enabled():
                return button
        return None

    async def _find_way(self, jid: str, page: Page, pressed: set) -> bool:
        """An unfamiliar page with no form: work out which button or link leads
        to it. Anything that could send, share or delete is never offered."""
        if not page.url.startswith("https://") or ONE_CLICK.search(urlparse(page.url).hostname or ""):
            return False
        here = page.url.split("#")[0]
        ways = [c for c in await self._controls(page) if not NOT_A_WAY.search(c["name"]) and f"{here} {c['name']}" not in pressed]
        if not ways:
            return False
        pick = await answers.way_to_form(await page.title(), (await self._body(page))[:1500], ways, self.store.get(jid))
        if pick is None:
            return False
        pressed.add(f"{here} {pick['name']}")
        log.info("Trying %r", pick["name"])
        await page.evaluate("() => { window.open = u => { if (u) location.href = u; return window; }; }")
        await filler.guard(page, True)
        control = page.locator(f'[data-af-go="{pick["i"]}"]')
        await control.evaluate("e => e.removeAttribute('target')")
        await control.click(timeout=6000)
        await page.wait_for_timeout(3000)
        return True

    async def _controls(self, page: Page) -> list[dict]:
        """The page's own visible buttons and links, tagged so they can be found again."""
        return await page.evaluate("""() => {
          const out = [], seen = new Set();
          for (const e of document.querySelectorAll('a[href],button,input[type=submit],input[type=button],[role=button],[role=link],label[for]')) {
            const r = e.getBoundingClientRect(), c = getComputedStyle(e);
            if (r.width < 2 || r.height < 2 || c.visibility === 'hidden' || e.disabled || e.closest('header,nav,footer,[role=navigation],[class*="cookie" i],[id*="cookie" i],[id*="truste" i]')) continue;
            const name = (e.innerText || e.value || e.getAttribute('aria-label') || e.title || '').replace(/\\s+/g, ' ').trim().slice(0, 90);
            if (!name || seen.has(name)) continue;
            seen.add(name); e.setAttribute('data-af-go', out.length);
            out.push({ i: out.length, name, tag: e.tagName.toLowerCase(), to: (e.href || '').split('?')[0].slice(0, 120) });
            if (out.length >= 60) break;
          }
          return out; }""")

    async def _press_apply(self, page: Page) -> bool:
        """Press a plain Apply button on a posting that has no form yet. Never on
        sites where that could send your saved profile straight away."""
        host = urlparse(page.url).hostname or ""
        if ONE_CLICK.search(host) or not page.url.startswith("https://"):
            return False
        for button in await page.get_by_role("button", name=APPLY).all():
            if await button.is_visible() and await button.is_enabled():
                await page.evaluate("() => { window.open = u => { if (u) location.href = u; return window; }; }")  # stay in this tab
                await filler.guard(page, True)  # and never send a form with it
                await button.click(timeout=6000)
                await page.wait_for_timeout(3000)
                return True
        return False

    # --------------------------------------------------------------- sign-ins

    async def _sign_in(self, jid: str, page: Page) -> bool:
        """Get past a sign-in page, if this is one. True if it was."""
        workday = await self._is_workday(page)
        now = await accounts.look(page, workday)
        if not now.kind:
            return False
        log.info("Sign-in page (%s): %s", now.kind, page.url.split("?")[0])
        p, own = profile_mod.load(), own_chrome.load()
        try:
            if not p["sign_in"]:
                raise accounts.NeedsYou("Sign in or make an account in the open tab")
            emails = [p["email"], *([own_chrome.email(own["profile"])] if own else [])]
            await accounts.SignIn(
                page, self.store, self.store.get(jid), p, fill=lambda: self._fill_page(jid, page, "New account"),
                say=lambda text: self.store.set(jid, status="filling", message=text),
                side=self.side, emails=[e for e in emails if e], own=bool(own), workday=workday).run()
        except accounts.NeedsYou as e:
            await self._wait_for_you(jid, page, str(e))
        except accounts.vault.VaultError as e:
            await self._wait_for_you(jid, page, f"{e}. Sign in in the open tab")
        self.store.set(jid, status="filling", message="Signed in")
        await page.wait_for_timeout(1500)
        return True

    async def _wait_for_you(self, jid: str, page: Page, message: str, selector: str = "") -> None:
        """Ask you for one thing, and carry on by itself once it's done."""
        self.store.set(jid, status="login", message=f"{message}. Filling continues by itself")
        self._notify(jid, message)
        await filler.guard(page, False)
        workday, end, clear = await self._is_workday(page), time.monotonic() + LOGIN_WAIT, 0
        while clear < 2:
            if page.is_closed():
                raise Stop("error", "That tab was closed. Press Fill again")
            if time.monotonic() > end:
                raise Stop("needs_you", f"{message}, then press Keep filling")
            await asyncio.sleep(2)
            try:
                there = await self._visible(page, selector) if selector else bool((now := await accounts.look(page, workday)).kind or not now.ready)
            except PWError:
                there = True  # between pages
            clear = 0 if there else clear + 1
        self.store.set(jid, status="filling", message="Carrying on")

    async def _section(self, jid: str, page: Page, fields: list[dict]) -> str:
        """A name for this page of the form: the one it had last time, if it
        was seen before, so filling it again replaces its answers."""
        known = {f["uid"]: f.get("section", "") for f in self.store.get(jid).get("fields") or []}
        for f in fields:
            if f["uid"] in known:
                return known[f["uid"]]
        title, pages = await page.title(), len(set(known.values()))
        return f"{title} (page {pages + 1})" if pages else title

    @staticmethod
    async def _click_next(button) -> None:
        """Some pages glide to a far-off button too slowly for a normal click."""
        try:
            await filler.click(button, timeout=12000)
        except filler.SubmitBlocked:
            raise
        except PWError:
            await filler.press(button)

    async def _press_next(self, jid: str, page: Page, button, fields: list[dict]) -> list[dict] | None:
        """Go to the form's next page. Returns its questions; [] is a page with
        nothing to fill, such as a summary to check. None: it didn't move."""
        self.store.set(jid, message="Going to the next page")
        before, url = {f["uid"] for f in fields}, page.url
        old = {(f["uid"], f["error"]) for f in await filler.extract(page) if f["error"]}
        await filler.guard(page, False)  # Next may be a form submit; _next checked what it says
        await self._click_next(button)
        for tick in range(40):
            await page.wait_for_timeout(500)
            found = await filler.extract(page)
            now = {f["uid"] for f in found}
            # Same questions plus a few more is this page asking for something, not the next one.
            if page.url.split("#")[0] != url.split("#")[0] or not now & before:
                await filler.guard(page, True)
                return await self._wait_for_form(page, 6)
            if tick >= 5 and any(f["error"] and (tick >= 16 or (f["uid"], f["error"]) not in old) for f in found):
                break
        await filler.guard(page, True)
        return None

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

        fixes, problem, fixing = 0, "", ""
        for _ in range(MAX_PAGES):
            await self._sign_in(jid, page)
            section = await self._workday_step(page)
            button = await self._workday_next(page)
            if not button:
                raise Stop("needs_you", "Couldn't find the next step. Continue in the open tab, then press Keep filling")
            label = (await button.inner_text()).strip()
            if filler.SUBMIT.search(label) or re.fullmatch(r"review", section, re.I):
                raise Stop("ready", self._done(jid, "On the Review page. Check it and submit"))
            self.store.set(jid, message=f"Workday: {section or 'filling'}")
            await self._wait_for_form(page, 5)  # the step's name shows before its questions do
            if section != fixing:
                fixes, problem, fixing = 0, "", section
            waiting = self._waiting(await self._fill_page(jid, page, section, problem))
            if waiting:
                raise Stop("needs_you", f"{section or 'This step'}: {self._left(waiting)}, then press Keep filling")
            button = await self._workday_next(page) or button  # it may have been redrawn
            before = (section, await self._body(page))
            await filler.guard(page, False)  # Next may be a form submit; its label was checked above
            await self._click_next(button)
            for tick in range(80):  # reading a resume can take a while
                await page.wait_for_timeout(500)
                if await self._visible(page, WD_LOGIN) or await self._workday_step(page) != section:
                    break
                if tick >= 3 and await self._visible(page, WD_ERROR):  # not one left from last time
                    text = " ".join([(await e.inner_text()).strip() for e in await page.locator(WD_ERROR).all() if await e.is_visible()]).replace("\n", " ")
                    fixes += 1
                    if fixes > FIXES:
                        raise Stop("needs_you", f"Workday wants a fix on {section or 'this step'}: {text[:160]}. Then press Keep filling")
                    problem = text + " " + await self._complaint(page)
                    break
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
            if ok and job["status"] == "needs_you" and not left and "Keep filling" in job["message"]:
                self.start(jid, resume=True)  # that was the last thing it needed
            return ok, note
