"""The private dashboard: python -m autofill.server, then http://localhost:8765

Listens on this Mac only. Because it holds personal data and can act in a
signed-in browser, every request must carry a known Host (stops DNS rebinding)
and every change must carry a custom header other websites can't send."""

import asyncio
import json
import logging
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

from aiohttp import web

import bot
import sources

from . import answers, config, llm, postings, profile as profile_mod
from .engine import Engine, Stop
from .store import Store, job_id

log = logging.getLogger("server")
WEB = Path(__file__).parent / "web"
BROWSE_MAX_AGE = 20 * 60
STORE, ENGINE, BROWSE, TASKS = (web.AppKey(n, object) for n in ("store", "engine", "browse", "tasks"))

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
    resp = await handler(request)
    resp.headers.update({"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff",
                         "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})
    return resp


def summary(job: dict) -> dict:
    return {k: job.get(k) for k in ("id", "url", "company", "title", "status", "message", "added", "updated", "locations")} | {
        "host": urlparse(job["url"]).netloc, "ats": postings.parse(job["url"])["ats"]}


def job_or_404(request) -> dict:
    job = request.app[STORE].get(request.match_info["id"])
    if not job:
        raise web.HTTPNotFound(text="No such job")
    return job


async def open_job(request):
    """Where the Discord link lands: queue the job and show it."""
    url = request.query.get("u", "").strip()
    parts = urlparse(url)
    if parts.scheme not in ("http", "https") or not parts.netloc or len(url) > 2000:
        raise web.HTTPBadRequest(text="That link isn't a web address")
    job = await add_job(request.app, url, request.query.get("c", ""), request.query.get("t", ""))
    raise web.HTTPSeeOther(f"/#job={job['id']}")


def background(app, coro) -> None:
    task = asyncio.create_task(coro)
    app[TASKS].add(task)  # keep a reference or it can be garbage-collected
    task.add_done_callback(app[TASKS].discard)


async def add_job(app, url: str, company: str, title: str) -> dict:
    url = (await asyncio.to_thread(sources.resolve_redirect, {"url": url, "normalized_url": ""}))["url"]
    job = app[STORE].add(url, company[:200] or postings.company_from(url), title[:300] or "Internship")
    if not job.get("looked_up"):
        background(app, look_up(app, job))
    return job


async def look_up(app, job: dict) -> None:
    d = await asyncio.to_thread(postings.details, job["url"], job["company"])
    text = re.sub(r"[ \t]*\n\s*\n\s*", "\n\n", d.get("description") or "").strip()
    changes = {"looked_up": True, "description": text, "closed": bool(d.get("closed"))}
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
        "description": job.get("description", ""), "closed": job.get("closed", False), "looked_up": job.get("looked_up", False),
        "fields": job.get("fields") or [], "cost": job.get("cost") or 0,
        "tab_open": bool((p := request.app[ENGINE].pages.get(job["id"])) and not p.is_closed())})


async def act(request):
    job, action = job_or_404(request), request.match_info["action"]
    store, engine, jid = request.app[STORE], request.app[ENGINE], job["id"]
    if action in ("yes", "refill"):
        if action == "refill" and not engine.busy(jid):
            await engine.close(jid)
        engine.start(jid)
    elif action == "continue":
        engine.start(jid, resume=True)
    elif action == "stop":
        engine.cancel(jid)
        store.set(jid, status="needs_you", message="Stopped. The tab is still open")
    elif action == "no":
        engine.cancel(jid)
        await engine.close(jid)
        store.set(jid, status="skipped", message="")
    elif action == "submitted":
        store.set(jid, status="submitted", message="")
    elif action == "reopen":
        store.set(jid, status="opened", message="")
    elif action == "show":
        if not await engine.show(jid):
            return web.json_response({"error": "That tab was closed. Press Fill again to reopen it"}, status=409)
    else:
        raise web.HTTPNotFound()
    return web.json_response({"ok": True})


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
    resume = profile_mod.resume_path()
    return web.json_response({
        "values": profile_mod.load(), "resume": resume.name if resume else None,
        "fields": [dict(zip(("key", "label", "group", "choices"), f)) for f in profile_mod.FIELDS],
        "answers": list(request.app[STORE].answers().values())})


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


async def forget(request):
    request.app[STORE].forget((await request.json()).get("question", ""))
    return web.json_response({"ok": True})


# ------------------------------------------------------------------- browse

def _live_roles() -> list[dict]:
    """Every currently open role that would earn a star in Discord."""
    roles = []
    for m in bot.find_matches(sources.fetch_all()):
        if m["is_target"]:
            roles.append({"company": m["company"], "title": m["title"], "url": m["url"], "locations": m["locations"][:6],
                          "posted": m["date_posted"] or 0, "direct": bool(m.get("board"))})
    return sorted(roles, key=lambda r: -r["posted"])


async def refresh_browse(app) -> None:
    cache = app[BROWSE]
    if cache.get("busy"):
        return
    cache["busy"] = True
    try:
        roles = await asyncio.to_thread(_live_roles)
        if roles:
            cache.update(roles=roles, at=time.time())
            config.BROWSE_CACHE.write_text(json.dumps({"roles": roles, "at": cache["at"]}), "utf-8")
    except Exception:
        log.exception("Browse refresh failed")
    finally:
        cache["busy"] = False


async def browse(request):
    cache = request.app[BROWSE]
    if time.time() - cache.get("at", 0) > BROWSE_MAX_AGE:
        background(request.app, refresh_browse(request.app))
    known = {j["id"]: j["status"] for j in request.app[STORE].list()}
    return web.json_response({
        "at": cache.get("at", 0), "busy": cache.get("busy", False) or not cache.get("at"),
        "roles": [r | {"status": known.get(job_id(r["url"]))} for r in cache.get("roles", [])]})


async def browse_add(request):
    body = await request.json()
    url = str(body.get("url", ""))
    if urlparse(url).scheme not in ("http", "https"):
        raise web.HTTPBadRequest(text="That link isn't a web address")
    job = await add_job(request.app, url, str(body.get("company", "")), str(body.get("title", "")))
    return web.json_response({"id": job["id"]})


def static(name: str, kind: str):
    async def handler(_):
        return web.Response(text=(WEB / name).read_text("utf-8"), content_type=kind)
    return handler


def make_app() -> web.Application:
    config.ensure_home()
    app = web.Application(middlewares=[protect], client_max_size=12 * 1024 * 1024)
    app[TASKS] = set()
    app[STORE] = Store()
    app[ENGINE] = Engine(app[STORE])
    try:
        app[BROWSE] = json.loads(config.BROWSE_CACHE.read_text("utf-8"))
    except (OSError, ValueError):
        app[BROWSE] = {}
    app.add_routes([
        web.get("/", static("index.html", "text/html")),
        web.get("/app.js", static("app.js", "text/javascript")),
        web.get("/app.css", static("app.css", "text/css")),
        web.get("/open", open_job),
        web.get("/api/state", state),
        web.get("/api/job/{id}", get_job),
        web.post("/api/job/{id}/field", edit_field),
        web.post("/api/job/{id}/do/{action}", act),
        web.get("/api/profile", get_profile),
        web.post("/api/profile", save_profile),
        web.post("/api/resume", upload_resume),
        web.post("/api/resume/read", read_resume),
        web.post("/api/browser", open_browser),
        web.post("/api/forget", forget),
        web.get("/api/browse", browse),
        web.post("/api/browse/add", browse_add),
    ])
    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    print(f"Autofill dashboard: http://localhost:{config.PORT}", flush=True)
    web.run_app(make_app(), host="127.0.0.1", port=config.PORT, print=None)


if __name__ == "__main__":
    main()
