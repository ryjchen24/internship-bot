"""Signing in, making accounts, confirming emails, and working answers out."""

import asyncio
import json
import time
import unittest
from unittest import mock

from autofill.tests import test_engine  # first: it points AUTOFILL_HOME at a test folder
from autofill import accounts, answers, engine as engine_mod, inbox, llm, own_chrome, policy, profile, vault

ON_REVIEW = "On the Review page. Check it and submit"


class AccountTests(test_engine.EngineTests):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        profile.save({"accept_terms": True})
        vault._fake.clear()
        p = mock.patch.object(accounts, "GOOGLE_HOST", "localhost")
        p.start()
        self.addCleanup(p.stop)

    def workday(self):
        return mock.patch.object(self.engine, "_is_workday", mock.AsyncMock(return_value=True))

    async def until(self, jid, status):
        for _ in range(160):
            if self.store.get(jid)["status"] == status:
                return self.store.get(jid)
            await asyncio.sleep(0.25)
        self.fail(f"never {status}: {self.store.get(jid)['status']} {self.store.get(jid)['message']}")

    def begin(self, path):
        jid = self.store.add(str(self.server.make_url(path)), "Acme", "SWE Intern", locations=["Dallas, TX"])["id"]
        self.engine.start(jid)
        return jid

    async def test_makes_a_workday_account_then_signs_in_next_time(self):
        with self.workday():
            job = await self.run_job("/wdaccount")
            self.assertEqual((job["status"], job["message"]), ("ready", ON_REVIEW))
            (kind, made), = self.site["calls"]
            self.assertEqual((kind, made["email"], made["bait"]), ("create", "t@example.com", ""))
            self.assertGreaterEqual(len(made["pw"]), 16)
            self.assertEqual(vault._fake, {"127.0.0.1": made["pw"]}, "kept in the Keychain")
            self.assertEqual([(a["site"], a["how"]) for a in self.store.accounts()], [("127.0.0.1", "made")])
            everything = json.dumps([self.store.list(), self.store.accounts()])
            self.assertNotIn(made["pw"], everything, "and nowhere else")
            job = await self.run_job("/wdaccount?again")
        self.assertEqual((job["status"], [c[0] for c in self.site["calls"]]), ("ready", ["create", "signin"]))

    async def test_password_chrome_saved(self):
        self.site["accounts"]["t@example.com"] = {"pw": "chrome-kept-it", "ok": True}
        with self.workday():
            job = await self.run_job("/wdaccount?chrome")
        self.assertEqual((job["status"], [c[0] for c in self.site["calls"]]), ("ready", ["signin"]))
        self.assertEqual((vault._fake, self.store.accounts()[0]["how"]), ({}, "chrome"))

    async def test_existing_account_asks_once_and_carries_on(self):
        self.site["accounts"]["t@example.com"] = {"pw": "only-you-know", "ok": True}
        with self.workday():
            jid = self.begin("/wdaccount?exists")
            job = await self.until(jid, "login")
            self.assertIn("already have an account", job["message"])
            self.assertEqual([c[0] for c in self.site["calls"]], ["create"], "no guessing at passwords")
            page = self.engine.pages[jid]
            await page.locator("[data-automation-id=email]").fill("t@example.com")
            await page.locator("[data-automation-id=password]").fill("only-you-know")
            await page.locator("[data-automation-id=click_filter]").click()  # you
            await self.engine.tasks[jid]
        self.assertEqual(self.store.get(jid)["message"], ON_REVIEW)

    async def test_saved_password_gets_in(self):
        vault.save(vault.SHARED, "my-usual-1")
        job = await self.run_job("/savedlogin")
        self.assertEqual(job["status"], "ready", job["message"])
        self.assertEqual(vault._fake["127.0.0.1"], "my-usual-1")

    async def test_robot_check_is_left_to_you(self):
        with self.workday():
            jid = self.begin("/wdaccount?robot")
            job = await self.until(jid, "login")
            self.assertIn("robot check", job["message"])
            page = self.engine.pages[jid]
            self.assertTrue(await page.locator("[data-automation-id=verifyPassword]").input_value(), "all but the check is done")
            await page.locator("[data-automation-id=click_filter]").click()  # you, after the check
            await self.engine.tasks[jid]
        self.assertEqual(self.store.get(jid)["status"], "ready")

    async def test_google_popup(self):
        with self.workday():
            for path in ("/chooser", "/chooser?stays"):
                job = await self.run_job(path)
                self.assertEqual((job["status"], self.store.accounts()[0]["how"]), ("ready", "google"))
                self.assertEqual(self.engine.side, set())
                self.assertFalse([p.url for p in self.engine.browser.contexts[0].pages if "google" in p.url], "no popup left behind")

    async def test_google_in_the_same_tab(self):
        job = await self.run_job("/ibmid")
        self.assertEqual((job["status"], self.store.accounts()[0]["how"]), ("ready", "google"), job["message"])
        self.assertEqual(await self.engine.pages[job["id"]].locator("#a").input_value(), "Test")

    async def test_google_is_left_alone_when_it_wants_more(self):
        jid = self.begin("/ibmrisky")
        job = await self.until(jid, "login")
        self.assertIn("more than your name and email", job["message"])
        self.engine.cancel(jid)

    async def confirming(self, mail, path, link=""):
        fake = mock.patch.object(own_chrome, "email", return_value="")
        real = accounts.SignIn.__init__
        own = lambda me, *a, **k: real(me, *a, **k | {"own": True})  # noqa: E731
        with fake, mock.patch.object(accounts.SignIn, "__init__", own), mock.patch.object(inbox, "GMAIL", str(self.server.make_url(mail))), \
                mock.patch.object(inbox, "find_link", lambda links, site: link):
            return await self.run_job(path)

    async def test_confirms_the_email_with_a_code(self):
        job = await self.confirming("/mailcode", "/codesignup")
        self.assertEqual(job["status"], "ready", job["message"])

    async def test_confirms_the_email_with_a_link(self):
        with self.workday():
            job = await self.confirming("/maillink", "/wdaccount?verify", str(self.server.make_url("/confirm")))
        self.assertEqual((job["status"], [c[0] for c in self.site["calls"]][-1]), ("ready", "signin"), job["message"])
        self.assertEqual(self.store.accounts()[0]["how"], "made")

    async def test_puts_right_what_the_site_refuses(self):
        profile.save({"phone": "(555) 123-4567", "class_year": "Sophomore"})
        told = []

        async def model(system, prompt, schema, effort="low"):
            out = []
            for q in json.loads(prompt.split("<questions>\n")[1].split("\n</questions>")[0]):
                told.append(q | {"effort": effort})
                if q["question"].startswith("Phone"):
                    out.append({"id": q["id"], "values": ["5551234567"], "basis": "stated", "why": ""})
                elif q["question"].startswith("Which year"):  # only right the second time
                    out.append({"id": q["id"], "values": ["First cycle, year 2"] if effort == "high" else ["Sophomore"], "basis": "assumed", "why": "a sophomore is in year 2"})
            return {"answers": out}, 0.0
        with mock.patch.object(answers.llm, "ask", model):
            job = await self.run_job("/fussy")
        self.assertEqual(job["status"], "ready", job["message"])
        self.assertIn("1 answer is a best guess", job["message"])
        phone = next(q for q in told if q["question"].startswith("Phone"))
        self.assertEqual((phone["rejected"], phone["problem"]), ("(555) 123-4567", "Use 10 digits only"))
        self.assertEqual(self.by_label(job)["Which year are you in?"]["note"], "Best guess: a sophomore is in year 2")

    async def test_page_that_asks_for_the_resume_first(self):
        job = await self.run_job("/methods")
        self.assertEqual(job["status"], "ready", job["message"])
        self.assertEqual(await self.engine.pages[job["id"]].evaluate("sessionStorage.file"), "Test Resume.pdf")

    async def select2(self, path, school, picked):
        profile.save({"school": school})
        told = []

        async def model(system, prompt, schema, effort="low"):
            out = []
            for q in json.loads(prompt.split("<questions>\n")[1].split("\n</questions>")[0]):
                told.append(q)
                value = "United States" if "country" in q["question"] else "Bachelor's Degree" if "Degree" in q["question"] else "OTHER" if q.get("rejected") else school
                out.append({"id": q["id"], "values": [value], "basis": "inferred", "why": ""})
            return {"answers": out}, 0.0
        with mock.patch.object(answers.llm, "ask", model):
            job = await self.run_job(path)
        self.assertEqual(job["status"], "ready", (job["message"], [(f["label"], f["state"], f["note"]) for f in job["fields"]]))
        page = self.engine.pages[job["id"]]
        self.assertEqual(await page.evaluate("window.sent"), {"how": "IBM Careers Website", "country": "United States", "school": picked, "degree": "Bachelor's Degree"})
        labels = [f["label"] for f in job["fields"]]
        self.assertIn("Please select the country where your University or School program is/was located", labels)
        self.assertEqual(len(labels), len(set(labels)), labels)  # not listed again once answered
        country = next(q for q in told if "country" in q["question"])
        self.assertTrue(country["options_incomplete"], "only its first ten were showing")
        self.assertNotIn("Loading more results\u2026", country["options"])

    async def test_ibm_style_dropdowns(self):
        await self.select2("/select2", "University of California, Davis", "University of California, Davis")

    async def test_school_that_is_not_listed(self):
        await self.select2("/select2", "Tiny College", "OTHER")

    async def test_reads_the_text_around_a_question(self):
        from autofill import filler
        page = await self.engine._new_page("x")
        await page.set_content("""<p>Must be able to lift 50 pounds.</p><label for=a>Can you meet this requirement?</label><select id=a><option>Yes</option></select>
          <div><div style="display:none"><label>Source of candidate</label></div><fieldset><p>I will keep this private.</p><label><input type=radio name=r>I agree</label></fieldset></div>
          <p>Please give the month and day of your birth. This is only for the purpose of completing pre-employment verification checks and will not be used to substantially assist or replace discretionary employment decisions. *</p><div><label for=m>Month</label><select id=m><option>May</option></select><label for=d>Day</label><select id=d><option>1</option></select></div>""")
        a, r, m, d = await filler.extract(page)
        self.assertEqual((a["label"], a["context"]), ("Can you meet this requirement?", "Must be able to lift 50 pounds."))
        self.assertEqual((r["label"], r["context"]), ("I agree", "I will keep this private."))
        self.assertEqual([policy.classify(x)[0] for x in (m, d)], ["birth", "birth"], (m["label"], d["label"]))

    async def test_blank_choices_are_not_choices(self):
        from autofill import filler
        page = await self.engine._new_page("z")
        await page.set_content("""<label for=a>Level</label><select id=a><option value="">Select</option><option value=1></option><option value=2 label="Advanced"></option><option value=3>Expert</option></select>""")
        field = (await filler.extract(page))[0]
        self.assertEqual(field["options"], ["Advanced", "Expert"])
        self.assertEqual(await filler.fill(page, field, ["Advanced"]), (True, ""))
        self.assertEqual(await page.evaluate("a.value"), "2")

    async def test_ranked_choices_hints_and_a_pdf_viewer(self):
        from autofill import filler
        page = await self.engine._new_page("y")
        await page.set_content("""<fieldset><div><label for=s>School</label><p class=help>If it is not listed, type OTHER</p><input id=s></div>
          <p>Your top three locations. If you have no preference, write Any City.</p><div><label for=a>First choice</label><input id=a></div>
          <div><label for=b>Second choice</label><input id=b></div><div><label for=c>Third choice</label><input id=c></div><div><label for=z>City</label><input id=z></div></fieldset>
          <div id=outerContainer><input type=number name=pageNumber value=1><select name=scaleSelect><option>Automatic Zoom</option></select></div>""")
        fields = await filler.extract(page)
        self.assertEqual([f["label"] for f in fields], ["School", "First choice", "Second choice", "Third choice", "City"])
        self.assertEqual([f["help"] for f in fields], ["If it is not listed, type OTHER", "", "", "", ""])
        self.assertEqual(["Any City" in f["context"] for f in fields], [False, True, True, True, False])

    async def test_answering_the_last_question_carries_on(self):
        with mock.patch.dict(test_engine.MODEL_ANSWERS, clear=True):
            job = await self.run_job("/paged2")
        self.assertIn("Keep filling", job["message"])
        await self.engine.edit(job["id"], self.by_label(job)["Graduation year"]["uid"], ["2028"], False)
        await self.engine.tasks[job["id"]]
        self.assertEqual(self.store.get(job["id"])["status"], "ready")


for _name in [n for n in dir(test_engine.EngineTests) if n.startswith("test_")]:
    if _name not in AccountTests.__dict__:
        setattr(AccountTests, _name, None)  # those run in their own groups


class Offline(unittest.TestCase):
    def test_which_accounts_work_where(self):
        site = accounts.site_of
        self.assertEqual(site("https://nvidia.wd5.myworkdayjobs.com/x/job/1"), "nvidia.wd5.myworkdayjobs.com")
        self.assertEqual(site("https://recruiting.ultipro.com/ACM100/JobBoard/1"), "recruiting.ultipro.com/ACM100")
        known = accounts.known_site
        self.assertEqual(known("careers.ibm.com", ["login.ibm.com"]), "login.ibm.com")
        self.assertIsNone(known("adobe.wd5.myworkdayjobs.com", ["nvidia.wd5.myworkdayjobs.com"]))
        self.assertIsNone(known("ibm.evil.com", ["login.ibm.com"]))
        self.assertIsNone(known("foo.co.uk", ["bar.co.uk"]))

    def test_passwords(self):
        words = {vault.new_password() for _ in range(200)}
        self.assertEqual(len(words), 200)
        for w in words:
            self.assertRegex(w, r"^(?=.*[a-z])(?=.*[A-Z])(?=.*\d)(?=.*[!@#$])[A-Za-z].{15}$")
        for bad in ('x" -A', "a\nb", ""):
            with self.assertRaises(vault.VaultError):
                vault.save(bad, "whatever1")

    def test_email_is_searched_for_narrowly(self):
        q = inbox.query("bloomenergy.wd1.myworkdayjobs.com", "Bloom Energy")
        for part in ("newer_than:1h", "from:bloomenergy", "from:workday", 'from:"Bloom Energy"'):
            self.assertIn(part, q)
        self.assertNotIn("from:login", inbox.query("login.ibm.com", "IBM"))
        self.assertEqual(inbox.find_code("Your verification code is: 4829135"), "4829135")
        self.assertEqual(inbox.find_code("482913 is your code"), "482913")
        self.assertEqual(inbox.find_code("Copyright 2026 IBM"), "")
        links = [["Verify", "https://evil.example/verify"], ["Verify", "http://ibm.com/verify"], ["Privacy", "https://www.ibm.com/privacy"], ["Confirm", "https://www.ibm.com/a?t=1"]]
        self.assertEqual(inbox.find_link(links, "login.ibm.com"), "https://www.ibm.com/a?t=1")
        when = inbox.arrived("Fri, Dec 25, 2026, 11:42\u202fPM")
        self.assertEqual(time.strftime("%Y-%m-%d %H:%M", time.localtime(when)), "2026-12-25 23:42")
        self.assertIsNone(inbox.arrived("yesterday"))

    def test_buttons(self):
        for name in ("Continue with Google", "Sign in with Google", "Google", "Sign up with Google", "Continue with Google google icon", "Google logo Sign in with Google"):
            self.assertRegex(name, accounts.GOOGLE_NAME)
        self.assertNotRegex("Add to Google Calendar", accounts.GOOGLE_NAME)
        for name in ("Create an IBMid", "Create Account", "Register", "Sign up"):
            self.assertRegex(name, accounts.TO_SIGNUP)
        for name in ("Submit application", "Apply now", "Continue with GitHub"):
            self.assertNotRegex(name, accounts.SIGNUP_BUTTON)
            self.assertNotRegex(name, accounts.SIGNIN_BUTTON)
        for name in ("Apply", "Apply now", "Start your application", "I'm interested"):
            self.assertRegex(name, engine_mod.APPLY)
        for name in ("Easy Apply", "Quick apply", "Submit", "Apply filters", "Apply with LinkedIn", "1-Click Apply"):
            self.assertNotRegex(name, engine_mod.APPLY)

    def test_ways_that_are_never_pressed(self):
        for name in ("Submit", "Easy Apply", "Apply with LinkedIn", "Save job", "Withdraw application", "Delete profile", "Email me jobs"):
            self.assertRegex(name, engine_mod.NOT_A_WAY)
        for name in ("Without Resume", "From Device", "Apply manually", "Next"):
            self.assertNotRegex(name, engine_mod.NOT_A_WAY)


class Inference(unittest.IsolatedAsyncioTestCase):
    ME = {"class_year": "Sophomore", "degree": "Bachelor of Science", "graduation": "5 2029", "citizenship": "US citizen", "criminal": "No"}

    def setUp(self):
        profile.config.ensure_home()
        profile.config.PROFILE_FILE.unlink(missing_ok=True)
        self.addCleanup(profile.config.PROFILE_FILE.unlink, missing_ok=True)

    def blank(self, **about):
        return {k: "" for k in profile.KEYS} | profile.DEFAULTS | about

    async def test_no_other_name_unless_you_gave_one(self):
        for said in (["Yes"], []):
            for preferred, want in (("", ["No"]), ("Sam", ["No"]), ("Sammy", said)):
                async def model(system, prompt, schema, effort="low"):
                    return {"answers": [{"id": "a", "values": said, "basis": "inferred" if said else "unknown", "why": ""}]}, 0.0
                profile.save({"first_name": "Sam", "last_name": "Rivera", "preferred_name": preferred})
                field = {"uid": "a", "kind": "radio", "label": "Have you been known by any other name?", "name": "", "required": True, "value": "", "options": ["Yes", "No"]}
                with mock.patch.object(answers.llm, "ask", model):
                    out, _ = await answers.decide([field], {"company": "Acme", "title": "Intern"}, {}, {}, "")
                self.assertEqual(out["a"]["values"], want, (said, preferred))

    async def test_the_word_unknown_is_never_an_answer(self):
        async def model(system, prompt, schema, effort="low"):
            return {"answers": [{"id": i, "values": ["Unknown"], "basis": "inferred", "why": ""} for i in "ab"]}, 0.0
        field = lambda uid, kind, options: {"uid": uid, "kind": kind, "label": f"Badge {uid}", "name": "", "required": True, "value": "", "options": options}  # noqa: E731
        with mock.patch.object(answers.llm, "ask", model):
            out, _ = await answers.decide([field("a", "text", []), field("b", "radio", ["Known", "Unknown"])], {"company": "Acme", "title": "Intern"}, {}, {}, "")
        self.assertEqual([out["a"]["values"], out["b"]["values"]], [[], ["Unknown"]])

    def test_blanks_follow_from_the_profile(self):
        got = profile.infer(self.blank(**self.ME))
        for key, want in {"enrolled": "Yes", "returning": "Yes", "education_done": "High school diploma or GED", "clearance": "None", "us_person": "Yes",
                          "restricted_country": "No", "clearance_eligible": "Yes", "government": "No", "full_time": "Yes"}.items():
            self.assertEqual(got[key], want, key)
        for key in ("transgender", "race", "gender", "veteran", "disability", "criminal", "terminated", "gpa", "pay"):
            self.assertNotIn(key, profile.infer(self.blank(class_year="Sophomore")), key)
        self.assertEqual(profile.infer(self.blank()), {}, "nothing from nothing")
        self.assertNotIn("onsite", profile.infer(self.blank(class_year="Sophomore", onsite="No")), "your own answer wins")

    def test_status_is_read_carefully(self):
        person = lambda s: profile.infer(self.blank(citizenship=s)).get("us_person")  # noqa: E731
        for text, want in (("US citizen", "Yes"), ("U.S. Citizen", "Yes"), ("United States citizen", "Yes"), ("Citizen of the United States", "Yes"), ("Green card", "Yes"),
                           ("F-1 visa", "No"), ("Not a US citizen, H-1B", "No"), ("Non-US citizen", None), ("Green card pending", None), ("Canadian", None)):
            self.assertEqual(person(text), want, text)

    async def ask(self, label, options=("Yes", "No"), kind="radio", required=True, reply=None, locations=("Austin, TX",), **me):
        profile.save({"first_name": "Test", "last_name": "Person"} | me)
        seen = []

        async def model(system, prompt, schema, effort="low"):
            seen.extend(json.loads(prompt.split("<questions>\n")[1].split("\n</questions>")[0]))
            return {"answers": [{"id": "f1"} | reply] if reply else []}, 0
        f = {"uid": "f1", "kind": kind, "label": label, "name": "", "required": required, "value": "", "options": list(options)}
        with mock.patch.object(llm, "ask", model):
            out, _ = await answers.decide([f], {"company": "Acme", "title": "SWE Intern", "locations": list(locations)}, {}, {}, "")
        return out["f1"], seen

    async def test_guesses_are_kept_and_marked(self):
        d, _ = await self.ask("Have you ever held a patent?", reply={"values": ["No"], "basis": "assumed", "why": "none on the resume"}, **self.ME)
        self.assertEqual((d["values"], d["basis"], d["note"]), (["No"], "assumed", "Best guess: none on the resume"))
        d, _ = await self.ask("Are you a government official?", **self.ME)
        self.assertEqual((d["values"], d["basis"]), (["No"], "inferred"))

    async def test_some_things_are_still_never_guessed(self):
        guess = {"values": ["Yes"], "basis": "assumed", "why": "x"}
        for q in ("Have you been convicted of a felony?", "Are you a protected veteran?", "I certify that I did not use AI"):
            d, seen = await self.ask(q, reply=guess, class_year="Sophomore")
            self.assertEqual((d["values"], seen), ([], []), q)
        d, _ = await self.ask("What is your race?", ["Asian", "White", "I do not wish to answer"], reply=guess)
        self.assertEqual(d["values"], ["I do not wish to answer"])
        d, _ = await self.ask("Social Security Number", (), "text", reply=guess, **self.ME)
        self.assertEqual(d["values"], [])
        d, _ = await self.ask("Which describes you?  Will you need sponsorship?", ["Yes", "I am a US citizen"], reply={"values": ["I am a US citizen"], "basis": "assumed", "why": ""},
                              us_authorized="Yes", needs_sponsorship="No", citizenship="")
        self.assertEqual(d["values"], [], "no status you never gave")

    async def test_date_of_birth_is_only_from_the_profile(self):
        days = [str(i) for i in range(1, 32)]
        for label, options, want in (("Date of birth \u2014 Month", ["January", "March"], "March"), ("Date of birth \u2014 Day", days, "7"), ("Birthday", (), "03/07/2007")):
            d, seen = await self.ask(label, options, "select" if options else "text", birth_date="")
            self.assertEqual((d["values"], seen), ([], []))
            d, seen = await self.ask(label, options, "select" if options else "text", birth_date="3/7/2007")
            self.assertEqual((d["values"], seen), ([want], []))
        _, seen = await self.ask("Favourite colour?", (), "text", birth_date="3/7/2007")
        self.assertNotIn("birth", json.dumps(profile.facts(profile.load())).lower())

    async def test_city_box_gets_only_the_city(self):
        me = {"city": "Davis", "state": "CA"}
        self.assertEqual((await self.ask("City", (), "text", **me))[0]["values"], ["Davis"])
        self.assertEqual((await self.ask("Location (City)", (), "combobox", **me))[0]["values"], ["Davis, CA"])

    async def test_jobs_abroad_are_worked_out_from_citizenship(self):
        q = "Are you legally authorized to work in this country?"
        d, seen = await self.ask(q, locations=("Toronto, Canada",), us_authorized="Yes", needs_sponsorship="No")
        self.assertEqual((d["values"], seen), ([], []))
        _, seen = await self.ask(q, locations=("Toronto, Canada",), us_authorized="Yes", needs_sponsorship="No", **self.ME)
        self.assertEqual(len(seen), 1)


if __name__ == "__main__":
    unittest.main()
