"""Server protection and queue tests (no browser, no network)."""

import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("AUTOFILL_HOME", tempfile.mkdtemp(prefix="autofill-test-"))

from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

from autofill import answers, config, llm, postings, profile as profile_mod, server  # noqa: E402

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

    async def test_other_sites_cannot_read_or_act(self):
        self.assertEqual((await self.client.get("/api/profile", headers={"Host": "evil.com:8765"})).status, 403)
        self.assertEqual((await self.client.post("/api/profile", headers=H, json={})).status, 403)
        self.assertEqual((await self.client.post("/api/profile", headers=W | {"Origin": "https://evil.com"}, json={})).status, 403)
        self.assertEqual((await self.client.post("/api/profile", headers=W | {"Origin": f"http://{H['Host']}"}, json={})).status, 200)

    async def test_discord_link_queues_but_never_starts_filling(self):
        with mock.patch.object(self.app[server.ENGINE], "start") as start:
            r = await self.client.get("/open", params={"u": "https://jobs.example.com/1?utm_source=x", "c": "Acme", "t": "Intern"},
                                      headers=H, allow_redirects=False)
            self.assertEqual(r.status, 303)
            jid = r.headers["Location"].split("=")[1]
            start.assert_not_called()
        jobs = (await (await self.client.get("/api/state", headers=H)).json())["jobs"]
        self.assertEqual([(j["id"], j["company"], j["status"]) for j in jobs], [(jid, "Acme", "opened")])

    async def test_bad_links_refused(self):
        for u in ("javascript:alert(1)", "file:///etc/passwd", "", "https://"):
            self.assertEqual((await self.client.get("/open", params={"u": u}, headers=H, allow_redirects=False)).status, 400, u)

    async def test_no_removes_and_same_link_brings_back(self):
        q = {"u": "https://jobs.example.com/2", "c": "Acme", "t": "Intern"}
        jid = (await self.client.get("/open", params=q, headers=H, allow_redirects=False)).headers["Location"].split("=")[1]
        await self.client.post(f"/api/job/{jid}/do/no", headers=W, json={})
        store = self.app[server.STORE]
        self.assertEqual(store.get(jid)["status"], "skipped")
        await self.client.get("/open", params=q, headers=H, allow_redirects=False)
        self.assertEqual(store.get(jid)["status"], "opened")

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
