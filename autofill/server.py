"""The private dashboard: python -m autofill.server, then http://localhost:8765

Listens on this Mac only. Because it holds personal data and can act in a
signed-in browser, every request must carry a known Host (stops DNS rebinding)
and every change must carry a custom header other websites can't send."""

import asyncio
import logging
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import quote, urlencode, urlparse

from aiohttp import web
from yarl import URL

import sources

from . import alerts, answers, config, llm, own_chrome, pay, postings, profile as profile_mod, reader, vault
from .engine import Engine, Stop
from .store import Store, job_id

log = logging.getLogger("server")
WEB = Path(__file__).parent / "web"
FEED_MAX_AGE = 60
UNDO_SECONDS = 10
READ_AHEAD_DAYS = 3  # the alerts the page shows
READ_AT_ONCE = 4
RETRY_AFTER = (60, 900, 3600, 6 * 3600)  # seconds before reading a page again that gave nothing
OUTCOMES = ("Submitted", "Interviewing", "Offer", "Rejected")
STORE, ENGINE, TASKS, FEED, READING, BROWSER = (web.AppKey(n, object) for n in ("store", "engine", "tasks", "feed", "reading", "browser"))

CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


@web.middleware
async def protect(request: web.Request, handler):
    host = (request.headers.get("Host") or "").lower()
    allowed = {f"localhost:{config.PORT}", f"127.0.0.1:{config.PORT}", *config.EXTRA_HOSTS}
    if host not in allowed:
        raise web.HTTPForbidden(text="Unknown host")
    if request.method not in ("GET", "HEAD"):
        origin = request.headers.get("Origin")
        if request.headers.get("X-Autofill") != "1" or (origin and urlparse(origin).netloc.lower() != host):
            raise web.HTTPForbidden(text="Cross-site request refused")
    elif request.path.startswith("/api/") and request.headers.get("Sec-Fetch-Site", "none") not in ("same-origin", "none"):
        raise web.HTTPForbidden(text="Cross-site request refused")  # or any website could have pages read here
    resp = await handler(request)
    resp.headers.update({"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff",
                         "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})
    return resp


def summary(job: dict) -> dict:
    return {k: job.get(k) for k in ("id", "url", "company", "title", "status", "message", "added", "updated", "locations", "link", "applied", "outcome")} | {
        "host": urlparse(job["url"]).netloc, "ats": postings.parse(job["url"])["ats"]}


def job_or_404(request) -> dict:
    job = request.app[STORE].get(request.match_info["id"])
    if not job:
        raise web.HTTPNotFound(text="No such job")
    return job


async def open_job(request):
    """Where the Discord link lands. Any website can link here too, so this only
    shows the job. Saving it takes a button press, which goes through /api/add."""
    url = request.query.get("u", "").strip()
    parts = urlparse(url)
    if parts.scheme not in ("http", "https") or not parts.netloc or len(url) > 2000:
        raise web.HTTPBadRequest(text="That link isn't a web address")
    about = urlencode({"u": url, "c": request.query.get("c", "")[:200], "t": request.query.get("t", "")[:300]})
    raise web.HTTPSeeOther(URL(f"/#new/{job_id(url)}?{about}", encoded=True))  # or aiohttp would unescape it


def background(app, coro) -> None:
    task = asyncio.create_task(coro)
    app[TASKS].add(task)  # keep a reference or it can be garbage-collected
    task.add_done_callback(app[TASKS].discard)


async def add_job(app, url: str, company: str, title: str) -> dict:
    link = job_id(url)
    known = app[STORE].find(link)
    if known:
        return known
    url = (app[STORE].posting(link) or {}).get("url") or await unwrap(url)
    job = app[STORE].add(url, company[:200] or postings.company_from(url), title[:300] or "Internship", link=link)
    if not job.get("looked_up"):
        background(app, look_up(app, job))
    return job


def tidy(text: str | None) -> str:
    return re.sub(r"[ \t]*\n\s*\n\s*", "\n\n", text or "").strip()


async def unwrap(url: str) -> str:
    return (await asyncio.to_thread(sources.resolve_redirect, {"url": url, "normalized_url": ""}))["url"]


def worth_reading(kept: dict | None) -> bool:
    """Not read yet, or it gave nothing and enough time has passed."""
    if not kept:
        return True
    return not kept["description"] and not kept["closed"] and (
        time.time() - kept["at"] > RETRY_AFTER[min(kept["tries"], len(RETRY_AFTER)) - 1])


async def read_posting(app, link: str, url: str, company: str, title: str) -> dict:
    """What the posting at this link says, from any site. Kept, so it opens at
    once next time, and read only once however many ask."""
    kept = app[STORE].posting(link)
    if not worth_reading(kept):
        return kept
    if link not in app[READING]:
        task = app[READING][link] = asyncio.create_task(_read_posting(app, link, url, company, title))
        task.add_done_callback(lambda _: app[READING].pop(link, None))
    return await asyncio.shield(app[READING][link])


async def _read_posting(app, link: str, url: str, company: str, title: str) -> dict:
    real = await unwrap(url)
    d = await asyncio.to_thread(postings.details, real, company, title)
    if d.get("render"):
        d = d | {"why": ""} | await app[BROWSER].read(real, title)
    app[STORE].keep_posting(link, {
        "url": real, "host": urlparse(real).netloc, "title": d.get("title") or "", "locations": [x for x in d.get("locations") or [] if x],
        "description": tidy(d.get("description")), "closed": bool(d.get("closed")), "why": d.get("why") or ""})
    return app[STORE].posting(link)


async def read_ahead(app) -> None:
    """Read every alert on the page before you click it, newest first."""
    while True:
        try:
            await refresh_feed(app)
            app[STORE].drop_old_postings(30)
            since = time.time() - READ_AHEAD_DAYS * 86400
            todo = iter([r for r in app[FEED].rows if r["at"] > since and worth_reading(app[STORE].posting(r["id"]))])

            async def worker():
                for r in todo:
                    try:
                        await read_posting(app, r["id"], r["url"], r["company"], r["title"])
                    except Exception:
                        log.exception("Reading %s failed", r["url"])
            await asyncio.gather(*(worker() for _ in range(READ_AT_ONCE)))
        except Exception:
            log.exception("Reading ahead failed")
        await asyncio.sleep(FEED_MAX_AGE * 5)


async def look_up(app, job: dict) -> None:
    try:
        d = await read_posting(app, job.get("link") or job["id"], job["url"], job["company"], job["title"])
    except Exception:
        log.exception("Reading %s failed", job["url"])
        d = {}
    changes = {"looked_up": True, "description": d.get("description") or "", "closed": bool(d.get("closed")), "why": d.get("why") or ""}
    changes["locations"] = [x for x in d.get("locations") or [] if x] or job.get("locations") or []
    if d.get("title"):
        changes["title"] = d["title"]
    app[STORE].set(job["id"], **changes)


async def state(request):
    p = profile_mod.load()
    return web.json_response({
        "jobs": [summary(j) for j in request.app[STORE].list()],
        "missing": profile_mod.missing_basics(p)})


async def get_job(request):
    job = job_or_404(request)
    return web.json_response(summary(job) | {
        "description": job.get("description", ""), "pay": pay.find(job.get("description", "")), "closed": job.get("closed", False), "looked_up": job.get("looked_up", False), "why": job.get("why", ""),
        "fields": job.get("fields") or [], "cost": job.get("cost") or 0,
        "tab_open": request.app[ENGINE].tab_open(job["id"])})


async def act(request):
    job, action = job_or_404(request), request.match_info["action"]
    store, engine, jid = request.app[STORE], request.app[ENGINE], job["id"]
    if action in ("yes", "refill"):
        if action == "refill" and not engine.busy(jid):
            await engine.close(jid)
        engine.start(jid)
    elif action == "continue":
        engine.start(jid, resume=True)
    elif action == "remove":
        running = engine.busy(jid)
        engine.cancel(jid)
        store.set(jid, status="removed", message="" if running else job["message"], before="opened" if running else job["status"])
        background(request.app, purge_later(request.app, jid))
    elif action == "undo":
        if job["status"] == "removed":
            store.set(jid, status=job.get("before") or "opened")
    elif action == "submitted":
        store.set(jid, status="submitted", message="", applied=time.time())
    elif action == "reopen":
        store.set(jid, status="opened", message="")
    elif action == "show":
        try:
            shown = await engine.show(jid)
        except Stop as s:
            return web.json_response({"error": s.message}, status=502)
        if not shown:
            return web.json_response({"error": "That tab was closed. Press Fill again to reopen it"}, status=409)
    else:
        raise web.HTTPNotFound()
    return web.json_response({"ok": True})


async def set_outcome(request):
    """What came of an application you sent."""
    job, outcome = job_or_404(request), (await request.json()).get("outcome")
    if outcome not in OUTCOMES or job["status"] != "submitted":
        raise web.HTTPBadRequest(text="Unknown status")
    request.app[STORE].set(job["id"], outcome=outcome)
    return web.json_response({"ok": True})


async def purge_later(app, jid: str) -> None:
    await asyncio.sleep(UNDO_SECONDS)
    job = app[STORE].get(jid)
    if job and job["status"] == "removed":
        await app[ENGINE].close(jid)
        app[STORE].delete(jid)


async def edit_field(request):
    job, body = job_or_404(request), await request.json()
    values = body.get("values")
    if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
        raise web.HTTPBadRequest(text="Bad values")
    rec = next((f for f in job.get("fields") or [] if f["uid"] == body.get("uid")), None)
    if rec and rec["kind"] == "file" and rec.get("category") != "cover_letter":
        raise web.HTTPBadRequest(text="Attach files in the form itself")  # never upload arbitrary local paths
    ok, note = await request.app[ENGINE].edit(job["id"], str(body.get("uid")), values, bool(body.get("remember")))
    return web.json_response({"ok": ok, "note": note})


async def get_profile(request):
    resume, own, p = profile_mod.resume_path(), own_chrome.load(), profile_mod.load()
    found = own["profile"] if own else own_chrome.find_profile()
    return web.json_response({
        "values": p, "worked_out": profile_mod.infer(p), "resume": resume.name if resume else None,
        "fields": [dict(zip(("key", "label", "group", "choices"), f)) for f in profile_mod.FIELDS],
        "chrome": {"on": bool(own), "account": own_chrome.describe(found) if found else ""},
        "accounts": request.app[STORE].accounts(), "shared_password": bool(await asyncio.to_thread(vault.load, vault.SHARED)),
        "answers": list(request.app[STORE].answers().values())})


async def shared_password(request):
    """The password you use on job sites. It goes to the Keychain and is never
    sent back to the page."""
    word = str((await request.json()).get("password", ""))
    try:
        await asyncio.to_thread(vault.save, vault.SHARED, word) if word else await asyncio.to_thread(vault.delete, vault.SHARED)
    except vault.VaultError as e:
        return web.json_response({"error": str(e)}, status=400)
    return web.json_response({"ok": True})


async def copy_password(request):
    """Put a site's password on this Mac's clipboard, without it passing through
    the page."""
    site = str((await request.json()).get("site", ""))
    if site not in [a["site"] for a in request.app[STORE].accounts()]:
        raise web.HTTPNotFound(text="No such account")
    word = await asyncio.to_thread(vault.load, site)
    if not word:
        return web.json_response({"error": "No password is saved for this one"}, status=404)
    await asyncio.to_thread(subprocess.run, ["/usr/bin/pbcopy"], input=word, text=True, timeout=10)
    return web.json_response({"ok": True})


async def save_profile(request):
    profile_mod.save(await request.json())
    return web.json_response({"ok": True})


async def upload_resume(request):
    part = await (await request.multipart()).next()
    if not part or not part.filename or not part.filename.lower().endswith((".pdf", ".docx", ".doc")):
        raise web.HTTPBadRequest(text="Upload a PDF or Word file")
    content = await part.read(decode=False)
    path = profile_mod.set_resume(part.filename, bytes(content))
    return web.json_response({"resume": path.name})


async def view_resume(request):
    """The saved PDF itself, shown in the browser's own viewer. Browsers can only
    download Word files, so those have no preview."""
    path = profile_mod.resume_path()
    if not path or path.suffix.lower() != ".pdf":
        raise web.HTTPNotFound(text="No PDF resume saved")
    return web.Response(body=path.read_bytes(), content_type="application/pdf",
                        headers={"Content-Disposition": f"inline; filename*=UTF-8''{quote(path.name)}"})


async def read_resume(request):
    try:
        found = await answers.profile_from_resume()
    except llm.LLMError as e:
        return web.json_response({"error": str(e)}, status=502)
    profile_mod.save(found)
    return web.json_response({"found": sorted(found)})


async def open_browser(request):
    """Show the autofill Chrome window, e.g. to sign in somewhere ahead of time."""
    try:
        await request.app[ENGINE].show_browser()
    except Stop as s:
        return web.json_response({"error": s.message}, status=502)
    return web.json_response({"ok": True})


async def use_chrome(request):
    """Switch between your own Chrome (given its extension's token) and the
    separate window (given nothing)."""
    engine, text = request.app[ENGINE], str((await request.json()).get("token", ""))
    if any(engine.busy(j) for j in engine.tasks):
        return web.json_response({"error": "Wait for the current form to finish filling first"}, status=409)
    before, token = own_chrome.load(), own_chrome.clean_token(text)
    if not text.strip():
        await engine.disconnect()
        own_chrome.clear()
        return web.json_response({"ok": True})
    profile = own_chrome.find_profile()
    if not token or not profile:
        return web.json_response({"error": "That doesn\u2019t look like the token. Click the extension\u2019s icon and copy it again" if profile
                                  else "Install the Playwright Extension in Chrome first"}, status=400)
    own_chrome.save(token, profile)
    try:
        await engine.try_own()
    except Stop:
        own_chrome.save(**before) if before else own_chrome.clear()
        return web.json_response({"error": "Chrome didn\u2019t accept that token. Copy it again from the extension\u2019s page"}, status=502)
    return web.json_response({"ok": True, "account": own_chrome.describe(profile)})


async def forget(request):
    request.app[STORE].forget((await request.json()).get("question", ""))
    return web.json_response({"ok": True})


# -------------------------------------------------------------------- alerts

async def refresh_feed(app) -> None:
    await asyncio.to_thread(app[FEED].refresh)


async def get_alerts(request):
    """Exactly what the bot posted in Discord, newest first."""
    feed = request.app[FEED]
    if time.time() - feed.checked > FEED_MAX_AGE:
        feed.checked = time.time()
        background(request.app, refresh_feed(request.app))
    version = str(feed.version)
    same = request.query.get("v") == version
    return web.json_response({"v": version, "synced": feed.synced} | ({} if same else {"roles": feed.rows}))


async def preview(request):
    """A posting's description, without adding it to the queue."""
    url = request.query.get("u", "")
    if urlparse(url).scheme not in ("http", "https"):
        raise web.HTTPBadRequest(text="That link isn't a web address")
    d = await read_posting(request.app, job_id(url), url, request.query.get("c", "")[:200], request.query.get("t", "")[:300])
    return web.json_response({k: d[k] for k in ("url", "host", "description", "closed", "why")} | {"pay": pay.find(d["description"])})


async def add(request):
    body = await request.json()
    url = str(body.get("url", ""))
    if urlparse(url).scheme not in ("http", "https"):
        raise web.HTTPBadRequest(text="That link isn't a web address")
    job = await add_job(request.app, url, str(body.get("company", "")), str(body.get("title", "")))
    if body.get("start") and job["status"] in ("opened", "error"):
        request.app[ENGINE].start(job["id"])
    return web.json_response({"id": job["id"]})


def static(name: str, kind: str):
    async def handler(_):
        return web.Response(text=(WEB / name).read_text("utf-8"), content_type=kind)
    return handler


async def check_claude(app) -> None:
    """Once per install, prove Claude answers from here: a background program
    may not have the same access to your sign-in that a Terminal window has."""
    if config.CLAUDE_CHECK.exists():
        return
    schema = {"type": "object", "additionalProperties": False, "required": ["reply"], "properties": {"reply": {"type": "string"}}}
    try:
        await llm.ask("Reply in the schema.", "Say ok", schema)
        verdict = "ready"
    except llm.LLMError as e:
        verdict = str(e)
    log.info("Claude check: %s", verdict)
    config.CLAUDE_CHECK.write_text(verdict, "utf-8")


async def watch_submissions(app) -> None:
    while True:
        await asyncio.sleep(4)
        try:
            await app[ENGINE].notice_submitted()
        except Exception:
            log.exception("Checking for submitted applications failed")


async def on_start(app) -> None:
    app[STORE].purge()
    background(app, watch_submissions(app))
    background(app, check_claude(app))
    background(app, read_ahead(app))


async def on_stop(app) -> None:
    await app[BROWSER].close()


def make_app() -> web.Application:
    config.ensure_home()
    app = web.Application(middlewares=[protect], client_max_size=12 * 1024 * 1024)
    app[TASKS] = set()
    app[FEED] = alerts.Feed()
    app[READING] = {}
    app[BROWSER] = reader.Browser()
    app.on_cleanup.append(on_stop)
    app[STORE] = Store()
    app[ENGINE] = Engine(app[STORE])
    app.add_routes([
        web.get("/", static("index.html", "text/html")),
        web.get("/app.js", static("app.js", "text/javascript")),
        web.get("/app.css", static("app.css", "text/css")),
        web.get("/open", open_job),
        web.get("/api/state", state),
        web.get("/api/job/{id}", get_job),
        web.post("/api/job/{id}/field", edit_field),
        web.post("/api/job/{id}/do/{action}", act),
        web.post("/api/job/{id}/outcome", set_outcome),
        web.get("/api/profile", get_profile),
        web.post("/api/profile", save_profile),
        web.get("/api/resume", view_resume),
        web.post("/api/resume", upload_resume),
        web.post("/api/resume/read", read_resume),
        web.post("/api/browser", open_browser),
        web.post("/api/chrome", use_chrome),
        web.post("/api/forget", forget),
        web.post("/api/password", shared_password),
        web.post("/api/account/copy", copy_password),
        web.get("/api/alerts", get_alerts),
        web.get("/api/preview", preview),
        web.post("/api/add", add),
    ])
    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    print(f"Autofill dashboard: http://localhost:{config.PORT}", flush=True)
    app = make_app()
    app.on_startup.append(on_start)
    web.run_app(app, host="127.0.0.1", port=config.PORT, print=None)


if __name__ == "__main__":
    main()
