"""Finds AWS accounts in the AWS CLI config (~/.aws/config), so an account can be given by its number or its
profile name and every environment of it is found: mc-secureaccess-prod, mc-secureaccess-work, ...

The last part of a profile name says the environment, so the profiles that only differ there belong together.
Nothing here talks to AWS and nothing is written; it only reads the config file.
"""
from __future__ import annotations

import configparser
import os
import re
from pathlib import Path

ACCOUNT = re.compile(r"\d{12}")
ROLE_ARN = re.compile(r"arn:aws[\w-]*:iam::(\d{12}):")
SPLIT = re.compile(r"[-_.]")
# Last part of a profile name -> the environment it names. work is the dev environment under another name; anything else stays as written (sec, ...).
ENV_WORDS = {"dev": "dev", "develop": "dev", "development": "dev", "sbx": "dev", "sandbox": "dev", "lab": "dev", "work": "dev",
             "stage": "stage", "stg": "stage", "staging": "stage", "nonp": "stage", "nonprod": "stage", "preprod": "stage",
             "uat": "stage", "test": "stage", "tst": "stage", "qa": "stage", "int": "stage",
             "mtf": "mtf", "prod": "prod", "prd": "prod", "production": "prod", "live": "prod"}
ORDER = ("dev", "stage", "mtf", "prod")


def config_path() -> Path:
    """OWL_AWS_CONFIG, else AWS_CONFIG_FILE, else ~/.aws/config (the same place the AWS CLI reads)."""
    return Path(os.environ.get("OWL_AWS_CONFIG") or os.environ.get("AWS_CONFIG_FILE") or Path.home() / ".aws" / "config")


def profiles(path: Path | None = None) -> list[dict]:
    """Every named profile in the config: {profile, account_id, region}. A profile whose account number is not
    written in the file (sso_account_id, or the role_arn of an assumed role) has an empty account_id."""
    path = path or config_path()
    if not path.is_file():
        return []
    parser = configparser.RawConfigParser(strict=False, interpolation=None)
    try:
        parser.read(path, encoding="utf-8-sig")
    except (configparser.Error, OSError, UnicodeDecodeError):
        return []
    out = []
    for section in parser.sections():
        words = section.split(None, 1)
        if words[0] != "profile" or len(words) != 2:
            continue  # [default], [sso-session x] and the like are not accounts
        values = {k.lower(): v.strip() for k, v in parser.items(section)}
        account = values.get("sso_account_id", "")
        if not ACCOUNT.fullmatch(account):
            found = ROLE_ARN.search(values.get("role_arn", ""))
            account = found.group(1) if found else ""
        out.append({"profile": words[1].strip(), "account_id": account, "region": values.get("region", "")})
    return out


def split_name(profile: str) -> tuple[str, str]:
    """mc-secureaccess-prod -> (mc-secureaccess, prod). A name with no separator has no environment part."""
    parts = SPLIT.split(profile)
    if len(parts) < 2 or not parts[-1]:
        return profile, ""
    return profile[: len(profile) - len(parts[-1]) - 1], parts[-1]


def env_of(word: str) -> str:
    return ENV_WORDS.get(word.lower(), "")


def member(p: dict) -> dict:
    base, word = split_name(p["profile"])
    return {**p, "base": base, "env_word": word, "env": env_of(word)}


def sort_key(m: dict):
    return (ORDER.index(m["env"]) if m["env"] in ORDER else len(ORDER), m["env_word"], m["profile"])


def resolve(query: str, path: Path | None = None) -> dict:
    """query: an account number, a profile name, or the shared part of the names (mc-secureaccess).
    Returns every environment of it: {query, found, base, matched, members, missing_account, config, config_found}."""
    path = path or config_path()
    q = str(query or "").strip()
    everyone = [member(p) for p in profiles(path)]
    out = {"query": q, "found": False, "base": "", "matched": "", "members": [], "config": str(path), "config_found": path.is_file()}
    if not q or not everyone:
        return out
    low = q.lower()
    if ACCOUNT.fullmatch(q):
        hits = [m for m in everyone if m["account_id"] == q]
    else:
        hits = [m for m in everyone if m["profile"].lower() == low]
        if not hits:  # the shared part of the names, or the start of one
            hits = [m for m in everyone if m["base"].lower() == low] or [m for m in everyone if m["profile"].lower().startswith(low)]
    if not hits:
        return out
    base = hits[0]["base"]
    # Several accounts may share a number-less query; keep to one family, the first match's.
    family = [m for m in everyone if m["base"] == base]
    out.update(found=True, base=base, members=sorted(family, key=sort_key),
               matched=hits[0]["profile"] if len(hits) == 1 else "")
    return out


def account_names() -> dict[str, str]:
    """Account number -> profile name for every profile that states its number (a fallback for labels)."""
    names: dict[str, str] = {}
    for p in profiles():
        if p["account_id"]:
            names.setdefault(p["account_id"], p["profile"])
    return names


def sso_cache_dir() -> Path:
    return Path(os.environ.get("OWL_AWS_SSO_CACHE") or Path.home() / ".aws" / "sso" / "cache")


def start_url_of(profile: str, path: Path | None = None) -> str:
    """The SSO start URL a profile signs in through: its own sso_start_url, or its sso-session's."""
    parser = configparser.RawConfigParser(strict=False, interpolation=None)
    try:
        parser.read(path or config_path(), encoding="utf-8-sig")
    except (configparser.Error, OSError, UnicodeDecodeError):
        return ""
    section = f"profile {profile}" if parser.has_section(f"profile {profile}") else profile
    if not parser.has_section(section):
        return ""
    url = parser.get(section, "sso_start_url", fallback="")
    session = parser.get(section, "sso_session", fallback="")
    if not url and session and parser.has_section(f"sso-session {session}"):
        url = parser.get(f"sso-session {session}", "sso_start_url", fallback="")
    return url.strip().rstrip("/#")


def session_expiry(profile: str, path: Path | None = None):
    """When the profile's SSO sign-in ends (a datetime in UTC), read from the AWS CLI's token cache
    (~/.aws/sso/cache): the newest token for the profile's start URL. None when there is no token."""
    from datetime import datetime, timezone
    url = start_url_of(profile, path)
    if not url:
        return None
    best = None
    try:
        files = list(sso_cache_dir().glob("*.json"))
    except OSError:
        return None
    import json
    for f in files:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not data.get("accessToken") or str(data.get("startUrl", "")).rstrip("/#") != url:
            continue
        text = str(data.get("expiresAt", "")).replace("Z", "+00:00")
        try:
            when = datetime.fromisoformat(text)
        except ValueError:
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        if best is None or when > best:
            best = when
    return best
