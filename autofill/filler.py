"""Reads and fills form controls in a Playwright page. Never submits.

Every click goes through `click`, which refuses anything that looks like a
submit button, and GUARD blocks form submission while the bot is typing."""

import mimetypes
import re
from pathlib import Path

from playwright.async_api import Error as PWError, Frame, Locator, Page

from .policy import MONTHS, match_option, pick_degree, pick_month, pick_refusal, pick_source

FORMS_JS = (Path(__file__).parent / "forms.js").read_text("utf-8")
SKIP_FRAMES = re.compile(r"captcha|google\.com|gstatic|doubleclick|facebook|intercom|stripe\.com|hotjar", re.I)
SUBMIT = re.compile(r"\b(submit|send (my )?application|finish application|complete application|apply now|easy apply|quick apply)\b", re.I)
OPTION = "[role=option], [data-automation-id=promptOption], .dropdown-results > .dropdown-location"

# Long dropdowns load in pages, so what's showing may not be everything:
# search them by typing instead of trusting the visible list.
LONG_LIST = 80

GUARD_ON = """() => {
  window.__afGuard = true;
  if (window.__afGuardSet) return;
  window.__afGuardSet = true;
  window.addEventListener('submit', e => {
    if (window.__afGuard) { e.preventDefault(); e.stopImmediatePropagation(); }
  }, true);
  for (const m of ['submit', 'requestSubmit']) {
    const real = HTMLFormElement.prototype[m];
    HTMLFormElement.prototype[m] = function (...a) { if (!window.__afGuard) return real.apply(this, a); };
  }
}"""
GUARD_OFF = "() => { window.__afGuard = false; }"


class SubmitBlocked(RuntimeError):
    pass


async def click(loc: Locator, **kw) -> None:
    text = await loc.evaluate(
        "e => [e.innerText || e.value || '', e.getAttribute('aria-label') || ''].join(' ').slice(0, 300)")
    if await loc.evaluate("e => ['BUTTON','A','INPUT'].includes(e.tagName) || e.getAttribute('role') === 'button'") \
            and SUBMIT.search(text):
        raise SubmitBlocked(f"refused to click {text.strip()[:60]!r}")
    await loc.click(**{"timeout": 4000, **kw})


def frames(page: Page) -> list[Frame]:
    return [f for f in page.frames if not SKIP_FRAMES.search(f.url)]


async def guard(page: Page, on: bool) -> None:
    for f in frames(page):
        try:
            await f.evaluate(GUARD_ON if on else GUARD_OFF)
        except PWError:
            pass  # frame navigated away


async def extract(page: Page) -> list[dict]:
    """All questions on the page, in order. Safe to call repeatedly: uids are
    stable, and it re-tags controls the site has re-rendered."""
    out = []
    for f in frames(page):
        try:
            out += await f.evaluate(FORMS_JS)
        except PWError:
            continue
    return out


async def find(page: Page, uid: str, index: int = 0) -> Locator | None:
    for f in frames(page):
        loc = f.locator(f'[data-af="{uid}"][data-af-i="{index}"]')
        try:
            if await loc.count():
                return loc.first
        except PWError:
            continue
    return None


async def _visible_options(loc: Locator) -> list[Locator]:
    """Open dropdown options belonging to this control (or, failing that, any)."""
    frame = await (await loc.element_handle()).owner_frame()
    owned = await loc.evaluate("e => e.getAttribute('aria-controls') || e.getAttribute('aria-owns') || ''")
    for scope in ([f'[id="{i}"]' for i in owned.split()] + ["body"]):
        opts = frame.locator(scope).locator(OPTION)
        found = [o for o in await opts.all() if await o.is_visible()]
        if found:
            return found
    return []


async def _texts(opts: list[Locator]) -> list[str]:
    return [re.sub(r"\s+", " ", (await o.inner_text())).strip() for o in opts]


async def _close(page: Page, loc: Locator) -> None:
    try:
        await loc.press("Escape", timeout=1000)
    except PWError:
        await page.keyboard.press("Escape")


async def read_options(page: Page, field: dict) -> list[str]:
    """Open a dropdown, read its choices, close it. [] for search-as-you-type."""
    loc = await find(page, field["uid"])
    if not loc:
        return []
    try:
        await click(loc)
        opts = []
        for _ in range(4):
            await page.wait_for_timeout(120)
            opts = await _visible_options(loc)
            if opts:
                break
        texts = await _texts(opts[:300])
        await _close(page, loc)
        return [t for t in texts if t and not re.match(r"(no (options|results)|loading|start typing|select one$)", t, re.I)]
    except (PWError, SubmitBlocked):
        return []


async def holds(page: Page, uid: str, name: str) -> bool:
    """Is a file called `name` already shown in this upload box? Sites empty
    the box itself once they've taken a file."""
    loc = await find(page, uid)
    return bool(loc) and await loc.evaluate("""(e, name) => {
        if ([...(e.files || [])].length) return true;
        for (let n = e.parentElement, d = 0; n && d < 6 && n !== document.body; n = n.parentElement, d++) {
          if ([...n.querySelectorAll('input[type=file]')].some(x => x !== e)) return false;
          if (n.textContent.includes(name)) return true;
        }
        return false; }""", name)


async def fill(page: Page, field: dict, values: list[str]) -> tuple[bool, str]:
    """Put `values` into one control. Returns (worked, note)."""
    values = [v for v in values if v]
    try:
        loc = await find(page, field["uid"])
        if not loc:
            await extract(page)  # the site re-rendered; re-tag and look again
            loc = await find(page, field["uid"])
        if not loc:
            return False, "This question is no longer on the page"
        return await _fill(page, loc, field, values)
    except SubmitBlocked as e:
        return False, str(e)
    except PWError as e:
        return False, "Couldn't fill this one: " + str(e).split("\n")[0][:120]


async def _fill(page: Page, loc: Locator, field: dict, values: list[str]) -> tuple[bool, str]:
    kind = field["kind"]
    if kind in ("text", "textarea"):
        value = values[0] if values else ""
        if field.get("inputType") == "number":
            m = re.search(r"\d+(\.\d+)?", value)
            value = m.group() if m else ""
        await loc.fill(value, timeout=4000)
        await loc.evaluate("e => e.dispatchEvent(new Event('blur', {bubbles: true}))")
        got = await loc.input_value()
        # Phone widgets reformat; compare what matters.
        same = got.strip() == value.strip() or (re.sub(r"\D", "", got) == re.sub(r"\D", "", value) != "") or (
            got.isdigit() and value.isdigit() and int(got) == int(value))  # a date box may drop the 0 in 04
        return (True, "") if same else (False, f"The site changed this to {got[:60]!r}")

    if kind == "file":
        # Hand over the contents, not the path: Chrome won't let an extension
        # open files on your Mac unless you switch that on for it.
        paths = [Path(v) for v in values]
        await loc.set_input_files([{"name": p.name, "mimeType": mimetypes.guess_type(p.name)[0] or "application/octet-stream",
                                    "buffer": p.read_bytes()} for p in paths], timeout=15000)
        await page.wait_for_timeout(500)
        return True, ""

    if kind == "select":
        choice = match_option(values[0] if values else "", field["options"])
        if not choice:
            return False, "None of the choices matched"
        await loc.select_option(label=choice, timeout=4000)
        return True, ""

    if kind in ("radio", "checkboxes", "checkbox", "yesno"):
        if kind == "checkbox":
            want = {0} if values and values[0].lower() in ("yes", "true", "checked") else set()
        else:
            picks = [match_option(v, field["options"]) for v in values]
            if not picks or None in picks:
                return False, "None of the choices matched"
            want = {field["options"].index(p) for p in picks}
        n = 1 if kind == "checkbox" else len(field["options"])
        for i in range(n):
            item = await find(page, field["uid"], i)
            if not item:
                continue
            if kind == "yesno":
                if i in want:
                    await click(item)
            elif (await item.is_checked()) != (i in want) and (kind != "radio" or i in want):
                label = item.locator("xpath=ancestor::label[1]")
                target = item if await item.is_visible() else label if await label.count() else item
                await target.click(timeout=3000, force=target is item)
                if (await item.is_checked()) != (i in want):
                    await item.evaluate("e => e.click()")
        return True, ""

    if kind in ("combobox", "listbox"):
        return await _pick(page, loc, field, values)
    return False, f"Unsupported control ({kind})"


async def _pick(page: Page, loc: Locator, field: dict, values: list[str]) -> tuple[bool, str]:
    if not values:
        return False, "No answer"
    for value in values if field.get("multi") else values[:1]:
        # Fixed list: open and choose. Search box: type, wait, choose.
        attempts = [None] if kind_is_list(field) else [value, value.split(",")[0]]
        any_source = field.get("category") == "source" and field.get("basis") == "profile"
        if any_source and not kind_is_list(field):
            attempts = [value, "Website", "LinkedIn", "Other"]
        chosen = None
        for query in attempts:
            await click(loc)
            if query is not None:
                await loc.fill("", timeout=3000)
                await loc.press_sequentially(query[:80], delay=15)
                if field.get("enter"):
                    await loc.press("Enter")
            opts, texts = [], []
            for _ in range(20):
                await page.wait_for_timeout(200)
                opts = await _visible_options(loc)
                texts = await _texts(opts)
                chosen = value if value in texts else _special(field, value, texts) or (
                    None if any_source else match_option(value, texts, strict=query is None))  # "Career" isn't "Career Fair"
                if chosen:
                    break
                if query is None and opts:
                    break
            if chosen:
                await opts[texts.index(chosen)].click(timeout=3000)
                await page.wait_for_timeout(120)
                if not await _drill_down(page, loc, field, value, texts):
                    await _close(page, loc)
                    return False, f"{chosen[:60]!r} opened more choices and none clearly fit"
                break
            if query is not None:
                await loc.fill("", timeout=3000)
            await _close(page, loc)
        if not chosen:
            return False, f"Couldn't find {value[:60]!r} in the list"
    return True, ""


def _special(field: dict, value: str, texts: list[str]) -> str | None:
    """Choices picked by meaning, for lists that couldn't be read beforehand."""
    category = field.get("category")
    if category == "source":
        return pick_source(texts, field.get("company", "")) if field.get("basis") == "profile" else None
    if category == "college_date" and value.lower() in MONTHS:
        return pick_month(MONTHS.index(value.lower()) + 1, texts)
    if category == "education":
        return pick_degree(value, texts, field.get("now", ""))
    return pick_refusal(texts) if category == "opt_in" and value == "No" else None


async def _drill_down(page: Page, loc: Locator, field: dict, value: str, before: list[str]) -> bool:
    """Workday sorts some lists into folders: picking "Career Site" may open
    another list. Keep choosing until something is actually selected."""
    if not field.get("enter"):
        return True
    for _ in range(3):
        texts, opts = before, []
        for _ in range(10):
            if await loc.evaluate("e => !!e.closest('[data-automation-id=multiSelectContainer]')?.querySelector('[data-automation-id=selectedItem]')"):
                return True
            opts = await _visible_options(loc)
            texts = await _texts(opts)
            if texts and texts != before:
                break
            await page.wait_for_timeout(200)
        if not texts or texts == before:
            return not opts  # the list closed, so the pick was taken
        chosen = _special(field, value, texts) or (None if field.get("category") == "source" and field.get("basis") == "profile" else match_option(value, texts))
        if not chosen and field.get("category") == "source":
            chosen = pick_source(texts, field.get("company", ""))
        chosen = chosen or (texts[0] if len(texts) == 1 else None)
        if not chosen:
            return False
        await opts[texts.index(chosen)].click(timeout=3000)
        before = texts
    return False


def kind_is_list(field: dict) -> bool:
    return field["kind"] == "listbox" or 0 < len(field.get("options") or []) < LONG_LIST
