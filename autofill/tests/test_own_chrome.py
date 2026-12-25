"""The engine tests again, through the Playwright Extension as in your own Chrome.

Needs a test browser and an unpacked copy of the extension, so it is skipped
unless both are given (branded Chrome can't load unpacked extensions):
  AUTOFILL_TEST_BROWSER=<Chrome for Testing binary> AUTOFILL_TEST_EXTENSION=<folder> \\
    python -m unittest autofill.tests.test_own_chrome"""

import asyncio
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote, urlencode

from autofill.tests import test_engine  # first: it points AUTOFILL_HOME at a test folder
from autofill import config, engine as engine_mod, own_chrome

BROWSER, EXTENSION = os.environ.get("AUTOFILL_TEST_BROWSER"), os.environ.get("AUTOFILL_TEST_EXTENSION")


class Settings(unittest.TestCase):
    def test_token_is_cleaned_and_kept_private(self):
        config.ensure_home()
        self.assertEqual(own_chrome.clean_token(' PLAYWRIGHT_MCP_EXTENSION_TOKEN="abc-DEF_123" \n'), "abc-DEF_123")
        self.assertEqual(own_chrome.clean_token("https://evil.com/?a=b c"), "")
        own_chrome.save("abc-DEF_123", "Profile 8")
        self.assertEqual(config.OWN_CHROME_FILE.stat().st_mode & 0o777, 0o600)
        self.assertEqual(own_chrome.connection(own_chrome.load())["endpoint_url"], "extension://chrome/Profile%208")
        self.assertEqual(own_chrome.connection(own_chrome.load())["headers"]["x-playwright-extension-tab-group"], "false")
        own_chrome.clear()
        self.assertIsNone(own_chrome.load())

    def test_picks_the_profile_that_has_the_extension(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(config, "CHROME_DATA", Path(d)):
            self.assertIsNone(own_chrome.find_profile())
            for name in ("Default", "Profile 2", "Profile 8"):
                (Path(d) / name / "Extensions" / (own_chrome.EXTENSION if name != "Default" else "other")).mkdir(parents=True)
            info = {"profile": {"last_used": "Profile 8", "info_cache": {"Profile 8": {"name": "Work", "user_name": "me@example.com"}}}}
            (Path(d) / "Local State").write_text(json.dumps(info))
            self.assertEqual(own_chrome.find_profile(), "Profile 8")
            self.assertEqual(own_chrome.describe("Profile 8"), "Work (me@example.com)")


@unittest.skipUnless(BROWSER and EXTENSION, "needs a test browser and the extension")
class OwnChromeTests(test_engine.EngineTests):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        from playwright.async_api import async_playwright
        self.dir = tempfile.mkdtemp(prefix="own-chrome-test-")
        self.chrome = subprocess.Popen(
            [BROWSER, "--headless=new", f"--user-data-dir={self.dir}", "--remote-debugging-port=0", "--no-first-run",
             f"--load-extension={EXTENSION}", f"--disable-extensions-except={EXTENSION}", "data:text/html,yours"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        port = Path(self.dir, "DevToolsActivePort")
        while not (port.exists() and port.read_text().strip()):
            await asyncio.sleep(0.1)
        self.admin_pw = await async_playwright().start()
        admin = await self.admin_pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port.read_text().split()[0]}")
        self.window = admin.contexts[0]
        page = await self.window.new_page()
        await page.goto(f"chrome-extension://{own_chrome.EXTENSION}/manage.html")
        await page.wait_for_function("localStorage.getItem('auth-token')")
        own_chrome.save(await page.evaluate("localStorage.getItem('auth-token')"), "Default")
        # Extensions from the Web Store can't open local files by default. One
        # loaded for testing can, which would hide upload problems.
        await page.goto("chrome://extensions")
        await page.evaluate("""async id => {
            await chrome.developerPrivate.updateProfileConfiguration({inDeveloperMode: true});
            await chrome.developerPrivate.updateExtensionConfiguration({extensionId: id, fileAccess: false}); }""", own_chrome.EXTENSION)
        await asyncio.sleep(1.5)
        info = await page.evaluate("id => chrome.developerPrivate.getExtensionInfo(id)", own_chrome.EXTENSION)
        self.assertFalse(info["fileAccess"]["isActive"])
        await page.close()
        # A hidden browser can't be handed links by a second launch, as yours is.
        opener = Path(self.dir, "opener")
        opener.write_text(f'#!/bin/bash\nprintf %s "${{@: -1}}" > "{self.dir}/l.tmp"; mv "{self.dir}/l.tmp" "{self.dir}/link"\n')
        opener.chmod(0o755)
        self.opener = asyncio.create_task(self._open_links())
        config.OWN_CHROME_URL = "extension://chromium/Default?" + urlencode({"executablePath": str(opener), "userDataDir": self.dir}, quote_via=quote)

    async def _open_links(self):
        link = Path(self.dir, "link")
        while True:
            await asyncio.sleep(0.05)
            if link.exists():
                url = link.read_text()
                link.unlink()
                await (await self.window.new_page()).goto(url)

    async def asyncTearDown(self):
        try:
            if not self.engine.browser:
                self.engine.browser = mock.AsyncMock()
            self.engine.pw = self.engine.pw or mock.AsyncMock()
            await super().asyncTearDown()
        finally:
            self.opener.cancel()
            await self.admin_pw.stop()
            self.chrome.terminate()
            self.chrome.wait(10)
            own_chrome.clear()
            config.OWN_CHROME_URL = ""

    def urls(self):
        return [p.url for p in self.window.pages]

    async def restart(self):
        await self.engine.disconnect()
        await self.engine.pw.stop()
        self.engine = engine_mod.Engine(self.store)

    async def test_opens_beside_your_tabs_and_leaves_no_blank_ones(self):
        await self.engine.try_own()
        self.assertIsNone(self.engine.browser, "nothing to do, so it lets go")
        self.assertEqual(self.urls(), ["data:text/html,yours"])
        await self.run_job("/form")
        self.assertEqual(len(self.urls()), 2)
        self.assertEqual([p.url for p in self.engine.browser.contexts[0].pages], [self.urls()[1]], "your own tabs stay out of reach")

    async def test_tabs_are_not_grouped(self):
        await self.run_job("/form")
        await self.run_job("/form2")
        page = await self.window.new_page()
        await page.goto(f"chrome-extension://{own_chrome.EXTENSION}/manage.html")
        groups = await page.evaluate("chrome.tabs.query({}).then(t => t.map(x => x.groupId))")
        self.assertEqual(await page.evaluate("chrome.tabGroups.query({}).then(g => g.length)"), 0)
        self.assertEqual(set(groups), {-1})
        self.assertGreaterEqual(len(groups), 4)
        await page.close()

    async def test_restart_leaves_the_form_open_and_says_so(self):
        jid = (await self.run_job("/form"))["id"]
        await self.restart()
        self.assertFalse(self.engine.tab_open(jid))
        self.assertIn("still open in Chrome", self.store.get(jid)["message"])
        self.assertFalse(await self.engine.show(jid))
        self.assertIsNone(self.engine.browser, "looking must not touch Chrome")
        self.assertEqual(len(self.urls()), 2, "the form is still there for you")

    async def test_refill_replaces_the_tab(self):
        jid = (await self.run_job("/form"))["id"]
        self.engine.start(jid)
        await self.engine.tasks[jid]
        self.assertEqual(len(self.urls()), 2)

    async def test_closed_tab_is_noticed(self):
        jid = (await self.run_job("/form"))["id"]
        await self.window.pages[-1].close()
        await asyncio.sleep(0.3)
        await self.engine.notice_submitted()
        self.assertFalse(await self.engine.show(jid))
        self.assertFalse(self.engine.tab_open(jid))
        self.assertEqual(self.urls(), ["data:text/html,yours"])

    async def test_lets_go_of_chrome_once_applied(self):
        jid = (await self.run_job("/form"))["id"]
        self.store.set(jid, status="submitted")
        await self.engine.notice_submitted()
        self.assertIsNone(self.engine.browser)
        self.assertEqual(len(self.urls()), 2, "the tab stays open")

    async def test_wrong_token_is_explained_without_showing_it(self):
        own_chrome.save("wrong-token-123", "Default")
        real = own_chrome.connection
        with mock.patch.object(own_chrome, "connection", lambda s: real(s) | {"timeout": 3000}):
            job = await self.run_job("/form")
        self.assertEqual(job["status"], "error")
        self.assertIn("paste its token again", job["message"])
        self.assertNotIn("wrong-token", job["message"])


if __name__ == "__main__":
    unittest.main()
