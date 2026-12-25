"""Reading postings off pages of every kind, and never off a private address."""

import asyncio
import json
import unittest
from unittest import mock

import requests
from aiohttp import web
from aiohttp.test_utils import TestServer

from autofill import fetch, postings, reader

TITLE = "Backend Software Engineer Intern"
BODY = ("<h3>About the role</h3><p>You will build the backend services that run our warehouses, together with a mentor on our team.</p>"
        "<h3>Responsibilities</h3><ul><li>Write and test code in Python</li><li>Review designs with the team every week</li></ul>"
        "<h3>Qualifications</h3><ul><li>Pursuing a bachelor's degree in computer science</li><li>Experience with SQL and Linux</li></ul>"
        "<p>The pay range is $40 to $50 per hour, plus benefits.</p>")
MENU = "<nav><a href=/>Home</a><a href=/jobs>All jobs</a></nav><div class=cookie-banner>We use cookies to improve things</div>"


def page(body, head=""):
    return f"<!doctype html><html><head><title>Careers</title>{head}</head><body>{MENU}{body}<footer>Copyright</footer></body></html>"


class Pages(unittest.TestCase):
    def good(self, html, via):
        d = reader.from_html(html, TITLE)
        self.assertEqual(d.get("via"), via)
        self.assertIn("• Write and test code in Python", d["description"])
        for stray in ("cookies", "All jobs", "Copyright", "Sales"):
            self.assertNotIn(stray, d["description"])
        return d

    def test_search_engine_data(self):
        job = {"@type": "JobPosting", "title": TITLE, "description": BODY,
               "jobLocation": [{"address": {"addressLocality": "Austin", "addressRegion": "TX", "addressCountry": {"name": "US"}}}]}
        other = {"@type": "JobPosting", "title": "Sales Manager", "description": "Sales " * 200}
        d = self.good(page("", f'<script type="application/ld+json">{json.dumps({"@graph": [other, job]})}</script>'), "json-ld")
        self.assertEqual(d["locations"], ["Austin, TX, US"])
        self.assertEqual(reader.from_html(page("", f'<script type="application/ld+json">{json.dumps([other, other | {"title": "Chef"}])}</script>'), TITLE), {})

    def test_microdata(self):
        self.good(page(f'<div itemscope itemtype="http://schema.org/JobPosting"><div itemprop=description>{BODY}</div></div>'), "microdata")

    def test_data_inside_scripts(self):
        jobs = [{"title": "Sales Manager", "description": BODY.replace("Python", "Sales")}, {"title": "Software Engineering Intern, Backend", "description": BODY}]
        data = json.dumps({"props": {"jobs": jobs}}).replace("</", "<\\/")
        self.good(page(f"<script>window.__DATA__ = {data};</script>"), "scripts")

    def test_plain_page(self):
        self.good(page(f"<div><h1>{TITLE}</h1><div class=job>{BODY}</div></div>"), "page text")
        self.good(page(f"<form><h1>Software Engineering Internship (Backend)</h1><div>{BODY}</div></form>"), "page text")

    def test_other_pages_are_not_mistaken_for_the_job(self):
        self.assertEqual(reader.from_html(page(f"<h1>Pastry Chef</h1><div>{BODY.replace('backend', 'kitchen')}</div>"), TITLE), {})
        self.assertEqual(reader.from_html(page("<h1>Search</h1>" + f"<a href=/x>{TITLE}</a>" * 60), TITLE), {})
        self.assertEqual(reader.from_html(page("<p>Sorry, this job is no longer available.</p>"), TITLE), {"closed": True})
        for junk in ("", b"", "<", b"\xff\xfe\x00", "<html></html>"):
            self.assertFalse(reader.from_html(junk, TITLE).get("description"))

    def test_hidden_closed_message_needs_a_browser_to_judge(self):
        html = page("<div hidden>This job is no longer available</div><div id=app></div>").encode()
        with mock.patch.object(fetch, "get", return_value=(200, "u", html, "")):
            self.assertEqual(reader.read("https://x.com/1", TITLE), {"render": True})
        with mock.patch.object(fetch, "get", return_value=(410, "u", b"", "")):
            self.assertEqual(reader.read("https://x.com/1", TITLE), {"closed": True})

    def test_busy_is_not_the_same_as_nothing_there(self):
        with mock.patch.object(fetch, "get", side_effect=fetch.Busy("429")):
            self.assertEqual(reader.read("https://x.com/1", TITLE), {"why": "busy"})


class Systems(unittest.TestCase):
    def ask(self, url, reply, read=None):
        with mock.patch.object(postings, "_json", return_value=reply) as api, mock.patch.object(reader, "read", return_value=read or {}):
            return postings.details(url, "Acme", TITLE), api.call_args.args[0]

    def test_ids_come_out_of_the_link(self):
        item = {"items": [{"Title": "T", "ExternalDescriptionStr": "<p>Hi</p>", "PrimaryLocation": "Houston"}]}
        d, asked = self.ask("https://x.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_2001/job/TRCR_2026-27", item)
        self.assertIn("Id=%22TRCR_2026-27%22,siteNumber=CX_2001", asked)
        self.assertEqual((d["description"], d["locations"]), ("Hi", ["Houston"]))
        for url, want in (("https://jobs.smartrecruiters.com/Veolia/744000168774989-engineer-intern", "/companies/Veolia/postings/744000168774989"),
                          ("https://apply.workable.com/evolv/j/D87892FB3B/apply", "/accounts/evolv/jobs/D87892FB3B"),
                          ("https://x.bamboohr.com/careers/190/", "x.bamboohr.com/careers/190/detail"),
                          ("https://x.eightfold.ai/careers?pid=99&domain=x.com", "x.eightfold.ai/api/apply/v2/jobs/99"),
                          ("https://intel.wd1.myworkdayjobs.com/en-us/external/job/Toronto/A_1", "/wday/cxs/intel/external/job/Toronto/A_1"),
                          ("https://wd108.myworkdaysite.com/recruiting/tepa/Tepa/job/Denver/B_2", "/wday/cxs/tepa/Tepa/job/Denver/B_2")):
            self.assertTrue(self.ask(url, None)[1].endswith(want), url)

    def test_missing_from_the_api_is_checked_on_the_page(self):
        url = "https://jobs.lever.co/kepler/cffcc83a-eae1-4a8e-bbf7-f7b81a35b803"
        self.assertEqual(self.ask(url, None, {"render": True})[0], {"closed": True})
        self.assertEqual(self.ask(url, None, {"description": "Hi"})[0], {"description": "Hi"})

    def test_company_page_showing_a_greenhouse_job(self):
        self.assertEqual(reader.from_html(page('<script src="https://boards.greenhouse.io/embed/job_board/js?for=acme"></script>'), TITLE), {"board": "acme"})
        with mock.patch.object(postings, "_json", side_effect=lambda u: {"title": "T", "content": "Hi"} if "/acmeinc/jobs/7" in u else None), \
                mock.patch.object(reader, "read", return_value={"board": "acmeinc", "render": True}):
            self.assertEqual(postings.details("https://acme.com/careers?gh_jid=7", "Zed", TITLE)["description"], "Hi")


class Network(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hits = []

        async def handler(request):
            self.hits.append(request.path)
            if request.path == "/slow":  # empty until its script runs, and says "not found" first
                return web.Response(text=page("<div id=a>Job not found</div><script>setTimeout(()=>{a.innerHTML=" + json.dumps(f"<h1>{TITLE}</h1>{BODY}").replace("</", "<\\/") +
                                              "},1500)</script>"), content_type="text/html")
            return web.Response(text=page(f"<h1>{TITLE}</h1>{BODY}"), content_type="text/html")
        app = web.Application()
        app.router.add_get("/{x}", handler)
        self.site = TestServer(app)
        await self.site.start_server()
        self.addAsyncCleanup(self.site.close)
        self.browser = reader.Browser()
        self.addAsyncCleanup(self.browser.close)

    def test_addresses(self):
        for private in ("127.0.0.1", "10.1.2.3", "192.168.1.1", "169.254.169.254", "100.100.1.1", "::1", "fe80::1%en0", "::ffff:127.0.0.1", "0.0.0.0", "nonsense"):
            self.assertFalse(fetch.is_public(private), private)
        self.assertTrue(fetch.is_public("8.8.8.8"))
        self.assertFalse(fetch.host_is_public("localhost"))

    async def test_private_addresses_are_never_asked(self):
        port = self.site.port
        for host in ("127.0.0.1", "localhost"):
            with self.assertRaises(requests.ConnectionError):
                await asyncio.to_thread(fetch.get, f"http://{host}:{port}/a")
            self.assertFalse((await self.browser.read(f"http://{host}:{port}/a", TITLE)).get("description"))
        with mock.patch.object(reader.Browser, "_gate", staticmethod(lambda route: route.continue_())):  # Chrome's own rules hold by themselves
            self.assertFalse((await self.browser.read(f"http://127.0.0.1:{port}/a", TITLE)).get("description"))
        self.assertEqual(self.hits, [])

    async def test_waits_for_a_page_that_loads_its_posting_late(self):
        with mock.patch.object(reader, "PRIVATE", ["nowhere.test"]), mock.patch.object(fetch, "is_public", return_value=True):
            d = await self.browser.read(f"http://127.0.0.1:{self.site.port}/slow", TITLE)
        self.assertIn("Write and test code in Python", d.get("description", ""))


if __name__ == "__main__":
    unittest.main()
