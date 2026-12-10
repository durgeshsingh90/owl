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


def record_check(profile, ok, error=""):
    """What a live sts get-caller-identity said, now."""
    _upsert(profile, signed_in=1 if ok else 0, error="" if ok else (error or ""), checked_at=time.time())


def set_task(profile, state, **extra):
    """The sign-in task of an account: running, done, failed, ended."""
    fields = {"task_state": state}
    for k in ("started", "finished", "message"):
        if k in extra:
            fields["task_" + k] = extra[k]
    _upsert(profile, **fields)
