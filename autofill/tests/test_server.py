"""Server protection and queue tests (no browser, no network)."""

import asyncio
import json
import os
import tempfile
import time
import unittest
from unittest import mock
from urllib.parse import parse_qsl

import requests

os.environ.setdefault("AUTOFILL_HOME", tempfile.mkdtemp(prefix="autofill-test-"))

from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

from autofill import alerts, answers, config, llm, own_chrome, postings, profile as profile_mod, server  # noqa: E402
from autofill.store import job_id  # noqa: E402

H = {"Host": f"localhost:{config.PORT}"}
W = H | {"X-Autofill": "1"}


class ServerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        config.ensure_home()
        config.DB_FILE.unlink(missing_ok=True)
        p = mock.patch.object(postings, "details", return_value={"title": "SWE Intern", "locations": ["NYC"], "description": "Hi"})
        p.start()
        self.addCleanup(p.stop)
        self.app = server.make_app()
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.app[server.STORE].db.close()

    async def test_connecting_your_own_chrome(self):
        connect = lambda body, headers=W: self.client.post("/api/chrome", headers=headers, json=body)  # noqa: E731
        self.assertEqual((await connect({"token": "abcdef12345"}, H)).status, 403, "other sites can't change it")
        engine = self.app[server.ENGINE]
        with mock.patch.object(own_chrome, "find_profile", return_value="Profile 8"), mock.patch.object(engine, "try_own") as trial:
            self.assertEqual((await connect({"token": "not a token"})).status, 400)
            trial.side_effect = server.Stop("error", "no")
            self.assertEqual((await connect({"token": "abcdef12345"})).status, 502)
            self.assertIsNone(own_chrome.load(), "a token that doesn't work isn't kept")
            trial.side_effect = None
            self.assertEqual((await connect({"token": "abcdef12345"})).status, 200)
            page = await (await self.client.get("/api/profile", headers=H)).text()
            self.assertTrue(json.loads(page)["chrome"]["on"])
            self.assertNotIn("abcdef12345", page, "the token never comes back out")
            self.assertEqual((await connect({"token": ""})).status, 200)
        self.assertIsNone(own_chrome.load())

    async def test_other_sites_cannot_read_or_act(self):
        self.assertEqual((await self.client.get("/api/profile", headers={"Host": "evil.com:8765"})).status, 403)
        self.assertEqual((await self.client.post("/api/profile", headers=H, json={})).status, 403)
        self.assertEqual((await self.client.post("/api/profile", headers=W | {"Origin": "https://evil.com"}, json={})).status, 403)
        self.assertEqual((await self.client.post("/api/profile", headers=W | {"Origin": f"http://{H['Host']}"}, json={})).status, 200)

    async def test_discord_link_shows_the_job_but_changes_nothing(self):
        # Any website can send the browser to /open, so it must not touch the queue.
        sent = {"u": "https://jobs.example.com/1?a=b&c=50%25#x/y", "c": "A&B + Co=", "t": "Intern (R/D) 100% é?#"}
        r = await self.client.get("/open", params=sent, headers=H, allow_redirects=False)
        self.assertEqual(r.status, 303)
        page, _, about = r.headers["Location"].partition("?")
        self.assertEqual(page, "/#new/" + job_id(sent["u"]))
        self.assertEqual(dict(parse_qsl(about)), sent)
        self.assertEqual(await self.listed(), [])
        postings.details.assert_not_called()

    async def test_other_sites_cannot_add_jobs(self):
        body = {"url": "https://jobs.example.com/1"}
        self.assertEqual((await self.client.post("/api/add", headers=H, json=body)).status, 403)
        self.assertEqual((await self.client.post("/api/add", headers=W | {"Origin": "https://evil.com"}, json=body)).status, 403)
        self.assertEqual(await self.listed(), [])

    async def test_bad_links_refused(self):
        for u in ("javascript:alert(1)", "file:///etc/passwd", "", "https://"):
            self.assertEqual((await self.client.get("/open", params={"u": u}, headers=H, allow_redirects=False)).status, 400, u)

    async def queue(self, url, **extra):
        r = await self.client.post("/api/add", headers=W, json={"url": url, "company": "Acme", "title": "Intern"} | extra)
        return (await r.json())["id"]

    async def do(self, jid, action):
        await self.client.post(f"/api/job/{jid}/do/{action}", headers=W, json={})

    async def listed(self):
        return [(j["id"], j["status"]) for j in (await (await self.client.get("/api/state", headers=H)).json())["jobs"]]

    async def test_removed_jobs_disappear_and_can_be_undone(self):
        store = self.app[server.STORE]
        jid = await self.queue("https://jobs.example.com/2")
        store.set(jid, status="ready")
        with mock.patch.object(server, "UNDO_SECONDS", 0.05):
            await self.do(jid, "remove")
            self.assertEqual(await self.listed(), [])
            await self.do(jid, "undo")
            self.assertEqual(await self.listed(), [(jid, "ready")])
            await asyncio.sleep(0.1)
            self.assertEqual(await self.listed(), [(jid, "ready")], "undo must cancel the deletion")
            await self.do(jid, "remove")
            await asyncio.sleep(0.1)
        self.assertIsNone(store.get(jid), "nothing is kept about a removed job")
        self.assertEqual(await self.queue("https://jobs.example.com/2"), jid)

    async def test_stopping_removes_too(self):
        engine, never = self.app[server.ENGINE], asyncio.Event()
        with mock.patch.object(engine, "_run", lambda *_: never.wait()):
            jid = await self.queue("https://jobs.example.com/4", start=True)
            self.assertEqual(await self.listed(), [(jid, "queued")])
            await self.do(jid, "remove")
            await asyncio.sleep(0)
            self.assertEqual((await self.listed(), engine.busy(jid)), ([], False))
            await self.do(jid, "undo")
            self.assertEqual(await self.listed(), [(jid, "opened")])

    async def test_alerts_are_the_discord_list_newest_first(self):
        at = 1_797_900_000
        lines = [json.dumps({"msg": str(100 + i), "at": at + i // 2, "company": f"C{i}", "title": "Intern", "url": f"https://x.com/{i}", "locations": [], "star": i == 1})
                 for i in (2, 0, 3, 1, 1)] + ["not json", json.dumps({"msg": "9", "at": at, "company": "Bad", "title": "x", "url": "javascript:alert(1)"}),
                                              json.dumps({"at": at + 9, "company": "Never sent", "title": "x", "url": "https://x.com/9"})]
        reply = mock.Mock(status_code=200, text="\n".join(lines), headers={"ETag": "a"})
        feed = self.app[server.FEED]
        with mock.patch("autofill.alerts.requests.get", return_value=reply):
            feed.refresh()
        with mock.patch.object(feed, "checked", time.time()):
            d = await (await self.client.get("/api/alerts", headers=H)).json()
            self.assertEqual([(r["company"], r["star"]) for r in d["roles"]], [("C3", False), ("C2", False), ("C1", True), ("C0", False)])
            self.assertNotIn("roles", await (await self.client.get("/api/alerts?v=" + d["v"], headers=H)).json())
        with mock.patch("autofill.alerts.requests.get", side_effect=requests.ConnectionError("offline")):
            feed.refresh()
        self.assertEqual(len(feed.rows), 4, "keeps the last good list")
        self.assertEqual(len(alerts.Feed().rows), 4, "and remembers it after a restart")

    async def test_short_link_alert_finds_its_job(self):
        with mock.patch.object(server.sources, "resolve_redirect", return_value={"url": "https://real.example.com/9"}):
            jid = await self.queue("https://go.vansh.nyc/abc")
        job = (await (await self.client.get("/api/state", headers=H)).json())["jobs"][0]
        self.assertEqual((job["url"], job["link"]), ("https://real.example.com/9", job_id("https://go.vansh.nyc/abc")))
        self.assertEqual(await self.queue("https://go.vansh.nyc/abc"), jid)

    async def test_pasted_link_gets_a_company_name(self):
        for url, name in (("https://jobs.ashbyhq.com/ramp/34413cb8-26ed-4f6d-8c59-9d6d9b1a7c3e", "Ramp"),
                          ("https://copart.wd12.myworkdayjobs.com/copart/job/Dallas/Intern_JR1", "Copart"),
                          ("https://careers.airbnb.com/positions/8506861?gh_jid=8506861", "Airbnb"),
                          ("https://jobs.lever.co/some-startup/34413cb8-26ed-4f6d-8c59-9d6d9b1a7c3e", "Some Startup")):
            self.assertEqual(postings.company_from(url), name)

    async def test_site_prefills_are_checked_against_the_profile(self):
        profile_mod.save({"first_name": "Test", "last_name": "Person", "phone": "(415) 555-0132", "email": "t@example.com"})
        f = lambda uid, label, value: {"uid": uid, "kind": "text", "label": label, "value": value, "required": True, "options": []}
        fields = [f("a", "Phone", "+1 4155550132"), f("b", "Email", "wrong@example.com"),
                  f("c", "Current company", "CS 61 B Data Structures"), f("d", "Current title", "Intern")]
        reply = {"answers": [{"id": "c", "values": ["Acme"], "basis": "stated"}, {"id": "d", "values": [], "basis": "unknown"}]}
        with mock.patch.object(llm, "ask", return_value=(reply, 0.0)):
            got, _ = await answers.decide(fields, {"company": "X", "title": "Y"}, {}, {}, "")
        self.assertEqual({k: (v["values"], v["basis"]) for k, v in got.items()}, {
            "a": (["+1 4155550132"], "profile"), "b": (["t@example.com"], "profile"),
            "c": (["Acme"], "stated"), "d": (["Intern"], "prefilled")})

    async def test_cannot_upload_arbitrary_local_files(self):
        store = self.app[server.STORE]
        job = store.add("https://jobs.example.com/3", "Acme", "Intern")
        store.set(job["id"], fields=[{"uid": "f1", "kind": "file", "label": "Transcript", "category": "file"}])
        r = await self.client.post(f"/api/job/{job['id']}/field", headers=W, json={"uid": "f1", "values": ["/etc/passwd"]})
        self.assertEqual(r.status, 400)


if __name__ == "__main__":
    unittest.main()
