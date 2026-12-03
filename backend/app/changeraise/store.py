"""Where Change Raise keeps its files, and its settings. Everything is under backend/data,
which Git ignores: requests, screenshots, traces and the browser profile hold internal data."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.changeraise.model import DEFAULT_FIELD_MAP, FieldMap, load_field_map

BACKEND = Path(__file__).resolve().parents[2]


def folder() -> Path:
    if os.environ.get("OWL_CHANGE_RAISE_DIR"):
        return Path(os.environ["OWL_CHANGE_RAISE_DIR"])
    db = Path(os.environ.get("OWL_DB_PATH", BACKEND / "data/owl.db"))
    return db.parent / "change-raise"


def runs_folder() -> Path:
    return folder() / "runs"


def profile_folder() -> Path:
    """The browser profile: SSO cookies stay here between runs, so you sign in rarely."""
    return folder() / "browser-profile"


def write_json(path: Path, value):
    """Replace a file whole, so a reader never sees half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(value, f, indent=2, default=str)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return default


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Your installed Google Chrome by default: corporate SSO and device checks trust it.
    # "chromium" uses Playwright's own browser (python -m playwright install chromium).
    browser: Literal["chrome", "msedge", "chromium"] = "chrome"
    executable_path: str = Field(default="", max_length=1000)
    headless: bool = False
    slow_mo_ms: int = Field(default=150, ge=0, le=2000)
    login_timeout_s: int = Field(default=300, ge=10, le=1800)
    step_timeout_s: int = Field(default=20, ge=3, le=120)
    # Leave the window open after filling, for you to check (and save, in Fill mode).
    keep_open: bool = True
    trace: bool = True


def settings() -> Settings:
    return Settings.model_validate(read_json(folder() / "settings.json", {}) or {})


def save_settings(value: Settings):
    write_json(folder() / "settings.json", value.model_dump())


def field_map_path() -> Path:
    return folder() / "fields.json"


def field_map() -> tuple[FieldMap, bool]:
    """The field map in use, and whether it is your edited copy (else the shipped default)."""
    path = field_map_path()
    if path.exists():
        return load_field_map(path), True
    return load_field_map(DEFAULT_FIELD_MAP), False
