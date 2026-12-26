"""Using your everyday Chrome, through the Playwright Extension, so forms open
as tabs in the window you already have, signed in as you.

The site can only control tabs it opened. The extension's token lets it connect
without asking each time; it is kept in ~/.internship-autofill, readable only by
you, and is never sent back to the page."""

import json
import re
from urllib.parse import quote

from . import config

EXTENSION = "mmlmfjhmonkocbjadbfplnigmagldckm"
CLIENT = "Internship autofill"


def load() -> dict | None:
    """{token, profile}, or None when the separate window is used."""
    try:
        data = json.loads(config.OWN_CHROME_FILE.read_text("utf-8"))
        return data if data["token"] and data["profile"] else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save(token: str, profile: str) -> None:
    tmp = config.OWN_CHROME_FILE.with_suffix(".tmp")
    tmp.touch(mode=0o600)
    tmp.write_text(json.dumps({"token": token, "profile": profile}), "utf-8")
    tmp.replace(config.OWN_CHROME_FILE)


def clear() -> None:
    config.OWN_CHROME_FILE.unlink(missing_ok=True)


def clean_token(text: str) -> str:
    """The token itself, from whatever was copied off the extension's page."""
    token = re.sub(r"^\s*PLAYWRIGHT_MCP_EXTENSION_TOKEN\s*[=:]\s*", "", text).strip().strip("\"'")
    return token if re.fullmatch(r"[\w.~+/=-]{8,300}", token) else ""


def _profiles() -> dict:
    try:
        return json.loads((config.CHROME_DATA / "Local State").read_text("utf-8"))["profile"]
    except (OSError, ValueError, KeyError):
        return {}


def find_profile() -> str | None:
    """The Chrome profile that has the extension (the last used, if several)."""
    found = sorted(p.parent.parent.name for p in config.CHROME_DATA.glob(f"*/Extensions/{EXTENSION}"))
    last = _profiles().get("last_used")
    return last if last in found else found[0] if found else None


def describe(profile: str) -> str:
    about = (_profiles().get("info_cache") or {}).get(profile) or {}
    name, email = about.get("name") or profile, about.get("user_name")
    return f"{name} ({email})" if email else name


def email(profile: str) -> str:
    """The Google account that Chrome profile is signed in to."""
    return ((_profiles().get("info_cache") or {}).get(profile) or {}).get("user_name") or ""


def connection(settings: dict) -> dict:
    """Arguments for connect_over_cdp."""
    return {
        "endpoint_url": config.OWN_CHROME_URL or f"extension://chrome/{quote(settings['profile'])}",
        "no_defaults": True,  # leave your own Chrome's settings alone
        "timeout": 20000,
        "headers": {
            "x-playwright-extension-token": settings["token"],
            "x-playwright-extension-client-name": CLIENT,
            # Plain tabs. The extension can only find old tabs again by their
            # group, so a form left open can't be picked up after a restart.
            "x-playwright-extension-tab-group": "false",
        }}
