"""Offline tests for the alert pipeline: python -m unittest test_bot"""
import json
import os
import tempfile
import time
import unittest
from unittest import mock

import requests

import bot
import check
import feed
import filters
import sources
import state


def listing(url, company="Acme", title="Software Engineer Intern", board=None, age_days=0, **kw):
    base = {"id": None, "company": company, "title": title, "url": url,
            "normalized_url": sources.normalize_url(url), "locations": ["New York, NY"],
            "source_repo": "t", "source_repos": ["t"], "category": None, "degrees": None,
            "board": board, "date_posted": time.time() - age_days * 86400}
    return {**base, **kw}


class Keys(unittest.TestCase):
    def test_same_page_different_jobs_stay_distinct(self):
        a, b = (sources.normalize_url(f"https://stripe.com/jobs/search?gh_jid={i}") for i in (1, 2))
        self.assertNotEqual(a, b)
        u = "https://recruiting.ultipro.com/X/OpportunityDetail?opportunityId="
        self.assertNotEqual(sources.normalize_url(u + "a"), sources.normalize_url(u + "b"))

    def test_same_greenhouse_job_in_every_shape_matches(self):
        shapes = ["https://stripe.com/jobs/search?gh_jid=77&utm_source=x",
                  "https://boards.greenhouse.io/stripe/jobs/77",
                  "https://job-boards.greenhouse.io/stripe/jobs/77?gh_src=abc",
                  "https://boards.greenhouse.io/embed/job_app?token=77&for=stripe"]
        self.assertEqual({sources.normalize_url(u) for u in shapes}, {"greenhouse:77"})

    def test_ashby_and_lever_apply_pages_match_job_page(self):
        uid = "0a1b2c3d-1111-2222-3333-444455556666"
        for host, ats in (("jobs.ashbyhq.com", "ashby"), ("jobs.lever.co", "lever")):
            for tail in ("", "/application", "/apply?utm_source=x"):
                self.assertEqual(sources.normalize_url(f"https://{host}/co/{uid}{tail}"), f"{ats}:{uid}")

    def test_tracking_params_dropped(self):
        self.assertEqual(sources.normalize_url("https://A.com/Job/?utm_source=s&ref=z#x"), "https://a.com/Job")


class Migration(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(sources, "load_boards", return_value=[
            {"company": "Old", "ats": "greenhouse", "slug": "old"},
            {"company": "New", "ats": "ashby", "slug": "new"}])
        p.start(); self.addCleanup(p.stop)
        sources.LAST_STATS.pop("failed_slugs", None)

    def test_nothing_already_alerted_reposts(self):
        old = [listing("https://boards.greenhouse.io/x/jobs/1"),
               listing("https://stripe.com/jobs/search?gh_jid=5"),
               listing("https://x.wd1.myworkdayjobs.com/job/Eng_R1")]
        seen = {sources.legacy_normalize_url(l["url"]) for l in old}
        state.prepare(seen, old)
        self.assertEqual(bot.select_new(old, seen), [])

    def test_after_migration_second_job_on_shared_page_alerts(self):
        a, b = (listing(f"https://stripe.com/jobs/search?gh_jid={i}") for i in (5, 6))
        seen = {sources.legacy_normalize_url(a["url"])}
        state.prepare(seen, [a])
        state.prepare(seen, [a, b])
        self.assertEqual([l["url"] for l in bot.select_new([a, b], seen)], [b["url"]])

    def test_new_board_backlog_is_silent_but_fresh_posts_alert(self):
        stale = listing("https://jobs.ashbyhq.com/new/0a1b2c3d-1111-2222-3333-444455556666", board="ashby/new", age_days=30)
        fresh = listing("https://jobs.ashbyhq.com/new/0a1b2c3d-1111-2222-3333-444455556667", board="ashby/new", age_days=1)
        seen = {state.KEYS_V2, "board:greenhouse/old"}
        out = state.prepare(seen, [stale, fresh])
        self.assertEqual(out["recorded"], [stale])
        self.assertEqual(bot.select_new([stale, fresh], seen), [fresh])
        later = listing("https://jobs.ashbyhq.com/new/0a1b2c3d-1111-2222-3333-444455556668", board="ashby/new", age_days=30)
        self.assertEqual(state.prepare(seen, [later])["recorded"], [])

    def test_upgrade_waits_for_both_trackers(self):
        with mock.patch.dict(sources.LAST_STATS, {sources.SIMPLIFY_NAME: 5}, clear=True):
            self.assertFalse(state.can_select({"https://a.com/x"}))
            self.assertTrue(state.can_select({state.KEYS_V2}))

    def test_board_that_is_down_stays_new(self):
        sources.LAST_STATS["failed_slugs"] = ["ashby/new"]
        seen = {state.KEYS_V2}
        state.prepare(seen, [])
        self.assertNotIn("board:ashby/new", seen)
        self.assertIn("board:greenhouse/old", seen)


class Selection(unittest.TestCase):
    def test_short_link_to_already_seen_job_is_skipped(self):
        l = listing("https://go.vansh.nyc/abc")
        resp = mock.Mock(headers={"Location": "https://boards.greenhouse.io/x/jobs/9?utm_source=v"})
        with mock.patch.object(sources.requests, "head", return_value=resp):
            seen = {"greenhouse:9"}
            self.assertEqual(bot.select_new([l], seen), [])
        self.assertIn("https://go.vansh.nyc/abc", seen)

    def test_same_job_twice_in_one_batch_alerts_once(self):
        pair = [listing("https://boards.greenhouse.io/x/jobs/9"), listing("https://go.vansh.nyc/abc")]
        resp = mock.Mock(headers={"Location": "https://x.com/careers?gh_jid=9"})
        with mock.patch.object(sources.requests, "head", return_value=resp):
            self.assertEqual(len(bot.select_new(pair, set())), 1)


class Pings(unittest.TestCase):
    def ping(self, title, loc="San Francisco, CA", company="Harvey"):
        return filters.deserves_ping(company, title, [loc])

    def test_startup_pings(self):
        self.assertTrue(self.ping("Software Engineer Intern"))
        self.assertTrue(self.ping("Engineering Intern (Summer 2027)", "New York"))
        self.assertTrue(self.ping("Machine Learning Intern", "London; New York, NY"))

    def test_no_ping_for_foreign_or_non_software(self):
        self.assertFalse(self.ping("Software Engineer Intern", "Berlin"))
        self.assertFalse(self.ping("Mechanical Engineering Intern"))
        self.assertFalse(self.ping("Software Engineer Intern", company="Harvey Nichols"))

    def test_original_watchlist_unchanged(self):
        self.assertTrue(self.ping("Mechanical Engineering Intern", "London", "SpaceX"))


class Feed(unittest.TestCase):
    """The dashboard's list must be exactly what was posted in Discord."""

    def test_feed_is_what_discord_got(self):
        jobs = [listing(f"https://x.com/{i}", company=f"C{i}", age_days=0) for i in range(4)]
        old = listing("https://x.com/old", company="Old")
        posted = []

        def post(_token, _channel, text):
            if "**C2**" in text:
                raise requests.ConnectionError("Discord hiccup")
            posted.append(text)

        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "alerts.jsonl")
            env = {"DISCORD_BOT_TOKEN": "x", "DISCORD_CHANNEL_ID": "1", "HEARTBEAT": "true", "GITHUB_ACTIONS": ""}
            seen = {state.KEYS_V2, old["normalized_url"], *state._known_boards()}
            with mock.patch.dict("os.environ", env), mock.patch.object(feed, "FILE", path), \
                    mock.patch.object(check, "post_message", post), mock.patch.object(check.time, "sleep"), \
                    mock.patch.object(sources, "fetch_all", return_value=[old, *jobs]), \
                    mock.patch.object(state, "state_exists", return_value=True), \
                    mock.patch.object(state, "load_seen", return_value=seen), mock.patch.object(state, "save_seen"):
                self.assertEqual(check.main(), 0)
            with open(path) as f:
                rows = [json.loads(line) for line in f]
        self.assertEqual([r["company"] for r in rows], ["C0", "C1", "C3"])
        self.assertEqual([r["company"] for r in rows], [t.split("**")[1] for t in posted if "🚨 **" in t])

    def test_old_alerts_are_trimmed(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(feed, "FILE", os.path.join(d, "a.jsonl")), \
                mock.patch.object(feed, "KEEP", 5), mock.patch.dict("os.environ", {"GITHUB_ACTIONS": ""}):
            with open(feed.FILE, "w") as f:
                f.writelines(f"{i}\n" for i in range(1006))
            feed.publish()
            with open(feed.FILE) as f:
                self.assertEqual(f.read().split(), ["1001", "1002", "1003", "1004", "1005"])


class Message(unittest.TestCase):
    def test_autofill_link(self):
        l = listing("https://x.com/a?b=(1)&c=2"); l["is_target"] = True
        with mock.patch.dict("os.environ", {"AUTOFILL_URL": "http://localhost:8765/"}):
            line = [x for x in bot.format_message(l).splitlines() if "autofill" in x][0]
        self.assertTrue(line.startswith("✍️ [Review & autofill](http://localhost:8765/open?u=https%3A%2F%2Fx.com"))
        self.assertEqual(line.count(")"), 1)
        with mock.patch.dict("os.environ", {"AUTOFILL_URL": ""}):
            self.assertNotIn("autofill", bot.format_message(l))


if __name__ == "__main__":
    unittest.main()
