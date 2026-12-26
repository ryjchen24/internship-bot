"""SQLite-backed job queue and remembered answers."""

import hashlib
import json
import re
import sqlite3
import time

import sources

from . import config

# opened (shown as Saved) -> queued -> filling -> login | needs_you | ready | error -> submitted
# "removed" is hidden at once and deleted a few seconds later, so it can be undone.
ACTIVE = ("opened", "queued", "filling", "login", "needs_you", "ready", "error")


def connect() -> sqlite3.Connection:
    db = sqlite3.connect(config.DB_FILE, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS jobs(
            id TEXT PRIMARY KEY, url TEXT, company TEXT, title TEXT, status TEXT,
            message TEXT DEFAULT '', added REAL, updated REAL, data TEXT DEFAULT '{}');
        CREATE TABLE IF NOT EXISTS answers(
            question TEXT PRIMARY KEY, label TEXT, answer TEXT, updated REAL);
        CREATE TABLE IF NOT EXISTS postings(
            id TEXT PRIMARY KEY, data TEXT, tries INTEGER, at REAL);
        CREATE TABLE IF NOT EXISTS accounts(
            site TEXT PRIMARY KEY, company TEXT, email TEXT, how TEXT, at REAL);
    """)
    config.DB_FILE.chmod(0o600)
    return db


def job_id(url: str) -> str:
    return hashlib.sha1(sources.normalize_url(url).encode()).hexdigest()[:12]


def question_key(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", label.lower()).strip()[:300]


class Store:
    def __init__(self):
        self.db = connect()

    def add(self, url: str, company: str, title: str, **data) -> dict:
        jid, now = job_id(url), time.time()
        existing = self.get(jid)
        if existing:
            if existing["status"] == "removed":  # clicked again: they want it back
                self.set(jid, status="opened", message="")
            return self.get(jid)
        self.db.execute("INSERT INTO jobs(id,url,company,title,status,added,updated,data) VALUES(?,?,?,?,?,?,?,?)",
                        (jid, url, company, title, "opened", now, now, json.dumps(data)))
        return self.get(jid)

    def get(self, jid: str) -> dict | None:
        row = self.db.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
        return self._row(row) if row else None

    @staticmethod
    def _row(row) -> dict:
        d = dict(row)
        return json.loads(d.pop("data")) | d

    def list(self) -> list[dict]:
        return [self._row(r) for r in self.db.execute("SELECT * FROM jobs WHERE status != 'removed' ORDER BY added DESC")]

    def find(self, link: str) -> dict | None:
        """The job added from this alert, whose real address may differ from
        the tracker short link the alert carried."""
        return next((j for j in self.list() if link in (j["id"], j.get("link"))), None)

    def delete(self, jid: str) -> None:
        self.db.execute("DELETE FROM jobs WHERE id=?", (jid,))

    def purge(self) -> None:
        """Clear out removed jobs left over from the last run."""
        self.db.execute("DELETE FROM jobs WHERE status IN ('removed', 'skipped')")

    def set(self, jid: str, **changes) -> None:
        cols = {k: changes.pop(k) for k in ("status", "message", "company", "title") if k in changes}
        if changes:
            row = self.db.execute("SELECT data FROM jobs WHERE id=?", (jid,)).fetchone()
            if not row:
                return  # removed while something was still working on it
            cols["data"] = json.dumps(json.loads(row["data"]) | changes)
        cols["updated"] = time.time()
        self.db.execute(f"UPDATE jobs SET {','.join(k + '=?' for k in cols)} WHERE id=?", (*cols.values(), jid))

    def posting(self, link: str) -> dict | None:
        """What was read from an alert's page, with `tries` and `at`."""
        row = self.db.execute("SELECT * FROM postings WHERE id=?", (link,)).fetchone()
        return json.loads(row["data"]) | {"tries": row["tries"], "at": row["at"]} if row else None

    def keep_posting(self, link: str, data: dict) -> None:
        self.db.execute("INSERT INTO postings VALUES(?,?,1,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data, tries=tries+1, at=excluded.at",
                        (link, json.dumps(data), time.time()))

    def drop_old_postings(self, days: float) -> None:
        self.db.execute("DELETE FROM postings WHERE at < ?", (time.time() - days * 86400,))

    def remember(self, label: str, answer: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO answers VALUES(?,?,?,?)",
                        (question_key(label), label, answer, time.time()))

    def forget(self, question: str) -> None:
        self.db.execute("DELETE FROM answers WHERE question=?", (question,))

    def answers(self) -> dict[str, dict]:
        return {r["question"]: dict(r) for r in
                self.db.execute("SELECT * FROM answers ORDER BY updated DESC")}

    def keep_account(self, site: str, company: str, email: str, how: str) -> None:
        """Where you have an account and how to get in. Never the password,
        which is in the Keychain. how: made | google | chrome | saved | trying."""
        self.db.execute("INSERT OR REPLACE INTO accounts VALUES(?,?,?,?,?)", (site, company, email, how, time.time()))

    def drop_account(self, site: str) -> None:
        self.db.execute("DELETE FROM accounts WHERE site=?", (site,))

    def accounts(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM accounts ORDER BY at DESC")]
