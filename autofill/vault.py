"""Passwords for job-site accounts, kept in your Mac's Keychain.

Each account the app makes gets its own random password. They never go into the
database, the log, the dashboard page or the model. You can see them in the
Keychain Access app by searching for "Internship autofill"."""

import re
import secrets
import string
import subprocess

from . import config

SERVICE = "Internship autofill: "
SHARED = "your saved password"  # the one you type on the Profile page
TOOL = "/usr/bin/security"
_fake: dict[str, str] = {}  # tests only


class VaultError(RuntimeError):
    pass


def new_password() -> str:
    """Meets the usual rules: 16 long, with upper, lower, digit and symbol."""
    sets = (string.ascii_lowercase, string.ascii_uppercase, string.digits, "!@#$")
    while True:
        word = "".join(secrets.choice("".join(sets)) for _ in range(16))
        # Starts with a letter, and has no run of three the same.
        if all(any(c in s for c in word) for s in sets) and word[0].isalpha() and not re.search(r"(.)\1\1", word):
            return word


def _name(site: str) -> str:
    if not re.fullmatch(r"[\w.:/ -]{1,200}", site):
        raise VaultError("That isn't a site name")
    return SERVICE + site


def save(site: str, password: str) -> None:
    name = _name(site)
    if not password or not password.isascii() or not password.isprintable():
        raise VaultError("Use a password with only plain letters, numbers and symbols")
    if config.FAKE_KEYCHAIN:
        _fake[site] = password
        return
    # Through stdin and in hex, so it never shows in the list of running programs.
    line = f'add-generic-password -U -a "autofill" -s "{name}" -X {password.encode().hex()}\n'
    subprocess.run([TOOL, "-i"], input=line, capture_output=True, text=True, timeout=20)
    if load(site) != password:
        raise VaultError("Couldn't save the password in your Keychain")


def load(site: str) -> str:
    """"" if there isn't one."""
    name = _name(site)
    if config.FAKE_KEYCHAIN:
        return _fake.get(site, "")
    try:
        found = subprocess.run([TOOL, "find-generic-password", "-a", "autofill", "-s", name, "-w"],
                               capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired:  # the Keychain is locked and is asking you
        return ""
    return found.stdout.rstrip("\n") if found.returncode == 0 else ""


def delete(site: str) -> None:
    name = _name(site)
    if config.FAKE_KEYCHAIN:
        _fake.pop(site, None)
        return
    subprocess.run([TOOL, "delete-generic-password", "-a", "autofill", "-s", name], capture_output=True, timeout=20)
