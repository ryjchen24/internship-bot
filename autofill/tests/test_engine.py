"""End-to-end tests in real Chrome against a fake careers site, with the model
stubbed. Run: python -m unittest autofill.tests.test_engine"""

import asyncio
import os
import shutil
import signal
import subprocess
import tempfile
import unittest
from unittest import mock

HOME = tempfile.mkdtemp(prefix="autofill-test-")
os.environ.update(AUTOFILL_HOME=HOME, AUTOFILL_HEADLESS="1")

from aiohttp.test_utils import TestServer  # noqa: E402

from autofill import answers, config, engine as engine_mod, filler, letter, profile  # noqa: E402
from autofill.store import Store  # noqa: E402
from autofill.tests.mock_site import make_app  # noqa: E402

MODEL_ANSWERS = {
    "School": ["University of Testing"], "Graduation year": ["2028"], "Current year": ["Junior"],
    "Which offices would you consider?": ["New York", "Seattle"], "Can you work on-site five days a week?": ["Yes"],
    "Are you legally authorized to work in the United States?": ["Yes"],
    "Will you now or in the future require sponsorship?": ["No"],
    "Why do you want to work here?": ["I built a compiler in class. " * 30], "Cover Letter": ["Dear Acme team,", "Hello.", "Test Person"],
}
MODEL_ANSWERS["If you are a foreign national, will you require sponsorship?"] = ["No - I hold a visa status that never needs sponsorship"]
asked = []
RESUME = letter.render("Junior at University of Testing", "Test Person", "t@example.com", config.HOME).read_bytes()


async def fake_ask(system, prompt, schema, effort="low"):
    import json
    questions = json.loads(prompt.split("<questions>\n")[1].split("\n</questions>")[0])
    asked.extend(q["question"] for q in questions)
    return {"answers": [{"id": q["id"], "values": MODEL_ANSWERS.get(q["question"], []),
                         "basis": "stated" if q["question"] in MODEL_ANSWERS else "unknown"} for q in questions]}, 0.001


class EngineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        config.ensure_home()
        config.DB_FILE.unlink(missing_ok=True)
        config.PROFILE_FILE.unlink(missing_ok=True)
        profile.save({"first_name": "Test", "last_name": "Person", "email": "t@example.com", "phone": "5551234567",
                      "us_authorized": "Yes", "needs_sponsorship": "No"})
        profile.set_resume("Test Resume.pdf", RESUME)
        asked.clear()
        self.site = make_app()
        self.server = TestServer(self.site)
        await self.server.start_server()
        self.store = Store()
        self.engine = engine_mod.Engine(self.store)
        for p in (mock.patch.object(answers.llm, "ask", fake_ask), mock.patch.object(engine_mod, "LOGIN_WAIT", 20),
                  mock.patch.object(engine_mod, "RESUME_PARSE_MS", 200)):
            p.start()
            self.addCleanup(p.stop)

    async def asyncTearDown(self):
        self.assertEqual(self.site["submissions"], [], "the bot must never submit")
        for page in self.engine.pages.values():
            if not page.is_closed():
                await page.close()
        await self.engine.browser.close()
        await self.engine.pw.stop()
        await self.server.close()
        self.store.db.close()

    @classmethod
    def tearDownClass(cls):
        found = subprocess.run(["pgrep", "-f", f"user-data-dir={config.CHROME_DIR}"], capture_output=True, text=True)
        for pid in found.stdout.split():
            try:
                os.kill(int(pid), signal.SIGTERM)
            except ProcessLookupError:
                pass
        shutil.rmtree(HOME, ignore_errors=True)

    async def run_job(self, path, **data):
        job = self.store.add(str(self.server.make_url(path)), "Acme", "SWE Intern", locations=["New York, NY"], **data)
        self.engine.start(job["id"])
        await self.engine.tasks[job["id"]]
        return self.store.get(job["id"])

    @staticmethod
    def by_label(job):
        return {f["label"]: f for f in job["fields"]}

    async def test_fills_form_and_leaves_the_right_things_alone(self):
        job = await self.run_job("/form")
        f = self.by_label(job)
        page = self.engine.pages[job["id"]]
        value = lambda sel: page.locator(sel).input_value()  # noqa: E731
        self.assertEqual(await self.engine.notice_submitted(), [], "a filled form isn't a submitted one")
        picked = lambda i: page.evaluate("i=>document.getElementById(i).closest('.select__control').innerText.trim()", i)  # noqa: E731
        self.assertEqual([await value(s) for s in ("#first_name", "#last_name", "#email", "#phone", "#grad")],
                         ["Test", "Person", "t@example.com", "5551234567", "2028"])
        self.assertEqual([await picked(i) for i in ("school", "auth", "spons")], ["University of Testing", "Yes", "No"])
        self.assertEqual(await page.evaluate("document.getElementById('resume').files[0].name"), "Test Resume.pdf")
        self.assertEqual(await value("#cover_letter_text"), "Dear Acme team,\n\nHello.\n\nTest Person")
        self.assertLessEqual(len(await value("#why")), 400)
        self.assertEqual(f["Which offices would you consider?"]["answer"], ["New York", "Seattle"])
        self.assertEqual(await page.locator("input[type=checkbox]:checked").count(), 2)
        self.assertTrue(await page.locator("input[name=yr][value=b]").is_checked())
        self.assertEqual(await page.locator("._active_").inner_text(), "Yes")
        # left for the person
        for label in ("I certify that everything above is true", "Have you been convicted of a felony?", "Social Security Number",
                      "Gender", "I agree to receive text messages about future jobs"):
            self.assertEqual(f[label]["state"], "blank", label)
            self.assertNotIn(label, asked, "the model must not even see this question")
        # the model picked an option claiming a visa status nobody gave it
        status = f["If you are a foreign national, will you require sponsorship?"]
        self.assertEqual((status["state"], status["answer"]), ("blank", []))
        self.assertEqual(f["Cover Letter"]["state"], "filled")
        self.assertIn("Preferred name", f)  # follow-up question that appeared mid-fill
        self.assertEqual(job["status"], "needs_you")
        self.assertIn("2 required", job["message"])

    async def test_edit_updates_live_form_and_is_remembered(self):
        job = await self.run_job("/form")
        jid, f = job["id"], self.by_label(job)
        page = self.engine.pages[jid]
        ok, note = await self.engine.edit(jid, f["Why do you want to work here?"]["uid"], ["My own words"], False)
        self.assertTrue(ok, note)
        self.assertEqual(await page.locator("#why").input_value(), "My own words")
        await self.engine.edit(jid, f["Have you been convicted of a felony?"]["uid"], ["No"], True)
        await self.engine.edit(jid, f["I certify that everything above is true"]["uid"], ["I certify"], False)
        self.assertEqual(self.store.get(jid)["status"], "ready")
        # refill keeps the edit; another job reuses only the remembered answer
        self.engine.start(jid)
        await self.engine.tasks[jid]
        self.assertEqual(await self.engine.pages[jid].locator("#why").input_value(), "My own words")
        other = self.by_label(await self.run_job("/form2"))
        self.assertEqual(other["Have you been convicted of a felony?"]["basis"], "remembered")
        self.assertEqual(other["I certify that everything above is true"]["state"], "blank")

    async def test_you_can_submit_after_the_bot_is_done(self):
        job = await self.run_job("/form")
        page = self.engine.pages[job["id"]]
        await page.evaluate("document.getElementById('f').noValidate = true")
        async with page.expect_navigation():
            await page.locator("button[type=submit]").click()
        self.assertEqual(len(self.site["submissions"]), 1)
        self.site["submissions"].clear()
        self.assertEqual(await self.engine.notice_submitted(), [job["id"]])
        self.assertEqual(self.store.get(job["id"])["status"], "submitted")

    async def test_guard_blocks_submit_while_filling(self):
        job = await self.run_job("/form")
        page = self.engine.pages[job["id"]]
        await filler.guard(page, True)
        await page.evaluate("f = document.getElementById('f'); f.noValidate = true; f.submit(); f.requestSubmit();")
        with self.assertRaises(filler.SubmitBlocked):
            await filler.click(page.locator("button[type=submit]"))

    async def test_no_ai_policy_means_no_drafts(self):
        f = self.by_label(await self.run_job("/noai"))
        self.assertEqual(f["Why do you want to work here?"]["state"], "blank")
        self.assertIn("not to use AI", f["Why do you want to work here?"]["note"])
        self.assertEqual(f["First Name"]["state"], "filled")

    async def test_follows_apply_link_but_not_apply_buttons(self):
        with mock.patch.object(self.engine, "_apply_link", wraps=self.engine._apply_link) as spy:
            job = await self.run_job("/landing")
        self.assertTrue(spy.called)
        # the mock is http://, and only https links are followed
        self.assertEqual(job["status"], "needs_you")

    async def test_closed_posting(self):
        job = await self.run_job("/closed")
        self.assertEqual((job["status"], job["message"]), ("error", "This posting looks closed"))

    async def test_tabs_survive_an_app_restart(self):
        job = await self.run_job("/form")
        await self.engine.browser.close()
        await self.engine.pw.stop()
        self.engine = engine_mod.Engine(self.store)
        page = await self.engine.page_for(job["id"])
        self.assertEqual(await page.locator("#first_name").input_value(), "Test")

    async def test_reconnects_after_every_window_was_closed(self):
        for page in list((await self.engine.connect()).contexts[0].pages):
            await page.close()
        await asyncio.sleep(0.5)
        await self.engine.pw.stop()
        self.engine = engine_mod.Engine(self.store)
        job = await self.run_job("/form")
        self.assertIn(job["status"], ("ready", "needs_you"), job["message"])

    async def test_goes_through_every_page_and_stops_before_sending(self):
        job = await self.run_job("/paged1")
        self.assertEqual((job["status"], job["message"]), ("ready", "Every page is filled. Check it in the open tab and submit"))
        self.assertEqual({f["label"]: f["state"] for f in job["fields"]},
                         dict.fromkeys(["First Name", "Last Name", "Email", "Resume", "Graduation year"], "filled"))
        self.assertEqual(await self.engine.pages[job["id"]].title(), "Apply", "the slideshow's Next is not the form's")
        # A page whose Continue sends the application is left for you.
        self.assertEqual((await self.run_job("/paged3"))["status"], "ready")

    async def test_resume_is_not_uploaded_again_when_the_box_is_renamed(self):
        profile.save({"education_start": "9 2025", "graduation": "12 2028"})
        job = await self.run_job("/replace")
        page = self.engine.pages[job["id"]]
        self.engine.start(job["id"], resume=True)  # Keep filling
        await self.engine.tasks[job["id"]]
        self.assertEqual(await page.evaluate("uploads"), ["Test Resume.pdf"])
        job = self.store.get(job["id"])
        self.assertEqual([f["state"] for f in job["fields"] if f["kind"] == "file"], ["filled"])
        self.assertEqual(await page.evaluate("[m, y, sm, em, ey].map(e => e.value)"), ["", "", "09", "12", "2028"], "college dates only")
        self.assertIn("From \u2014 Month", self.by_label(job), "not Workday's spoken 'current value is'")

    async def test_workday_resume_is_attached_once(self):
        with mock.patch.object(self.engine, "_is_workday", mock.AsyncMock(return_value=True)):
            job = await self.run_job("/wdresume")
        self.assertEqual((job["status"], job["message"]), ("ready", "On the Review page. Check it and submit"))
        self.assertEqual(await self.engine.pages[job["id"]].evaluate("uploads"), [1], "Workday had already carried it over")
        self.assertEqual([f["state"] for f in job["fields"] if f["kind"] == "file"], ["filled", "filled"])

    async def test_workday_waits_for_the_resume_upload(self):
        with mock.patch.object(self.engine, "_is_workday", mock.AsyncMock(return_value=True)), mock.patch.object(engine_mod, "CARRY_WAIT", 2):
            job = await self.run_job("/wdresume?nocarry")
        self.assertEqual(await self.engine.pages[job["id"]].evaluate("uploads"), [1, 2], "this one didn't carry it over")
        self.assertEqual((job["status"], job["message"]), ("ready", "On the Review page. Check it and submit"))
        self.assertEqual([(f["section"], f["state"]) for f in job["fields"]], [("Autofill with Resume", "filled"), ("My Experience", "filled"), ("My Experience", "filled")])
        self.assertEqual(await self.engine.pages[job["id"]].evaluate("window.source"), "Acme Careers Website")
        self.assertEqual(await self.engine.pages[job["id"]].evaluate("window.size"), len(RESUME))

    async def test_workday_steps_to_review_and_stops(self):
        self.store.remember("How Did You Hear About Us?", "Job Board")
        with mock.patch.object(self.engine, "_is_workday", mock.AsyncMock(return_value=True)):
            job = self.store.add(str(self.server.make_url("/wd")), "Acme", "SWE Intern", locations=["Dallas, TX"])
            jid = job["id"]
            self.engine.start(jid)
            for _ in range(80):
                await asyncio.sleep(0.25)
                if self.store.get(jid)["status"] == "login":
                    break
            page = self.engine.pages[jid]
            self.assertEqual(await page.locator("[data-automation-id=email]").input_value(), "t@example.com")
            await page.locator("[data-automation-id=signInSubmitButton]").click()  # you signing in
            await self.engine.tasks[jid]
            job = self.store.get(jid)
            self.assertEqual(job["status"], "needs_you", job["message"])
            self.assertIn("Voluntary Disclosures", job["message"])
            await page.locator("#terms").check()  # you accepting the terms
            self.engine.start(jid, resume=True)
            await self.engine.tasks[jid]
        job = self.store.get(jid)
        self.assertEqual((job["status"], job["message"]), ("ready", "On the Review page. Check it and submit"))
        self.assertEqual(await page.evaluate("window.chose"), {"src": "Job Board", "auth": "Yes", "talent": "No", "edu": "Bachelor\u2019s degree"})
        self.assertEqual({f["section"] for f in job["fields"]}, {"My Information", "Application Questions", "Voluntary Disclosures"})


if __name__ == "__main__":
    unittest.main()
