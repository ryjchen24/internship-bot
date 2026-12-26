"""Tests delete the job list, profile and resume of whatever folder they run in,
so they must never run in the real one. Importing any test here either points the
app at a temporary folder or, if it's too late for that, stops."""

import os
import sys
import tempfile
from pathlib import Path

REAL = Path("~/.internship-autofill").expanduser().resolve()

os.environ.setdefault("AUTOFILL_HOME", tempfile.mkdtemp(prefix="autofill-test-"))
os.environ["AUTOFILL_FAKE_KEYCHAIN"] = "1"  # never touch your real passwords
_config = sys.modules.get("autofill.config")
_homes = [Path(os.environ["AUTOFILL_HOME"])] + ([_config.HOME] if _config else [])
if any(h.expanduser().resolve() == REAL or REAL in h.expanduser().resolve().parents for h in _homes):
    raise SystemExit("Refusing to run: these tests would erase your real data in ~/.internship-autofill")
if _config and not _config.FAKE_KEYCHAIN:
    raise SystemExit("Refusing to run: these tests would reach your real Keychain")
