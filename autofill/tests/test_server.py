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

from autofill import alerts, answers, config, llm, own_chrome, policy, postings, profile as profile_mod, server  # noqa: E402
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

    async def test_passwords_never_reach_the_page(self):
        post = lambda path, body, headers=W: self.client.post(path, headers=headers, json=body)  # noqa: E731
        self.assertEqual((await post("/api/password", {"password": "my-usual-1"}, H)).status, 403, "other sites can't set it")
        self.assertEqual((await post("/api/password", {"password": "my-usual-1"})).status, 200)
        self.assertEqual((await post("/api/password", {"password": "caf\u00e9"})).status, 400)
        self.app[server.STORE].keep_account("jobs.acme.com", "Acme", "t@example.com", "made")
        server.vault.save("jobs.acme.com", "made-for-acme")
        page = await (await self.client.get("/api/profile", headers=H)).text()
        self.assertTrue(json.loads(page)["shared_password"])
        for word in ("my-usual-1", "made-for-acme"):
            self.assertNotIn(word, page)
        with mock.patch.object(server.subprocess, "run") as run:
            reply = await post("/api/account/copy", {"site": "jobs.acme.com"})
            self.assertEqual((reply.status, run.call_args.kwargs["input"]), (200, "made-for-acme"))
            self.assertNotIn("made-for-acme", await reply.text())
            self.assertEqual((await post("/api/account/copy", {"site": server.vault.SHARED})).status, 404, "only listed accounts")
        self.assertEqual((await post("/api/password", {"password": ""})).status, 200)
        self.assertEqual(server.vault.load(server.vault.SHARED), "")

    async def test_postings_are_read_once_and_kept(self):
        ask = lambda u, **h: self.client.get("/api/preview", params={"u": u, "c": "Acme", "t": "SWE Intern"}, headers=H | h)  # noqa: E731
        self.assertEqual((await ask("https://a.com/1", **{"Sec-Fetch-Site": "cross-site"})).status, 403, "other sites can't have pages read")
        postings.details.assert_not_called()
        for r in await asyncio.gather(*(ask("https://a.com/1") for _ in range(4))):
            self.assertEqual((await r.json())["description"], "Hi")
        self.assertEqual(postings.details.call_count, 1)
        self.assertEqual(self.app[server.READING], {})
        added = await (await self.client.post("/api/add", headers=W, json={"url": "https://a.com/1", "company": "Acme", "title": "SWE Intern"})).json()
        await asyncio.gather(*self.app[server.TASKS])
        self.assertEqual((await (await self.client.get(f"/api/job/{added['id']}", headers=H)).json())["description"], "Hi")
        self.assertEqual(postings.details.call_count, 1, "saving it uses what was already read")

    async def test_pages_that_gave_nothing_are_tried_again_later(self):
        store, link = self.app[server.STORE], job_id("https://a.com/2")
        postings.details.return_value = {"render": True, "why": "busy"}
        with mock.patch.object(self.app[server.BROWSER], "read", return_value={"why": "blocked"}) as browser:
            for _ in range(2):
                d = await (await self.client.get("/api/preview", params={"u": "https://a.com/2"}, headers=H)).json()
                self.assertEqual((d["description"], d["why"]), ("", "blocked"))
            self.assertEqual(browser.call_count, 1)
            store.db.execute("UPDATE postings SET at=at-61")
            postings.details.return_value = {"description": "Back up"}
            d = await (await self.client.get("/api/preview", params={"u": "https://a.com/2"}, headers=H)).json()
        self.assertEqual((d["description"], store.posting(link)["tries"]), ("Back up", 2))

    async def test_other_sites_cannot_read_or_act(self):
        self.assertEqual((await self.client.get("/api/profile", headers={"Host": "evil.com:8765"})).status, 403)
        self.assertEqual((await self.client.post("/api/profile", headers=H, json={})).status, 403)
        self.assertEqual((await self.client.post("/api/profile", headers=W | {"Origin": "https://evil.com"}, json={})).status, 403)
        self.assertEqual((await self.client.post("/api/profile", headers=W | {"Origin": f"http://{H['Host']}"}, json={})).status, 200)

    async def test_resume_preview_opens_instead_of_downloading(self):
        self.addCleanup(lambda: [f.unlink() for f in config.FILES_DIR.glob("resume/*")])
        profile_mod.set_resume("My R\u00e9sum\u00e9.pdf", b"%PDF-1.4 mine")
        r = await self.client.get("/api/resume", headers=H)
        self.assertEqual((r.status, r.content_type, await r.read()), (200, "application/pdf", b"%PDF-1.4 mine"))
        self.assertTrue(r.headers["Content-Disposition"].startswith("inline"))
        self.assertEqual((await self.client.get("/api/resume", headers={"Host": "evil.com"})).status, 403)
        profile_mod.set_resume("Resume.docx", b"word")
        self.assertEqual((await self.client.get("/api/resume", headers=H)).status, 404)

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

    async def test_application_status(self):
        jid = await self.queue("https://jobs.example.com/5")
        put = lambda outcome, headers=W: self.client.post(f"/api/job/{jid}/outcome", headers=headers, json={"outcome": outcome})  # noqa: E731
        self.assertEqual((await put("Rejected")).status, 400, "not applied yet")
        await self.do(jid, "submitted")
        self.assertEqual((await put("Rejected", H)).status, 403)
        self.assertEqual((await put("<b>")).status, 400)
        self.assertEqual((await put("Rejected")).status, 200)
        job = (await (await self.client.get("/api/state", headers=H)).json())["jobs"][0]
        self.assertEqual((job["status"], job["outcome"]), ("submitted", "Rejected"))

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



class CommonQuestions(unittest.IsolatedAsyncioTestCase):
    """The questions Workday forms repeat, answered from Profile."""

    def setUp(self):
        config.ensure_home()
        config.PROFILE_FILE.unlink(missing_ok=True)
        self.addCleanup(config.PROFILE_FILE.unlink, missing_ok=True)

    async def ask(self, label, options=(), kind="radio", value="", fields=(), **profile):
        """(values, note, what the model was told) for one question."""
        profile_mod.save({"first_name": "Test", "last_name": "Person"} | profile)
        seen = []

        async def model(system, prompt, schema, effort="low"):
            seen.extend(json.loads(prompt.split("<questions>\n")[1].split("\n</questions>")[0]))
            return {"answers": []}, 0
        f = {"uid": "f1", "kind": kind, "label": label, "name": "", "required": True, "value": value, "options": list(options)}
        with mock.patch.object(llm, "ask", model):
            out, _ = await answers.decide([f], {"company": "Acme", "title": "SWE Intern", "fields": list(fields)}, {}, {}, "")
        return out["f1"]["values"], out["f1"]["note"], seen

    async def test_criminal_history(self):
        q = "Have you ever been convicted of a felony? (A record will not necessarily disqualify you.)"
        self.assertEqual(await self.ask(q, ["Yes", "No"], criminal="No"), (["No"], "", []))
        values, note, _ = await self.ask(q, ["Yes", "No"], criminal="")
        self.assertEqual(values, [])
        self.assertIn("Ever convicted", note)
        # Reversed wording, and agreeing to a check, must not get a blind No.
        for q in ("Can you confirm you have not been convicted of a crime?", "Have you never been convicted of a felony?"):
            values, _, seen = await self.ask(q, ["Yes", "No"], criminal="No")
            self.assertEqual((values, seen[0]["their_answer"]), ([], "Ever convicted of a crime or felony?: No"))
        _, _, seen = await self.ask("Do you consent to a criminal background check?", ["Yes", "No"], criminal="No", background_check="Yes")
        self.assertEqual(seen[0]["their_answer"], "OK with background and reference checks?: Yes")

    async def test_certify_is_ticked_unless_it_is_about_ai(self):
        long = "I certify that everything here is true. " + "A criminal record, race or pay history will be handled fairly. " * 4
        for q in ("I certify that my answers are true", long):
            self.assertEqual((await self.ask(q, kind="checkbox", accept_terms=True))[0], ["Yes"])
        for q in ("I certify that I did not use AI to write this", "I understand the use of artificial intelligence (AI) is not permitted"):
            self.assertEqual((await self.ask(q, kind="checkbox", accept_terms=True))[0], [])
        self.assertEqual((await self.ask("Signature", kind="text", accept_terms=True))[0], [])
        self.assertEqual((await self.ask("Signature", kind="text", sign_name=True))[0], ["Test Person"])

    async def test_heard_from_is_the_company_then_a_job_board(self):
        q = "How Did You Hear About Us?"
        for options, want in ((["LinkedIn", "Career Fair", "Job Board", "Company Website"], "Company Website"),
                              (["Job Board", "Acme Careers"], "Acme Careers"), (["University Careers Portal", "Indeed", "Job Board"], "Job Board"),
                              (["Employee Referral", "LinkedIn", "Other"], "Other"), (["LinkedIn", "Event"], "LinkedIn"),
                              (["Grace Hopper", "Women in CS Club", "Career Fair", "Handshake"], "Handshake"),
                              (["Professor", "University event", "Advertisement"], "Advertisement")):
            self.assertEqual((await self.ask(q, options))[0], [want])
            self.assertEqual((await self.ask(q, options))[2], [], "no need to ask the model")
        self.assertEqual((await self.ask(q, ["Employee Referral", "Career Fair", "ACM Club"]))[0], [])
        for other in ("Where did you find this job posting?", "Where did you originally hear about this role?", "How did you find out about Acme?", "How did you learn about this opportunity?"):
            self.assertEqual((await self.ask(other, ["Career Fair", "LinkedIn"]))[0], ["LinkedIn"], other)
        for other in ("Where do you see yourself in 5 years?", "How did you learn to code?", "How did you find a solution to a hard bug?"):
            self.assertNotEqual(policy.classify({"label": other, "kind": "text"})[0], "source", other)
        self.assertEqual((await self.ask(q, kind="text"))[0], ["Acme careers page"])
        self.assertNotIn("Acme careers page", (await self.ask("If you picked Referral for how did you hear, who?", kind="text"))[0])

    async def test_family_conflicts_and_deadlines_are_always_no(self):
        for q in ("Have your parents ever worked here?", "Has your mother or father ever been employed by Acme Inc.?", "Do you have any relatives who work at Acme?",
                  "Are you related to anyone at the company? If so, please explain.", "Do you know anyone who works at Acme?",
                  "Do you have any conflicts of interest?", "Do you have any scheduling conflicts during the internship?",
                  "Do you have any other offers or deadlines we should consider?", "Are there any upcoming deadlines we should be aware of?",
                  "Do you have any deadlines for other internships?", "Have you been referred by an Acme employee? If so, please confirm their name and how you know them."):
            for kind, options in (("radio", ["Yes", "No"]), ("listbox", []), ("text", [])):
                self.assertEqual(await self.ask(q, options, kind), (["No"], "", []), q)
        self.assertEqual((await self.ask("Please list any offer deadlines", kind="text"))[0], ["None"])
        self.assertEqual((await self.ask("If yes, please name the relatives", kind="text"))[0], ["N/A"])

    async def test_no_is_not_given_where_it_would_be_wrong(self):
        for q in ("Are you free of any conflicts of interest?", "Do you agree to disclose any conflict of interest?", "Can you work the full summer without any conflicts?",
                  "Are you able to meet tight deadlines?", "Did either of your parents complete a four-year degree?", "Have you ever worked for our parent company?",
                  "Do you have no other offers?", "Are you comfortable with deadlines?", "Tell us about a time you had any conflict on a team"):
            self.assertEqual((await self.ask(q, ["Yes", "No"]))[0], [], q)

    async def test_college_dates(self):
        import calendar
        me = {"education_start": "9 2025", "graduation": "12 2028"}
        names = list(calendar.month_name)[1:]
        profile_mod.save({"first_name": "Test", "last_name": "Person"} | me)

        async def fill(*rows):
            fields = [{"uid": str(i), "required": False, "value": "", "options": []} | dict(zip(("label", "kind", "name", "options", "value"), r)) for i, r in enumerate(rows)]
            async def model(*_a, **_k):
                return {"answers": []}, 0
            with mock.patch.object(llm, "ask", model):
                out, _ = await answers.decide(fields, {"company": "Acme", "title": "SWE Intern"}, {}, {}, "")
            return [(out[f["uid"]]["values"] or [""])[0] for f in fields]
        # Greenhouse, then its months as numbers or short names
        self.assertEqual((await fill(("School", "combobox", "school--0"), ("Start date month", "combobox", "start-month--0", names), ("Start date year", "text", "start-year--0"),
                                     ("End date month", "combobox", "end-month--0", names), ("End date year", "text", "end-year--0")))[1:], ["September", "2025", "December", "2028"])
        for style, want in ((lambda i: str(i), "9"), (lambda i: f"{i:02}", "09"), (lambda i: calendar.month_abbr[i], "Sep"), (lambda i: f"{i:02} - {calendar.month_name[i]}", "09 - September")):
            self.assertEqual((await fill(("School", "text"), ("Start month", "select", "", [style(i) for i in range(1, 13)])))[1], want)
        # Workday: a job, then college. The site's own wrong guess is replaced.
        self.assertEqual(await fill(("Company", "text", "companyName"), ("From \u2014 Month", "text", "workExperience-9--startDate-dateSectionMonth-input"), ("From \u2014 Year", "text", "workExperience-9--startDate-dateSectionYear-input"),
                                    ("School or University", "text", "schoolName"), ("From \u2014 Year", "text", "education-18--firstYearAttended-dateSectionYear-input"),
                                    ("To (Actual or Expected) \u2014 Year", "text", "education-18--lastYearAttended-dateSectionYear-input", [], "2027")), ["", "", "", "", "2025", "2028"])
        self.assertEqual((await fill(("School", "text"), ("From \u2014 Month", "text"), ("From \u2014 Year", "text"), ("To \u2014 Month", "text"), ("To \u2014 Year", "text")))[1:], ["09", "2025", "12", "2028"])
        self.assertEqual((await fill(("School", "text"), ("Start date", "text"), ("End date (MM/YYYY)", "text")))[1:], ["09/2025", "12/2028"])
        self.assertEqual(await fill(("When do you expect to graduate?", "text"), ("Expected graduation date", "select", "", ["May 2028", "December 2028", "May 2029"]), ("Graduation year", "text")),
                         ["December 2028", "December 2028", "2028"])
        # Not college dates
        self.assertEqual(await fill(("Start date", "text"), ("What is your earliest start date?", "text"), ("Company", "text"), ("Start date year", "text"), ("High school graduation year", "text"),
                                    ("Certification", "text"), ("End date", "text"), ("Are you willing to relocate after graduation?", "text")), [""] * 8)
        self.assertEqual((await fill(("School", "text"), ("Start date year", "text"), ("School", "text"), ("Start date year", "text")))[1::2], ["2025", ""], "only the first school is yours")
        for text in ("9 2025", "09/2025", "2025-09", "Sept. 2025", "September 2025"):
            self.assertEqual(policy.month_year(text), (9, 2025))
        self.assertIsNone(policy.month_year("Yes"))

    def test_visa_questions_are_never_taken_for_family_ones(self):
        q = "Will you now or in the future require sponsorship for employment visa status (e.g., H-1B visa status, spouse visa, etc)?"
        self.assertEqual(policy.classify({"label": q, "kind": "listbox"})[0], "eligibility")

    async def test_follow_ups_match_the_answer_above(self):
        profile_mod.save({"first_name": "Test", "last_name": "Person"})
        f = lambda uid, label, kind="text", options=(), required=True: {"uid": uid, "kind": kind, "label": label, "name": "", "required": required, "value": "", "options": list(options)}  # noqa: E731
        fields = [f("a", "Do your parents work here?", "radio", ["Yes", "No"]), f("b", "If yes, please explain", "textarea"), f("c", "If yes, who?", required=False),
                  f("d", "How did you hear about us?", "select", ["Referral", "Other"]), f("e", "If other, please specify")]
        out, _ = await answers.decide(fields, {"company": "Acme", "title": "SWE Intern"}, {}, {}, "")
        self.assertEqual([out[k]["values"] for k in "abcde"], [["No"], ["N/A"], [], ["Other"], ["Acme careers page"]])

    async def test_talent_communities_get_a_no(self):
        asml = ("By selecting yes, you confirm that you want to join the ASML Global Talent Community and you\u2019ve read and understood "
                "the terms and benefits of the ASML Global Talent Community and Privacy Notice for Applicants:")
        for q in (asml, "We\u2019re offering you a unique opportunity to join the ASML Global Talent Community. " + asml, "Would you like to join our talent network?", "Talent Community"):
            for options in (["Yes", "No"], ["I agree", "I do not agree"], ["Yes, sign me up", "No, thank you"]):
                self.assertEqual((await self.ask(q, options, "listbox", accept_terms=True))[0], [options[1]], q)
            self.assertEqual((await self.ask(q, kind="checkbox", accept_terms=True))[0], [], "left unticked")
            self.assertEqual((await self.ask(q, kind="checkbox", value="Yes"))[0], ["No"], "unticked if the site ticked it")
            self.assertEqual((await self.ask(q, kind="listbox", value="Yes"))[0], ["No"], "changed if the site chose Yes")
        self.assertEqual((await self.ask(asml, kind="listbox", value="Yes", fields=[{"uid": "f1"}]))[0], ["Yes"], "your own change stays")
        self.assertEqual((await self.ask(asml, ["Yes"], "listbox"))[0], [])
        self.assertEqual((await self.ask("Would you like to opt out of joining our talent community?", ["Yes", "No"]))[0], [])

    async def test_highest_education(self):
        q, bs = "What is your highest level of education?", "Bachelor\u2019s degree"
        for options, want in ((["High School", "Associate\u2019s degree", bs, "Master\u2019s degree"], bs), (["HS", "Bachelors", "Masters"], "Bachelors"),
                              (["Bachelor of Arts", "Bachelor of Science", "MS"], "Bachelor of Science"), (["BS/BA", "MS", "PhD"], "BS/BA"),
                              ([bs, "Bachelor\u2019s degree (in progress)"], "Bachelor\u2019s degree (in progress)"),
                              (["Some college", "4-year degree", "Graduate degree"], "4-year degree")):
            self.assertEqual((await self.ask(q, options, "listbox", degree="Bachelor of Science", enrolled="Yes"))[0], [want])
        self.assertEqual((await self.ask(q, kind="listbox"))[0], ["Bachelor's degree"], "choices that couldn't be read yet")
        self.assertEqual((await self.ask(q, kind="text"))[0], ["Bachelor's degree (in progress)"])
        # A finished degree is a different question, with its own answer.
        values, _, _ = await self.ask("Highest level of education completed", ["High School Diploma", bs], education_done="High school diploma or GED")
        self.assertEqual(values, ["High School Diploma"])
        for other in ("What was the major of your highest degree?", "Name of the school for your highest degree"):
            self.assertEqual((await self.ask(other, kind="text"))[0], [], other)

    async def test_topics_go_to_the_right_answer(self):
        for q, key in (("Are you able to perform the essential functions of the job, with or without accommodation?", "essential_functions"),
                       ("Are you limited in your job duties by any restrictive covenants?", "noncompete"),
                       ("Are you a government official?", "government"),
                       ("Are you able to obtain a security clearance?", "clearance_eligible"), ("Do you currently hold a security clearance?", "clearance"),
                       ("Can we contact your current employer?", "contact_employer"), ("What is your notice period?", "notice"),
                       ("What is your desired salary?", "pay"), ("Are you a U.S. Person under ITAR?", "us_person")):
            values, note, _ = await self.ask(q, ["Yes", "No"])
            self.assertEqual(values, [])
            self.assertIn(profile_mod.LABELS[key], note, q)

    async def test_todays_date(self):
        import datetime
        today = datetime.date.today()
        self.assertEqual((await self.ask("Date", kind="text"))[0], [today.strftime("%m/%d/%Y")])
        self.assertEqual((await self.ask("Date \u2014 Year", kind="text"))[0], [str(today.year)])
        self.assertEqual((await self.ask("Date of birth", kind="text"))[0], [])


if __name__ == "__main__":
    unittest.main()
