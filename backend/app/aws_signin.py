"""The current sign-in state of every AWS account, in one SQLite table (inventory/_owl/signin.db). Everything that shows
or decides who is signed in (the side bar, the top bar, the Login column, the sync steps) reads this, and everything that
learns something (a check, a login finishing) writes it, so they never disagree."""

import sqlite3
import time
from contextlib import closing

SCHEMA = """CREATE TABLE IF NOT EXISTS signin (
    profile TEXT PRIMARY KEY,
    signed_in INTEGER,            -- 1 signed in, 0 not, NULL not checked yet
    error TEXT DEFAULT '',        -- why not, from the last check
    checked_at REAL,              -- when it was checked (epoch seconds)
    signed_at REAL,               -- when this session was signed in (epoch seconds)
    expires_at REAL,              -- when this session ends (epoch seconds)
    task_state TEXT,              -- running | done | failed | ended | NULL (no login started)
    task_started TEXT, task_finished TEXT, task_message TEXT DEFAULT ''
)"""


def _db():
    from app.api import aws_inventory as inv
    path = inv.folder() / "_owl" / "signin.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute(SCHEMA)
    have = {r["name"] for r in db.execute("PRAGMA table_info(signin)")}
    for column in ("signed_at", "expires_at"):  # a table made before these existed
        if column not in have:
            db.execute(f"ALTER TABLE signin ADD COLUMN {column} REAL")
    return db


def all_rows():
    with closing(_db()) as db:
        return {r["profile"]: dict(r) for r in db.execute("SELECT * FROM signin")}


def get(profile):
    return all_rows().get(profile) or {}


def _upsert(profile, **fields):
    with closing(_db()) as db:
        db.execute("INSERT OR IGNORE INTO signin (profile) VALUES (?)", (profile,))
        sets = ", ".join(f"{k} = ?" for k in fields)
        db.execute(f"UPDATE signin SET {sets} WHERE profile = ?", [*fields.values(), profile])
        db.commit()


SESSION_SECONDS = 12 * 3600  # a sign-in lasts 12 hours


def record_check(profile, ok, error="", signed_hint=None):
    """What a live sts get-caller-identity said, now. signed_hint is when the sign-in happened (the SSO cache file's
    time). A session is new when it was not signed in before or the hint moved later (a new login); the same session
    keeps its sign-in time, and ends 12 hours after it."""
    now = time.time()
    if not ok:
        _upsert(profile, signed_in=0, error=error or "", checked_at=now, signed_at=None, expires_at=None)
        return
    before = get(profile)
    at = min(signed_hint, now) if signed_hint else None
    new_session = before.get("signed_in") != 1 or not before.get("signed_at") or (at and at > before["signed_at"] + 60)
    signed = (at or now) if new_session else before["signed_at"]
    _upsert(profile, signed_in=1, error="", checked_at=now, signed_at=signed, expires_at=signed + SESSION_SECONDS)


def set_task(profile, state, **extra):
    """The sign-in task of an account: running, done, failed, ended."""
    fields = {"task_state": state}
    for k in ("started", "finished", "message"):
        if k in extra:
            fields["task_" + k] = extra[k]
    _upsert(profile, **fields)
