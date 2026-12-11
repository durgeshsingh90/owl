"""AWS Inventory, the redesigned screens: accounts and sync, best-match search, the changes feed,
the subnet map and Log in to all.

Everything here reads what the existing scripts wrote (inventory.db, aws_accounts.json, the sync's
live.json) through app.api.aws_inventory, and changes things only by running those scripts. The way
accounts are synced does not change. What the app keeps of its own (display names, prod or non-prod,
which changes were seen, the login script's path and its last result) is in the inventory folder,
_owl/ui.json, next to the data it describes and out of git.
"""

import ipaddress
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
from contextlib import closing

from app import aws_signin as signin_store
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app import aws_config
from app.api import aws_inventory as inv

router = APIRouter(prefix="/api/aws-inventory")

ENVS = ("dev", "stage", "mtf", "prod")
# Words in a profile name that say which environment it is; the first list that matches wins.
ENV_WORDS = (("mtf", {"mtf"}), ("prod", {"prod", "prd", "production", "live"}),
             ("stage", {"stage", "stg", "staging", "nonp", "nonprod", "preprod", "uat", "test", "tst", "qa", "int"}),
             ("dev", {"dev", "develop", "development", "sbx", "sandbox", "lab", "work"}))
PROFILE = re.compile(r"[\w.@+-]{1,128}")
REGION = re.compile(r"[a-z]{2}(-[a-z]+)+-\d")
IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d./])")


# ---------------------------------------------------------------------------- the app's own state

def ui_path():
    return inv.folder() / "_owl" / "ui.json"


def ui():
    data = inv.read_json(ui_path(), {}) or {}
    for key in ("accounts", "seen", "login"):
        data.setdefault(key, {})
    return data


def save_ui(data):
    path = ui_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def guess_env(profile):
    words = set(re.split(r"[-_.\s]+", str(profile or "").lower()))
    for env, names in ENV_WORDS:
        if words & names:
            return env
    return ""


def meta(state, profile):
    """Display name and environment of a saved profile (set in the app, else read from its name), and whether it is a
    shared-services account: what the user set (shared); is_shared adds the default."""
    m = state["accounts"].get(profile) or {}
    env = m.get("env") or guess_env(profile)
    return {"name": m.get("name") or "", "env": env, "env_set": bool(m.get("env")),
            "shared": m.get("shared") if isinstance(m.get("shared"), bool) else None}


def is_shared(state, profile, account_id="", alias="", members=None):
    """Shared-services account: what the user set; else shared when the account is in a Shared Services AWS service
    (shared by default there) or in aws_project.json's list; else not shared."""
    explicit = (state["accounts"].get(profile) or {}).get("shared")
    if isinstance(explicit, bool):
        return explicit
    profiles, numbers = members if members is not None else service_members()
    cfg = inv.read_json(inv.scripts_folder() / "aws_project.json", {}) or {}
    listed = cfg.get("shared_accounts") or []
    return bool(profile in profiles or (account_id and account_id in numbers) or profile in listed or account_id in listed)


def service_members():
    try:
        from app.onprem import store
        return store.aws_service_accounts()
    except Exception:  # noqa: BLE001
        return set(), set()


def commands_file():
    return inv.read_json(inv.scripts_folder() / "aws_commands.json", {}) or {}


def regions_of(entry, settings):
    regions = entry.get("regions") or settings.get("regions") or ["us-east-1"]
    return regions if isinstance(regions, list) else [r for r in str(regions).split(",") if r]


def planned_commands(status, regions, retry, commands):
    """The list commands the next sync runs for one account, the way aws_inventory.py plans it:
    a type is skipped when it had no permission (unless flagged for a retry) or was empty last
    time (until the weekly sweep), and always listed when it is in daily.always_run, had
    resources, failed, or was never listed. Child types (one call per parent) are left out: their
    number depends on the parents found. status: {(label, type): (status, count)}."""
    always = set((commands.get("daily") or {}).get("always_run") or [])
    retry_all = retry and ("*" in retry)
    total = full = 0
    for r in commands.get("resources") or []:
        if r.get("parent"):
            continue
        key = f"{r['service']}/{r['type']}"
        labels = ["global"] if r.get("scope") == "global" else regions
        for label in labels:
            st, count = status.get((label, key), (None, None))
            if st == "no_permission" and not (retry_all or key in (retry or [])):
                continue
            full += 1
            if key in always or st is None or (count or 0) > 0 or st in ("timeout", "error", "no_permission"):
                total += 1
    return total, full


# ---------------------------------------------------------------------------- accounts and sync

def session_of(profile, lg):
    """{state: valid|expired|unknown, expires_at, seconds_left}: from the AWS CLI's SSO token cache, else 12 hours
    after OWL's own last login of the profile."""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    end = aws_config.session_expiry(profile)
    if end is None and lg and lg.get("status") == "ok" and lg.get("at"):
        try:
            end = datetime.fromisoformat(lg["at"].replace("Z", "+00:00")) + timedelta(hours=12)
            end = end if end.tzinfo else end.replace(tzinfo=timezone.utc)
        except ValueError:
            end = None
    if end is None:
        return {"state": "unknown"}
    left = int((end - now).total_seconds())
    return {"state": "valid" if left > 0 else "expired", "expires_at": end.isoformat(), "seconds_left": max(left, 0)}


@router.get("/home")
def home():
    """The Accounts & sync screen: every maintained account with its environment, login, last sync,
    status, list commands, average sync time and unseen changes; the totals; the sync and login runs."""
    settings, remembered = inv.saved()
    state = ui()
    commands = commands_file()
    ov = inv.overview()
    ready = ov.get("ready", False)
    rows = ov["accounts"] if ready else [
        {"account_id": e.get("account_id"), "profile": p, "alias": None, "regions": regions_of(e, settings),
         "enabled": e.get("enabled", True), "status": "never synced", "last_sync": None, "average_seconds": inv.average_of(e),
         "resources": 0, "no_permission": 0, "changes": {}, "retry": e.get("retry_permissions")} for p, e in sorted(remembered.items())]
    status_by_account, latest_run, seen_new = {}, {}, {}
    if ready:
        db = inv.open_db()
        with closing(db):
            for r in db.execute("SELECT account_id, region, type, status, count FROM type_status"):
                status_by_account.setdefault(r["account_id"], {})[(r["region"], r["type"])] = (r["status"], r["count"])
            seen_new = new_counts(db, state)
    sync = inv.sync_status()
    live = sync["status"] if sync["running"] else {}
    current = {(c.get("profile") if isinstance(c, dict) else c): c for c in live.get("current") or []}
    login = refresh_bulk(login_status())
    signin = signin_store.all_rows()
    members = service_members()
    out = []
    for row in rows:
        profile = row["profile"]
        entry = remembered.get(profile) or {}
        m = meta(state, profile)
        listed, full = planned_commands(status_by_account.get(row["account_id"], {}),
                                        regions_of(entry, settings) if entry else row.get("regions") or [],
                                        row.get("retry"), commands)
        c = current.get(profile)
        syncing = None
        if c is not None:
            c = c if isinstance(c, dict) else {}
            syncing = {"done": c.get("done"), "total": c.get("total"), "seconds": c.get("seconds")}
        lg = (login.get("profiles") or {}).get(profile)
        needs_login = row["status"] not in ("ok", "never synced") and not (lg and lg.get("status") == "ok"
                                                                         and (lg.get("at") or "") > (row.get("last_sync") or ""))
        sg = signin.get(profile) or {}
        if sg.get("signed_in") == 1:
            needs_login = False  # the sign-in table is the truth
        elif sg.get("signed_in") == 0 and row.get("enabled", True):
            needs_login = True
        out.append({**row, **m, "signed_in": None if sg.get("signed_in") is None else bool(sg["signed_in"]),
                    "signin_checked": sg.get("checked_at"),
                    "signed_at": sg.get("signed_at") if sg.get("signed_in") else None,
                    "expires_at": sg.get("expires_at") if sg.get("signed_in") else None, "commands": listed, "commands_full_sweep": full, "new": seen_new.get(row["account_id"], 0),
                    "syncing": syncing, "login": lg, "needs_login": needs_login, "session": session_of(profile, lg),
                    "prod": m["env"] == "prod", "family": aws_config.split_name(profile)[0], "is_shared": is_shared(state, profile, row.get("account_id") or "", row.get("alias") or "", members)})
    enabled = [r for r in out if r["enabled"]]
    known = [r["average_seconds"] for r in enabled if r.get("average_seconds")]
    runs = []
    if ready:
        db = inv.open_db()
        with closing(db):
            runs = [dict(r) for r in db.execute(
                "SELECT run, finished, seconds, stopped, accounts FROM runs WHERE seconds IS NOT NULL ORDER BY run DESC LIMIT 5")]
    full_runs = [r["seconds"] for r in runs if not r["stopped"]]
    return {
        "ready": ready, "folder": str(inv.folder()), "message": None if ready else ov.get("message"),
        "accounts": out,
        "totals": {
            "accounts": len(out), "enabled": len(enabled), "prod": sum(1 for r in out if r["prod"]),
            "nonprod": sum(1 for r in out if not r["prod"]),
            "commands": sum(r["commands"] for r in enabled),
            "seconds_each_summed": sum(known) if known else None, "accounts_timed": len(known),
            "seconds_recent_runs": sum(full_runs) / len(full_runs) if full_runs else None,
            "new": sum(r["new"] for r in out), "new_accounts": sum(1 for r in out if r["new"]),
            "needs_login": [r["profile"] for r in enabled if r["needs_login"]],
        },
        "last_run": ov.get("last_run") if ready else None,
        "sync": {"running": sync["running"], "phase": live.get("phase"), "accounts": live.get("accounts"),
                 "eta": live.get("eta"), "list": live.get("list"), "save": live.get("save"), "started": live.get("started"),
                 "elapsed": live.get("elapsed")},
        "login": {"running": login.get("running", False), "configured": True,
                  "script": state["login"].get("script", ""), "state": login.get("state"), "finished": login.get("finished"),
                  "message": login.get("message")},
    }


class NewAccount(BaseModel):
    profile: str = Field(min_length=1, max_length=128)
    name: str = Field("", max_length=80)
    env: str = ""
    regions: list[str] = []


def check_meta(name, env):
    if env and env not in ENVS:
        raise HTTPException(400, "Environment is dev, stage, mtf or prod.")
    if name and not re.fullmatch(r"[\w .@+()/-]{1,80}", name):
        raise HTTPException(400, "A display name is letters, digits, spaces and - _ . @ + ( ) /.")


def add_siblings():
    """Accounts are kept as families (mc-networking-prod, mc-networking-nonp, ...): when only some environments of a name
    are saved and ~/.aws/config has the others, they are added too (no check; the number comes with the first sync).
    Returns the profiles added. Never raises: this is a convenience on top of what the user asked for."""
    added = []
    try:
        if inv.sync_status()["running"]:
            return added
        _, remembered = inv.saved()
        have = set(remembered)
        numbers = {e.get("account_id") for e in remembered.values() if e.get("account_id")}
        bases = {aws_config.split_name(p)[0] for p in remembered}
        for m in (aws_config.member(p) for p in aws_config.profiles()):
            if m["base"] in bases and m["env_word"] and m["profile"] not in have and PROFILE.fullmatch(m["profile"]) \
                    and not (m["account_id"] and m["account_id"] in numbers):
                inv.script("aws_inventory.py", "add", m["profile"], "--no-check", timeout=120)
                added.append(m["profile"])
                have.add(m["profile"])
    except Exception:  # noqa: BLE001
        pass
    return added


@router.get("/sso/accounts")
def sso_accounts():
    """Every AWS account the signed-in SSO user can reach (boto3 sso list_accounts), with the config profile each has and
    whether it is in the inventory already."""
    settings, remembered = inv.saved()
    boto = inv.aws_boto()
    config = aws_config.profiles()
    by_number = {}
    for p in config:
        if p["account_id"]:
            by_number.setdefault(p["account_id"], []).append(p["profile"])
    saved = {e.get("account_id"): p for p, e in remembered.items() if e.get("account_id")}
    try:
        start = next((p for p in boto.sso_profiles()), "")
        accounts = boto.list_sso_accounts(start, settings)
    except boto.AwsError as e:
        raise HTTPException(409 if e.code == "TokenExpired" else 502, e.message)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, str(e)[:300])
    rows = []
    for a in sorted(accounts, key=lambda x: x.get("accountName", "")):
        number = a.get("accountId", "")
        profiles = by_number.get(number, [])
        rows.append({"account_id": number, "name": a.get("accountName", ""), "email": a.get("emailAddress", ""),
                     "profiles": profiles, "in_inventory": number in saved or any(p in remembered for p in profiles),
                     "inventory_profile": saved.get(number) or next((p for p in profiles if p in remembered), "")})
    return {"accounts": rows, "total": len(rows)}


@router.post("/accounts/discover")
def discover_accounts():
    """Add the other environments of the accounts already saved, as found in ~/.aws/config."""
    return {"added": add_siblings()}


@router.post("/accounts")
def add_account(body: NewAccount, check: bool = True, siblings: bool = True):
    """aws_inventory.py add: saves the profile; its check reads the account number from AWS (check=False: save only;
    the number then comes with the first sync, after the login)."""
    if not PROFILE.fullmatch(body.profile):
        raise HTTPException(400, "A profile name is letters, digits and - _ . @ +.")
    check_meta(body.name, body.env)
    regions = [r.strip() for r in body.regions if r.strip()]
    if any(r != "all" and not REGION.fullmatch(r) for r in regions):
        raise HTTPException(400, "Regions look like us-east-1, or all.")
    if inv.sync_status()["running"]:
        raise HTTPException(409, "A sync is running; it saves the account list when it ends. Add the account after it.")
    said = inv.script("aws_inventory.py", "add", body.profile, *([] if check else ["--no-check"]),
                      *(["--regions", *regions] if regions else []), timeout=180).stdout
    state = ui()
    state["accounts"][body.profile] = {k: v for k, v in (("name", body.name.strip()), ("env", body.env)) if v}
    save_ui(state)
    also = add_siblings() if siblings else []
    _, remembered = inv.saved()
    entry = remembered.get(body.profile) or {}
    line = next((l for l in said.splitlines() if l.startswith(body.profile)), said.strip().splitlines()[0] if said.strip() else "")
    return {"ok": True, "profile": body.profile, "account_id": entry.get("account_id"), "also_added": also,
            "warning": line.split("WARNING", 1)[1].strip() if "WARNING" in line else None}


def lookup_view(query):
    """What ~/.aws/config says about an account number or name: every environment, and whether the inventory has each."""
    found = aws_config.resolve(query)
    _, remembered = inv.saved()
    by_number = {e.get("account_id"): p for p, e in remembered.items() if e.get("account_id")}
    for m in found["members"]:
        profile = m["profile"] if m["profile"] in remembered else by_number.get(m["account_id"], "")
        m["in_inventory"] = bool(profile)
        m["inventory_profile"] = profile
        if profile:
            state = ui()
            m["shared"] = meta(state, profile)["shared"]
            m["is_shared"] = is_shared(state, profile, m.get("account_id") or "")
    return found


@router.get("/config/resolve")
def resolve_account(q: str = Query("", max_length=128)):
    """An account number or a name (mc-secureaccess-prod, or just mc-secureaccess) -> all its environments."""
    return lookup_view(q)


class LookupAdd(BaseModel):
    q: str = Field(min_length=1, max_length=128)
    regions: list[str] = []


@router.post("/accounts/lookup")
def add_by_lookup(body: LookupAdd):
    """Add every environment of an account found in ~/.aws/config that the inventory does not have yet.
    Each one goes through the same add as before (aws_inventory.py add), so how accounts are fetched is unchanged."""
    found = lookup_view(body.q)
    if not found["found"]:
        raise HTTPException(404, f"No profile in {found['config']} matches {body.q}." if found["config_found"]
                            else f"There is no AWS config file at {found['config']}.")
    added, failed = [], []
    for m in found["members"]:
        if m["in_inventory"]:
            continue
        try:
            add_account(NewAccount(profile=m["profile"], env=m["env"], regions=body.regions), check=False, siblings=False)  # login comes next
            added.append(m["profile"])
        except HTTPException as error:
            failed.append({"profile": m["profile"], "error": str(error.detail)})
    return {"ok": not failed, "added": added, "failed": failed, **lookup_view(body.q)}


class Meta(BaseModel):
    name: str = Field("", max_length=80)
    env: str = ""


@router.put("/accounts/{name}/meta")
def set_meta(name: str, body: Meta):
    profile, _ = inv.saved_profile(name)
    check_meta(body.name, body.env)
    state = ui()
    kept = (state["accounts"].get(profile) or {}).get("shared")
    state["accounts"][profile] = {k: v for k, v in (("name", body.name.strip()), ("env", body.env)) if v}
    if isinstance(kept, bool):
        state["accounts"][profile]["shared"] = kept
    save_ui(state)
    return {"ok": True, "profile": profile, **meta(state, profile)}


class SharedFlag(BaseModel):
    shared: bool | None = None  # true: a shared-services account; false: not; null: decided by its name again


@router.put("/accounts/{name}/shared")
def set_shared(name: str, body: SharedFlag):
    """Say whether an account is a shared-services account. Project maps use it."""
    profile, entry = inv.saved_profile(name)
    state = ui()
    _, remembered = inv.saved()
    base = aws_config.split_name(profile)[0]
    # Every environment of the account (mc-spm-edge-site-nonp, -prod, -work …) follows the one that was changed.
    family = [p for p in remembered if aws_config.split_name(p)[0] == base] or [profile]
    for p in family:
        m = dict(state["accounts"].get(p) or {})
        if body.shared is None:
            m.pop("shared", None)
        else:
            m["shared"] = body.shared
        state["accounts"][p] = m
    save_ui(state)
    shared = is_shared(state, profile, (entry or {}).get("account_id", ""))
    service = keep_service(state, profile) if shared else ""
    return {"ok": True, "profile": profile, "profiles": family, "shared": body.shared, "is_shared": shared, "service": service}


@router.post("/accounts/shared-all")
def share_all():
    """Mark every account as shared (-nonp and -prod alike); one service record per name family."""
    settings, remembered = inv.saved()
    state = ui()
    for p in remembered:
        m = dict(state["accounts"].get(p) or {})
        m["shared"] = True
        state["accounts"][p] = m
    save_ui(state)
    families = {aws_config.split_name(p)[0]: p for p in remembered}
    for p in families.values():
        keep_service(state, p)
    return {"ok": True, "accounts": len(remembered), "services": len(families)}


ENV_SORT = {"dev": 0, "stage": 1, "mtf": 2, "prod": 3}


def ensure_shared_services():
    """Every family of shared accounts has its service record with all its environments (called when services are listed)."""
    state = ui()
    _, remembered = inv.saved()
    done = set()
    for p, e in remembered.items():
        base = aws_config.split_name(p)[0]
        if base not in done and is_shared(state, p, e.get("account_id") or ""):
            done.add(base)
            keep_service(state, p)


def keep_service(state, profile):
    """A family of shared accounts (mc-spm-edge-site-nonp and -prod) is one shared service that BMC Helix projects can
    pick. Keeps its record in step with the accounts marked shared; returns its slug, "" when that did not work."""
    try:
        from app.onprem import store
        settings, remembered = inv.saved()
        base = aws_config.split_name(profile)[0]
        members = []
        for p, e in sorted(remembered.items()):
            if aws_config.split_name(p)[0] != base or not is_shared(state, p, e.get("account_id") or ""):
                continue
            word = aws_config.split_name(p)[1]
            regions = regions_of(e, settings)
            members.append({"profile": p, "account_id": e.get("account_id") or "", "region": regions[0] if regions else "", "env_word": word})
        # The environments of the family that the AWS config has but AWS Inventory does not (dev, work …) belong to it too.
        have = {m["profile"] for m in members}
        for c in aws_config.profiles():
            if c["profile"] not in have and aws_config.split_name(c["profile"])[0] == base:
                members.append({"profile": c["profile"], "account_id": c.get("account_id") or "", "region": c.get("region") or settings.get("global_region", ""),
                                "env_word": aws_config.split_name(c["profile"])[1]})
        members.sort(key=lambda m: (ENV_SORT.get(aws_config.env_of(m["env_word"]), 9), m["profile"]))
        family = {m["profile"] for m in members}
        slug, name, places = None, base, set()
        for sv in store.services():
            if sv.get("platform") == "aws" and any(pl.get("profile") in family for pl in sv.get("places") or []):
                slug, name, places = sv["slug"], sv["name"], {pl.get("profile") for pl in sv.get("places") or []}
                break
        if slug and places == family:
            return slug  # already up to date: nothing to write
        return store.link_aws_service(name, members, slug=slug) if members else ""
    except Exception:  # noqa: BLE001 - marking an account must not fail because the service record could not be kept
        return ""


@router.delete("/accounts/{name}")
def remove_account(name: str, confirm: str = ""):
    """aws_inventory.py remove: forgets the profile. Its data stays in the inventory until it is cleaned up."""
    profile, _ = inv.saved_profile(name)
    if confirm != profile:
        raise HTTPException(400, f"Type the profile name ({profile}) to remove it.")
    inv.run_script("remove", profile)
    state = ui()
    state["accounts"].pop(profile, None)
    save_ui(state)
    return {"ok": True}


# ---------------------------------------------------------------------------- log in to all

# Log in to all runs OWL's own login (app/aws_login.py, the user's aws_login.py logic built in), or the user's
# own script when one is set in Settings. It runs once, with the python OWL runs on. On Windows it opens in its
# own console window, so anything it prints or asks for (the SSO page in the browser) shows there; elsewhere its
# output goes to _owl/login.log. The built-in one writes who logged in as it goes (_owl/login-result.json);
# with a custom script, exit code 0 means every maintained account is logged in at that time.
LOGIN = {"process": None}
BUILTIN_LOGIN = Path(__file__).resolve().parent.parent / "aws_login.py"


def login_status_path():
    return inv.folder() / "_owl" / "login.json"


def write_login(status):
    path = login_status_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(status, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def default_command(script):
    return f'{"python" if os.name == "nt" else "python3"} "{script}"'


def result_path():
    return login_status_path().with_name("login-result.json")


def builtin_command(profiles, result=None):
    """python aws_login.py --result <file> profile ...: quoted the way the platform's shell wants."""
    argv = [sys.executable, str(BUILTIN_LOGIN), "--result", str(result or result_path()), *profiles]
    return subprocess.list2cmdline(argv) if os.name == "nt" else " ".join(shlex.quote(a) for a in argv)


def login_status():
    status = inv.read_json(login_status_path(), {}) or {}
    if status.get("state") == "running":
        process = LOGIN["process"]
        if process is not None and process.pid == status.get("pid"):
            code = process.poll()
            if code is not None:
                status = finish_login(status, code)
        elif not inv.alive(status.get("pid")):
            status.update(state="ended", finished=inv.now_iso(),
                          message="OWL was restarted while it ran, so its result is not known.")
            write_login(status)
    status["running"] = status.get("state") == "running"
    return status


CHECKING = set()


def _check_in_background(profile):
    try:
        signed_in(profile)
    finally:
        CHECKING.discard(profile)


def refresh_bulk(status):
    """While Log in to all runs, the sessions themselves say who is already in: an account whose sts check passes is
    done now, not when the whole run ends. Written to the sign-in table and to the run's own status."""
    if not status.get("running"):
        return status
    waiting = [p for p, v in (status.get("profiles") or {}).items() if v.get("status") == "logging in"]
    if not waiting:
        return status
    rows = signin_store.all_rows()
    now = time.time()
    stale = [p for p in waiting if now - (rows.get(p, {}).get("checked_at") or 0) > 4 and p not in CHECKING]
    for p in stale:  # in the background: a check that hangs must not hold up the status poll
        CHECKING.add(p)
        threading.Thread(target=_check_in_background, args=(p,), daemon=True).start()
    changed = False
    for p in waiting:
        if rows.get(p, {}).get("signed_in") == 1 and (rows[p].get("checked_at") or 0) > (status.get("t0") or 0):
            status["profiles"][p] = {"status": "ok", "at": inv.now_iso(), "message": ""}
            signin_store.set_task(p, "done", finished=inv.now_iso(), message="")
            changed = True
    if changed:
        saved = {k: v for k, v in status.items() if k != "running"}
        write_login(saved)
    return status


def log_lines(n):
    try:
        lines = [l.strip()[:300] for l in login_status_path().with_name("login.log").read_text(errors="replace").splitlines() if l.strip()]
    except OSError:
        return []
    return [l for l in lines if not set(l) <= {"="}][-n:]


def log_tail():
    try:
        lines = [l for l in login_status_path().with_name("login.log").read_text(errors="replace").splitlines() if l.strip()]
    except OSError:
        return ""
    return lines[-1][:300] if lines else ""


def finish_login(status, code):
    at = inv.now_iso()
    ok = code == 0
    message = "" if ok else (log_tail() or f"The login ended with exit code {code}")
    done = (inv.read_json(result_path(), {}) or {}) if status.get("builtin") else {}
    profiles = {}
    for p in status.get("profiles") or {}:
        if p in done:  # the built-in login says for each account whether it got in
            good = bool(done[p].get("ok"))
            profiles[p] = {"status": "ok" if good else "failed", "at": at,
                           "message": "" if good else (done[p].get("error") or "Did not log in; see the login log")}
        else:
            profiles[p] = {"status": "ok" if ok else "failed", "at": at, "message": message}
    failed = [p for p, v in profiles.items() if v["status"] != "ok"]
    ok = ok and not failed
    if failed and (code == 0 or any(profiles[p].get("message") for p in failed)):
        message = f"{len(failed)} did not log in: " + "; ".join(
            f"{p} ({profiles[p]['message']})" if profiles[p].get("message") else p for p in failed[:5])
    for p, v in profiles.items():
        try:
            signin_store.set_task(p, "done" if v["status"] == "ok" else "failed", finished=at, message=v.get("message") or "")
        except Exception:  # noqa: BLE001
            pass
    status.update(state="done" if ok else "failed", finished=at, code=code,
                  message=f"Finished in {round(time.time() - status.get('t0', time.time()))} s" if ok else message,
                  profiles=profiles)
    write_login(status)
    return status


class LoginSettings(BaseModel):
    script: str = Field(max_length=1000)
    command: str = Field("", max_length=2000)


def login_settings(state):
    script = state["login"].get("script", "")
    return {"script": script, "command": state["login"].get("command", ""), "builtin": True,
            "default_command": default_command(script) if script else ""}


@router.get("/login")
def get_login():
    return {**refresh_bulk(login_status()), "settings": login_settings(ui()), "log": log_lines(8)}


@router.put("/login/settings")
def put_login_settings(body: LoginSettings):
    path = body.script.strip()
    if path:
        p = Path(os.path.expanduser(path))
        if p.suffix != ".py" or not p.is_file():
            raise HTTPException(400, f"{path} is not a Python file on this computer.")
        path = str(p.resolve())
    state = ui()
    state["login"] = {"script": path, "command": body.command.strip()}
    save_ui(state)
    return get_login()


class LoginRun(BaseModel):
    profiles: list[str] = []  # empty: every maintained account


class LoginCheck(BaseModel):
    profiles: list[str] = Field(min_length=1, max_length=50)


def signed_in(profile):
    """Asks AWS now and records the answer in the sign-in table (the one source of truth)."""
    ok, why = ask_signed_in(profile)
    try:
        hint = None
        if ok:
            try:
                boto = inv.aws_boto()
                hint = boto.token_file(boto.profile_info(profile)).stat().st_mtime
            except Exception:  # noqa: BLE001
                hint = None
        signin_store.record_check(profile, ok, why, hint)
    except Exception:  # noqa: BLE001 - the table is a cache of the truth; a failure to write it must not break a check
        pass
    return ok, why


def ask_signed_in(profile):
    """(True, "") when the profile has a live session (boto3: sts get-caller-identity through its SSO token); otherwise
    (False, why)."""
    settings, _ = inv.saved()
    return inv.aws_boto().signed_in(profile, settings)


@router.post("/login/check")
def check_login(body: LoginCheck):
    """Which of the profiles are already signed in, so only the others need the login; why not, for the others."""
    _, remembered = inv.saved()
    bad = [p for p in body.profiles if p not in remembered or not PROFILE.fullmatch(p)]
    if bad:
        raise HTTPException(404, f"Not a saved profile: {', '.join(bad)}.")
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(8, len(body.profiles))) as pool:
        results = list(pool.map(signed_in, body.profiles))
    return {"profiles": {p: r[0] for p, r in zip(body.profiles, results)},
            "errors": {p: r[1] for p, r in zip(body.profiles, results) if not r[0]}}


@router.post("/login")
def start_login(body: LoginRun | None = None):
    """Logs in to the accounts once (all maintained ones, or the profiles given) with OWL's built-in login.
    A script path saved in Settings by an older version is ignored."""
    if login_status().get("running"):
        raise HTTPException(409, "Log in to all is already running.")
    _, remembered = inv.saved()
    profiles = [p for p, e in sorted(remembered.items()) if e.get("enabled", True)]
    if body and body.profiles:
        unknown = [p for p in body.profiles if p not in remembered]
        if unknown:
            raise HTTPException(404, f"Not a saved profile: {', '.join(unknown)}.")
        profiles = list(body.profiles)
    if not profiles:
        raise HTTPException(400, "There are no accounts to log in to yet. Add an account first.")
    command, cwd, title = builtin_command(profiles), str(Path.home()), "AWS login"
    result_path().unlink(missing_ok=True)
    log_file = login_status_path().with_name("login.log")
    log_file.parent.mkdir(parents=True, exist_ok=True)
    # No console window of its own: the script's output goes to the login log, and the browser opens for the SSO sign-in.
    out = open(log_file, "w", encoding="utf-8")
    argv = command
    options = {"stdin": subprocess.DEVNULL, "stderr": subprocess.STDOUT, "shell": True, "env": {**os.environ, "PYTHONUNBUFFERED": "1"}}
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    else:
        options["start_new_session"] = True
    try:
        process = subprocess.Popen(argv, cwd=cwd, stdout=out, **options)
    except OSError as e:
        raise HTTPException(500, f"Could not run {command}: {e}")
    finally:
        if out:
            out.close()
    LOGIN["process"] = process
    for p in profiles:
        signin_store.set_task(p, "running", started=inv.now_iso(), finished=None, message="")
    write_login({"state": "running", "pid": process.pid, "started": inv.now_iso(), "t0": time.time(), "command": command,
                 "builtin": True, "profiles": {p: {"status": "logging in"} for p in profiles}})
    return {"ok": True, "pid": process.pid, "command": command, "profiles": profiles}


# ---------------------------------------------------------------------------- one account at a time (the right side bar)
# Each account signs in as its own process, so they run in parallel and one failing or waiting for the browser never
# holds up the others. Their state is _owl/logins/<profile>.json (+ .log, -result.json).
SINGLE = {}    # profile -> the running process
SIGNED_TTL = 45


def single_files(profile):
    d = inv.folder() / "_owl" / "logins"
    return d / f"{profile}.json", d / f"{profile}.log", d / f"{profile}-result.json"


def single_state(profile):
    """The sign-in task of one account, from the sign-in table: running, done or failed, with when and why."""
    status_file, log_file, result_file = single_files(profile)
    row = signin_store.get(profile)
    status = {"state": row.get("task_state"), "started": row.get("task_started"), "finished": row.get("task_finished"),
              "message": row.get("task_message") or ""}
    process = SINGLE.get(profile)
    if process is not None:
        code = process.poll()
        if code is None:
            return {**status, "state": "running"}
        SINGLE.pop(profile, None)
        done = (inv.read_json(result_file, {}) or {}).get(profile) or {}
        good = code == 0 and bool(done.get("ok", True))
        try:
            lines = [l.strip() for l in log_file.read_text(errors="replace").splitlines() if l.strip() and not set(l.strip()) <= {"="}]
        except OSError:
            lines = []
        message = "" if good else (done.get("error") or (lines[-1][:300] if lines else f"The login ended with exit code {code}"))
        signin_store.set_task(profile, "done" if good else "failed", finished=inv.now_iso(), message=message)
        signed_in(profile)  # the session itself decides what the table says
        return {**status, "state": "done" if good else "failed", "finished": inv.now_iso(), "message": message}
    if status["state"] == "running":  # OWL restarted while it ran
        signin_store.set_task(profile, "ended", finished=inv.now_iso(), message="OWL was restarted while it ran; its result is not known.")
        status.update(state="ended", message="OWL was restarted while it ran; its result is not known.")
    return status


def write_json_file(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


@router.get("/login/accounts")
def login_accounts(check: bool = False):
    """Every saved account with its name, number and whether it is signed in, read from the sign-in table.
    check=true first asks AWS (all at once) about the accounts not checked in the last 45 seconds."""
    settings, remembered = inv.saved()
    state = ui()
    now = time.time()
    tasks = {p: single_state(p) for p in remembered}
    bulk = (refresh_bulk(login_status()).get("profiles") or {})
    rows = signin_store.all_rows()
    stale = [p for p in remembered if check and tasks[p].get("state") != "running"
             and (rows.get(p, {}).get("checked_at") is None or now - rows[p]["checked_at"] > SIGNED_TTL)]
    if stale:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(16, len(stale))) as pool:
            list(pool.map(signed_in, stale))
        rows = signin_store.all_rows()
    sync = inv.sync_status()
    live = sync["status"] if sync["running"] else {}
    current = {(c.get("profile") if isinstance(c, dict) else c): (c if isinstance(c, dict) else {}) for c in live.get("current") or []}
    started = live.get("started") or ""
    out = []
    for p, e in sorted(remembered.items()):
        meta = state["accounts"].get(p) or {}
        known = rows.get(p) or {}
        syncing = None
        last_done = (inv.read_json(inv.folder() / str(e.get("account_id") or "-") / "_account.json", {}) or {}).get("last_sync") or ""
        if sync["running"]:
            if p in current:
                syncing = {"state": "syncing", "done": current[p].get("done"), "total": current[p].get("total"), "seconds": current[p].get("seconds")}
            else:
                last = (inv.read_json(inv.folder() / str(e.get("account_id") or "-") / "_account.json", {}) or {}).get("last_sync") or ""
                syncing = {"state": "done" if last and last >= started else "waiting"}
        t = tasks[p]
        if bulk.get(p, {}).get("status") == "logging in" and t.get("state") != "running":
            t = {**t, "state": "running"}  # it is part of a Log in to all that is still going
        out.append({"profile": p, "family": aws_config.split_name(p)[0], "name": meta.get("name") or e.get("alias") or p, "account_id": e.get("account_id") or "",
                    "env": meta.get("env") or "", "signed_in": None if known.get("signed_in") is None else bool(known["signed_in"]),
                    "error": known.get("error") or "", "checked": known.get("checked_at"), "sync": syncing, "last_sync": last_done,
                    "signed_at": known.get("signed_at") if known.get("signed_in") else None,
                    "expires_at": known.get("expires_at") if known.get("signed_in") else None,
                    "task": {k: t.get(k) for k in ("state", "started", "finished", "message")}})
    return {"accounts": out}


@router.post("/login/accounts/{profile}")
def start_single(profile: str):
    """Sign in to one account, in its own process, independent of any other sign-in."""
    _, remembered = inv.saved()
    if profile not in remembered or not PROFILE.fullmatch(profile):
        raise HTTPException(404, f"Not a saved profile: {profile}.")
    if single_state(profile).get("state") == "running":
        raise HTTPException(409, f"{profile} is already signing in.")
    status_file, log_file, result_file = single_files(profile)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    result_file.unlink(missing_ok=True)
    command = builtin_command([profile], result_file)
    options = {"stdin": subprocess.DEVNULL, "stderr": subprocess.STDOUT, "shell": True, "env": {**os.environ, "PYTHONUNBUFFERED": "1"}}
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    else:
        options["start_new_session"] = True
    with open(log_file, "w", encoding="utf-8") as out:
        try:
            SINGLE[profile] = subprocess.Popen(command, cwd=str(Path.home()), stdout=out, **options)
        except OSError as e:
            raise HTTPException(500, f"Could not run {command}: {e}")
    signin_store.set_task(profile, "running", started=inv.now_iso(), finished=None, message="")
    return {"ok": True}


@router.post("/login/dismiss")
def dismiss_login():
    """Clears the "did not finish cleanly" notice of an old Log in to all; the per-account results stay."""
    status = inv.read_json(login_status_path(), {}) or {}
    if status.get("state") == "running":
        raise HTTPException(409, "Log in to all is running.")
    status.update(state="dismissed", message="")
    write_login({k: v for k, v in status.items() if k != "running"})
    return {"ok": True}


@router.post("/login/stop")
def stop_login():
    """Ends a Log in to all that hangs: the command and everything it started."""
    status = inv.read_json(login_status_path(), {}) or {}
    pid = status.get("pid")
    if status.get("state") != "running" or not pid:
        raise HTTPException(409, "Log in to all is not running.")
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=30)
        else:
            os.killpg(pid, 9)
    except (OSError, subprocess.TimeoutExpired, ProcessLookupError):
        pass
    process = LOGIN["process"]
    if process is not None and process.pid == pid:
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
    at = inv.now_iso()
    status.update(state="stopped", finished=at, message="Stopped from OWL.",
                  profiles={p: {"status": "failed", "at": at, "message": "Stopped"} for p in status.get("profiles") or {}})
    write_login(status)
    return {"ok": True}


# ---------------------------------------------------------------------------- changes feed

def latest_runs(db):
    """{account: [runs with changes, newest first]}."""
    out = {}
    for r in db.execute("SELECT account_id, run FROM changes GROUP BY account_id, run ORDER BY run DESC"):
        out.setdefault(r["account_id"], []).append(r["run"])
    return out


def seen_runs(db, state):
    """The last run seen per account. The first time, the newest run of each account counts as not seen
    yet (so the latest sync's changes show as new) and everything before it as seen."""
    if state.get("seen_started"):
        return state["seen"]
    for account, runs in latest_runs(db).items():
        state["seen"][account] = runs[1] if len(runs) > 1 else ""
    state["seen_started"] = inv.now_iso()
    try:
        save_ui(state)
    except OSError:
        pass
    return state["seen"]


def sync_run_of(db):
    """{account: the run of its last sync}: the newest run any of its resource types was listed in, or, with no
    such record, the newest run that changed something."""
    out = {a: runs[0] for a, runs in latest_runs(db).items()}
    try:
        for r in db.execute("SELECT account_id, MAX(last_run) AS run FROM type_status GROUP BY account_id"):
            if r["run"] and r["run"] > out.get(r["account_id"], ""):
                out[r["account_id"]] = r["run"]
    except Exception:
        pass
    return out


def is_new(run, account, last, seen):
    """New: the change came with the latest sync of all (not an older one an account was last in) and has not been
    marked as seen."""
    newest = max(last.values(), default="")
    return bool(run) and run == newest and run > (seen.get(account) or "")


def new_counts(db, state):
    seen, last = seen_runs(db, state), sync_run_of(db)
    out = {}
    for r in db.execute("SELECT account_id, run, COUNT(*) n FROM changes GROUP BY account_id, run"):
        if is_new(r["run"], r["account_id"], last, seen):
            out[r["account_id"]] = out.get(r["account_id"], 0) + r["n"]
    return out


@router.get("/changes/feed")
def changes_feed(account: str = "", only_new: bool = False, days: int = Query(30, ge=1, le=3650),
                 runs: int = Query(20, ge=1, le=200), per_run: int = Query(200, ge=1, le=2000)):
    """Changes grouped by sync and account, newest first, each group marked new until seen; and
    every maintained account with how many changes it has not been seen yet."""
    db = inv.open_db()
    if db is None:
        return inv.not_ready()
    settings, remembered = inv.saved()
    state = ui()
    since = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(time.time() - days * 86400))
    with closing(db):
        seen = seen_runs(db, state)
        last_run = sync_run_of(db)
        counts = new_counts(db, state)
        dbaccounts = {r["account_id"]: dict(r) for r in db.execute("SELECT account_id, profile, last_sync FROM accounts")}
        summaries = {r["run"]: r for r in db.execute("SELECT run, finished, seconds, stopped, summary FROM runs")}
        where, params = ["c.run >= ?"], [since]
        if account:
            where.append("c.account_id = ?")
            params.append(account)
        groups = [dict(r) for r in db.execute(
            "SELECT c.run, c.account_id, SUM(c.action = 'added') AS added, SUM(c.action = 'removed') AS removed, "
            "SUM(c.action = 'modified') AS modified, COUNT(*) AS n FROM changes c WHERE " + " AND ".join(where) +
            " GROUP BY c.run, c.account_id ORDER BY c.run DESC, c.account_id", params)]
        if only_new:
            groups = [g for g in groups if is_new(g["run"], g["account_id"], last_run, seen)]
        groups = groups[:runs]
        for g in groups:
            g["new"] = is_new(g["run"], g["account_id"], last_run, seen)
            acct = dbaccounts.get(g["account_id"]) or {}
            g["profile"] = acct.get("profile")
            s = summaries.get(g["run"])
            g["finished"] = s["finished"] if s else None
            per = {}
            if s and s["summary"]:
                try:
                    per = (json.loads(s["summary"]).get("accounts") or {}).get(g["profile"] or "", {}) or {}
                except ValueError:
                    per = {}
            g["seconds"] = per.get("seconds") or (s["seconds"] if s else None)
            g["items"] = [dict(r) for r in db.execute(
                "SELECT c.region, c.type, c.resource_id, c.action, r.id AS pk, r.name FROM changes c "
                "LEFT JOIN resources r ON r.account_id = c.account_id AND r.region = c.region AND r.type = c.type "
                "AND r.resource_id = c.resource_id WHERE c.run = ? AND c.account_id = ? "
                "ORDER BY CASE c.action WHEN 'added' THEN 0 WHEN 'modified' THEN 1 ELSE 2 END, c.type, c.resource_id LIMIT ?",
                (g["run"], g["account_id"], per_run))]
    accounts, listed = [], set()
    for profile, entry in sorted(remembered.items()):
        aid = entry.get("account_id")
        listed.add(aid)
        accounts.append({"profile": profile, "account_id": aid, **meta(state, profile), "enabled": entry.get("enabled", True),
                         "last_sync": (dbaccounts.get(aid) or {}).get("last_sync"), "new": counts.get(aid, 0)})
    for aid, row in dbaccounts.items():
        if aid not in listed:
            accounts.append({"profile": row["profile"], "account_id": aid, **meta(state, row["profile"]), "enabled": False,
                             "last_sync": row["last_sync"], "new": counts.get(aid, 0)})
    with closing(inv.open_db()) as db2:
        last = db2.execute("SELECT run, finished, seconds, stopped FROM runs ORDER BY run DESC LIMIT 1").fetchone()
    return {"ready": True, "accounts": accounts, "groups": groups, "new": sum(counts.values()),
            "last_run": dict(last) if last else None,
            "account": account, "only_new": only_new, "days": days}


class Seen(BaseModel):
    account: str = ""  # empty: every account


@router.post("/changes/seen")
def mark_seen(body: Seen):
    db = inv.open_db()
    if db is None:
        return inv.not_ready()
    state = ui()
    with closing(db):
        seen_runs(db, state)
        for account, runs in latest_runs(db).items():
            if not body.account or body.account == account:
                state["seen"][account] = runs[0]
        save_ui(state)
        return {"ok": True, "new": sum(new_counts(db, state).values())}


# ---------------------------------------------------------------------------- search: best match

KINDS = (("ec2/network_interfaces", "Network interfaces"), ("ec2/instances", "Instances"), ("ec2/security_groups", "Security groups"),
         ("ec2/subnets", "Subnets"), ("route53/", "DNS records"), ("elbv2/", "Load balancers"), ("elb/", "Load balancers"),
         ("ec2/vpc_endpoints", "VPC endpoints"), ("ec2/vpcs", "VPCs"), ("iam/", "IAM"))
TYPE_WEIGHT = {"ec2/network_interfaces": 12, "ec2/instances": 11, "elbv2/load_balancers": 9, "ec2/vpc_endpoints": 8,
               "route53/hosted_zones": 6, "ec2/subnets": 5, "ec2/vpcs": 4, "ec2/security_groups": 3}


def kind_of(type_):
    return next((label for prefix, label in KINDS if type_ == prefix or (prefix.endswith("/") and type_.startswith(prefix))), "Other")


def as_ip(text):
    try:
        return ipaddress.ip_address(text.strip())
    except ValueError:
        return None


def env_of_account(state, profile):
    return meta(state, profile)["env"] if profile else ""


CREATED_KEYS = ("CreateTime", "CreationTime", "CreatedTime", "CreateDate", "CreationDate", "CreatedDate", "CreatedAt", "CreationTimestamp",
                "CreationDateTime", "DateCreated", "InstanceCreateTime", "ClusterCreateTime", "LaunchTime", "CreatedOn", "Created")


def created_of(data):
    """When AWS says the resource was created, as an ISO time, or "" when the resource has no such field (VPCs, subnets,
    security groups and hosted zones have none)."""
    try:
        d = json.loads(data) if isinstance(data, str) else dict(data or {})
    except ValueError:
        return ""
    for key in CREATED_KEYS:
        v = d.get(key)
        if v in (None, "", 0):
            continue
        if isinstance(v, (int, float)):
            try:
                return datetime.fromtimestamp(v / 1000 if v > 1e11 else v, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            except (OverflowError, OSError, ValueError):
                continue
        return str(v)
    return ""


def add_created(db, rows):
    """Put each result's AWS creation time on it as "created"."""
    ids = [r["id"] for r in rows if r.get("id") is not None]
    found = {}
    for i in range(0, len(ids), 400):
        chunk = ids[i:i + 400]
        for r in db.execute(f"SELECT id, data FROM resources WHERE id IN ({','.join('?' * len(chunk))})", chunk):
            found[r["id"]] = created_of(r["data"])
    for r in rows:
        r["created"] = found.get(r.get("id"), "")


@router.get("/search/best")
def search_best(q: str = Query("", max_length=500), account: str = "", scope: str = "", limit: int = Query(100, ge=1, le=500)):
    """Search with a best match on top. Every word must match, as in /search; an exact value (an IP,
    an id, a name) ranks first, then the resource kinds people look for most. An IP also finds the
    subnets and the security-group or network-ACL rules whose CIDR holds it."""
    q = q.strip()
    if not q:
        return {"ready": True, "query": q, "hits": [], "kinds": [], "best": None}
    db = inv.open_db()
    if db is None:
        return inv.not_ready()
    state = ui()
    module = inv.aws_db()
    ip = as_ip(q) if " " not in q else None
    lowered = q.lower()
    with closing(db):
        raw = module.search(db, q, account or None, None, None, 300)
        hits = {}
        for p, a, reg, t, name, rid, where, pk in raw:
            values = [w.split(" = ", 1)[1].strip().lower() if " = " in w else "" for w in where]
            exact_id = lowered in (str(rid).lower(), str(name or "").lower())
            exact_value = lowered in values
            why = ("Exact IP" if ip else "Exact ID") if exact_id and str(rid).lower() == lowered else \
                  "Exact name" if exact_id else ("Exact IP" if ip else "Exact value") if exact_value else "Contains"
            score = (100 if exact_id else 80 if exact_value else 20) + TYPE_WEIGHT.get(t, 0)
            hits[pk] = {"id": pk, "profile": p, "account_id": a, "region": reg, "type": t, "name": name, "resource_id": rid,
                        "where": where, "why": why, "score": score}
        if ip and ip.version == 4:
            for r in db.execute("SELECT a.profile, r.account_id, r.region, r.type, r.name, r.resource_id, r.id, r.data "
                                "FROM resources r LEFT JOIN accounts a ON a.account_id = r.account_id WHERE r.type IN "
                                "('ec2/subnets', 'ec2/vpcs')" + (" AND (a.profile = ? OR r.account_id = ?)" if account else ""),
                                (account, account) if account else ()):
                data = json.loads(r["data"])
                cidrs = [data.get("CidrBlock")] + [c.get("CidrBlock") for c in data.get("CidrBlockAssociationSet") or []]
                net = next((c for c in cidrs if c and ip in ipaddress.ip_network(c, strict=False)), None)
                if net and r["id"] not in hits:
                    hits[r["id"]] = {"id": r["id"], "profile": r["profile"], "account_id": r["account_id"], "region": r["region"],
                                     "type": r["type"], "name": r["name"], "resource_id": r["resource_id"],
                                     "where": [f"CidrBlock = {net}"], "why": "IP in CIDR",
                                     "score": 40 + (5 if r["type"] == "ec2/subnets" else 0)}
            for r in db.execute("SELECT DISTINCT n.resource, n.direction, n.peer, n.ports, a.profile, x.account_id, x.region, x.type, "
                                "x.name, x.resource_id FROM network_rules n JOIN resources x ON x.id = n.resource "
                                "LEFT JOIN accounts a ON a.account_id = x.account_id WHERE n.peer_type = 'cidr'"
                                + (" AND (a.profile = ? OR x.account_id = ?)" if account else ""), (account, account) if account else ()):
                try:
                    net = ipaddress.ip_network(r["peer"], strict=False)
                except ValueError:
                    continue
                if ip in net and net.prefixlen == 32 and r["resource"] in hits and hits[r["resource"]]["why"] == "Contains":
                    hits[r["resource"]].update(why="Exact IP", score=70)
                if ip in net and net.prefixlen > 0 and r["resource"] not in hits:
                    hits[r["resource"]] = {"id": r["resource"], "profile": r["profile"], "account_id": r["account_id"],
                                           "region": r["region"], "type": r["type"], "name": r["name"], "resource_id": r["resource_id"],
                                           "where": [f"{r['direction']} rule {r['ports'] or 'all'} = {r['peer']}"],
                                           "why": "Exact IP" if net.prefixlen == 32 else "IP in CIDR",
                                           "score": (70 if net.prefixlen == 32 else 30) + min(net.prefixlen, 32) / 4}
        rows = list(hits.values())
        for h in rows:
            h["kind"] = kind_of(h["type"])
            h["env"] = env_of_account(state, h["profile"])
        if scope in ("prod", "nonprod"):
            rows = [h for h in rows if (h["env"] == "prod") == (scope == "prod")]
        rows.sort(key=lambda h: -h["score"])
        kinds = {}
        for h in rows:
            kinds[h["kind"]] = kinds.get(h["kind"], 0) + 1
        best = best_details(db, rows[0], q, ip, state) if rows else None
        add_created(db, rows[:limit])
        if best:
            best["created"] = next((r["created"] for r in rows if r["id"] == best.get("id")), "")
    return {"ready": True, "query": q, "is_ip": bool(ip), "hits": rows[:limit], "total": len(rows),
            "kinds": sorted(kinds.items(), key=lambda kv: -kv[1]), "best": best}


def named(db, account_id, type_, rid):
    if not rid:
        return None
    r = db.execute("SELECT id, name, data FROM resources WHERE account_id = ? AND type = ? AND resource_id = ? LIMIT 1",
                   (account_id, type_, rid)).fetchone()
    if not r:
        return {"id": None, "resource_id": rid, "name": None, "cidr": None}
    data = json.loads(r["data"])
    return {"id": r["id"], "resource_id": rid, "name": r["name"], "cidr": data.get("CidrBlock"),
            "az": data.get("AvailabilityZone")}


def best_details(db, hit, q, ip, state):
    """The best hit with what it sits in (subnet, VPC), what it is attached to and what points at it."""
    r = db.execute("SELECT data, vpc_id FROM resources WHERE id = ?", (hit["id"],)).fetchone()
    data = json.loads(r["data"]) if r else {}
    attach = data.get("Attachment") or {}
    attached = attach.get("InstanceId") or data.get("Description") or None
    instance = named(db, hit["account_id"], "ec2/instances", attach.get("InstanceId")) if attach.get("InstanceId") else None
    if instance and instance.get("name"):
        attached = f"{instance['name']} ({attach['InstanceId']})"
        if not hit.get("name"):
            hit = {**hit, "name": instance["name"]}
    subnet = named(db, hit["account_id"], "ec2/subnets", data.get("SubnetId"))
    vpc = named(db, hit["account_id"], "ec2/vpcs", data.get("VpcId") or (r["vpc_id"] if r else None))
    if not subnet and ip and ip.version == 4:
        for s in db.execute("SELECT id, resource_id, name, data FROM resources WHERE account_id = ? AND type = 'ec2/subnets'",
                            (hit["account_id"],)):
            d = json.loads(s["data"])
            if d.get("CidrBlock") and ip in ipaddress.ip_network(d["CidrBlock"], strict=False):
                subnet = {"id": s["id"], "resource_id": s["resource_id"], "name": s["name"], "cidr": d["CidrBlock"],
                          "az": d.get("AvailabilityZone")}
                vpc = vpc or named(db, hit["account_id"], "ec2/vpcs", d.get("VpcId"))
                break
    rules = dns = 0
    if ip:
        rules = db.execute("SELECT COUNT(*) FROM network_rules WHERE peer IN (?, ?)", (q, f"{q}/32")).fetchone()[0]
        dns = db.execute("SELECT COUNT(*) FROM dns_records WHERE record_values LIKE ? OR lookup_addresses LIKE ?",
                         (f'%"{q}"%', f'%"{q}"%')).fetchone()[0]
    ips = [x.get("PrivateIpAddress") for x in data.get("PrivateIpAddresses") or [] if x.get("PrivateIpAddress")] or \
          [v for v in [data.get("PrivateIpAddress")] if v]
    return {**hit, "subnet": subnet, "vpc": vpc, "attached": attached, "private_ips": ips,
            "references": {"rules": rules, "dns": dns}}


# ---------------------------------------------------------------------------- subnets and IPs

CATEGORY = (("network_load_balancer", "lb"), ("gateway_load_balancer", "lb"), ("vpc_endpoint", "endpoint"),
            ("gateway_load_balancer_endpoint", "endpoint"), ("nat_gateway", "nat"), ("lambda", "compute"),
            ("transit_gateway", "tgw"))
DESCRIPTIONS = ((r"^ELB (app|net|gwy)/([^/]+)/", "lb"), (r"^ELB ([^ ]+)$", "lb"), (r"AWS Lambda VPC ENI", "compute"),
                (r"Amazon EKS", "compute"), (r"RDSNetworkInterface", "data"), (r"ElastiCache", "data"),
                (r"VPC Endpoint Interface", "endpoint"), (r"Interface for NAT Gateway", "nat"),
                (r"Transit Gateway Attachment", "tgw"), (r"Route 53 Resolver", "endpoint"), (r"EFS mount target", "data"))


TIDY = ((r"VPC Endpoint Interface (vpce-\w+)", "{0}"), (r"Interface for NAT Gateway (nat-\w+)", "NAT {0}"),
        (r"^RDSNetworkInterface$", "RDS"), (r"AWS Lambda VPC ENI-(.+)", "Lambda {0}"),
        (r"Network Interface for Transit Gateway Attachment (tgw-attach-\w+)", "{0}"))


def eni_owner(eni, instances):
    """(label, category) for a network interface: the instance's name, the load balancer, the endpoint…"""
    attach = eni.get("Attachment") or {}
    if attach.get("InstanceId"):
        return instances.get(attach["InstanceId"]) or attach["InstanceId"], "ec2"
    desc = eni.get("Description") or ""
    category = next((c for key, c in CATEGORY if eni.get("InterfaceType") == key), None)
    for pattern, c in DESCRIPTIONS:
        m = re.search(pattern, desc)
        if m:
            category = category or c
            if c == "lb" and m.lastindex:
                desc = m.group(m.lastindex)
            break
    tags = {t.get("Key"): t.get("Value") for t in eni.get("TagSet") or []}
    for pattern, short in TIDY:
        m = re.search(pattern, desc)
        if m:
            desc = short.format(*m.groups())
            break
    label = tags.get("Name") or desc or eni.get("RequesterId") or eni.get("NetworkInterfaceId")
    return label[:80], category or "ec2"


def usable(cidr):
    net = ipaddress.ip_network(cidr, strict=False)
    return max(0, net.num_addresses - 5) if net.version == 4 else net.num_addresses


@router.get("/subnets")
def subnets(account: str = "", vpc: str = ""):
    """The subnets of one VPC, each with every IP the inventory knows in it (from the network interfaces,
    which every resource in a VPC has) and what owns it. Reads the database only."""
    db = inv.open_db()
    if db is None:
        return inv.not_ready()
    state = ui()
    with closing(db):
        accounts = [dict(r) for r in db.execute(
            "SELECT a.account_id, a.profile, COUNT(r.id) AS subnets FROM accounts a JOIN resources r ON r.account_id = a.account_id "
            "AND r.type = 'ec2/subnets' GROUP BY a.account_id ORDER BY a.profile")]
        for a in accounts:
            a.update(meta(state, a["profile"]))
        if not accounts:
            return {"ready": True, "accounts": [], "vpcs": [], "subnets": [], "account": None, "vpc": None}
        chosen = next((a for a in accounts if account in (a["account_id"], a["profile"])), accounts[0])
        aid = chosen["account_id"]
        vpcs = []
        for r in db.execute("SELECT resource_id, name, region, data FROM resources WHERE account_id = ? AND type = 'ec2/vpcs' "
                            "ORDER BY name, resource_id", (aid,)):
            d = json.loads(r["data"])
            vpcs.append({"id": r["resource_id"], "name": r["name"], "region": r["region"], "cidr": d.get("CidrBlock"),
                         "cidrs": [c.get("CidrBlock") for c in d.get("CidrBlockAssociationSet") or [] if c.get("CidrBlock")]})
        subnet_rows = [(r["resource_id"], r["name"], r["region"], json.loads(r["data"])) for r in db.execute(
            "SELECT resource_id, name, region, data FROM resources WHERE account_id = ? AND type = 'ec2/subnets'", (aid,))]
        vpc_ids = [v["id"] for v in vpcs] or sorted({d.get("VpcId") for _, _, _, d in subnet_rows if d.get("VpcId")})
        counts = {}
        for _, _, _, d in subnet_rows:
            counts[d.get("VpcId")] = counts.get(d.get("VpcId"), 0) + 1
        chosen_vpc = vpc if vpc in vpc_ids else max(vpc_ids, key=lambda v: counts.get(v, 0)) if vpc_ids else None
        for v in vpcs:
            v["subnets"] = counts.get(v["id"], 0)
        instances = {}
        for r in db.execute("SELECT resource_id, name FROM resources WHERE account_id = ? AND type = 'ec2/instances'", (aid,)):
            instances[r["resource_id"]] = r["name"] or r["resource_id"]
        enis = [(r["id"], json.loads(r["data"])) for r in db.execute(
            "SELECT id, data FROM resources WHERE account_id = ? AND type = 'ec2/network_interfaces'", (aid,))]
    by_subnet = {}
    for pk, eni in enis:
        if chosen_vpc and eni.get("VpcId") not in (None, chosen_vpc):
            continue
        label, category = eni_owner(eni, instances)
        addresses = [x.get("PrivateIpAddress") for x in eni.get("PrivateIpAddresses") or [] if x.get("PrivateIpAddress")]
        if not addresses and eni.get("PrivateIpAddress"):
            addresses = [eni["PrivateIpAddress"]]
        for address in addresses:
            by_subnet.setdefault(eni.get("SubnetId"), []).append(
                {"ip": address, "what": label, "category": category, "id": pk, "eni": eni.get("NetworkInterfaceId")})
    out = []
    for rid, name, region, d in subnet_rows:
        if chosen_vpc and d.get("VpcId") != chosen_vpc:
            continue
        cidr = d.get("CidrBlock") or ""
        ips = sorted(by_subnet.get(rid, []), key=lambda x: ipaddress.ip_address(x["ip"]))
        tags = {t.get("Key"): t.get("Value") for t in d.get("Tags") or []}
        kind = "public" if d.get("MapPublicIpOnLaunch") else "transit gateway" if re.search(r"tgw|transit", (name or "").lower()) else "private"
        total = usable(cidr) if cidr else 0
        free = d.get("AvailableIpAddressCount")
        out.append({"id": rid, "name": name or tags.get("Name") or rid, "region": region, "cidr": cidr, "az": d.get("AvailabilityZone"),
                    "kind": kind, "usable": total, "used": (total - free) if isinstance(free, int) else len(ips),
                    "known": len(ips), "ips": ips})
    out.sort(key=lambda s: ipaddress.ip_network(s["cidr"], strict=False) if s["cidr"] else ipaddress.ip_network("0.0.0.0/32"))
    return {"ready": True, "accounts": accounts, "account": chosen, "vpcs": vpcs, "vpc": chosen_vpc, "subnets": out,
            "ips": sum(s["known"] for s in out)}


@router.get("/subnets/lookup")
def subnet_lookup(ip: str = Query(..., max_length=64)):
    """Which subnet (in which account and VPC) an IP falls into, and what uses it, if anything."""
    address = as_ip(ip)
    if address is None or address.version != 4:
        raise HTTPException(400, "Type an IPv4 address, e.g. 10.20.15.88.")
    db = inv.open_db()
    if db is None:
        return inv.not_ready()
    state = ui()
    matches = []
    with closing(db):
        profiles = {r["account_id"]: r["profile"] for r in db.execute("SELECT account_id, profile FROM accounts")}
        for r in db.execute("SELECT account_id, resource_id, name, region, data FROM resources WHERE type = 'ec2/subnets'"):
            d = json.loads(r["data"])
            if d.get("CidrBlock") and address in ipaddress.ip_network(d["CidrBlock"], strict=False):
                matches.append({"account_id": r["account_id"], "profile": profiles.get(r["account_id"]),
                                "env": meta(state, profiles.get(r["account_id"]))["env"], "subnet": r["resource_id"],
                                "name": r["name"], "cidr": d["CidrBlock"], "az": d.get("AvailabilityZone"), "vpc": d.get("VpcId"),
                                "region": r["region"], "used_by": []})
        for m in matches:
            instances = {r["resource_id"]: r["name"] or r["resource_id"] for r in db.execute(
                "SELECT resource_id, name FROM resources WHERE account_id = ? AND type = 'ec2/instances'", (m["account_id"],))}
            for r in db.execute("SELECT id, data FROM resources WHERE account_id = ? AND type = 'ec2/network_interfaces' "
                                "AND data LIKE ?", (m["account_id"], f'%"{ip.strip()}"%')):
                eni = json.loads(r["data"])
                if eni.get("SubnetId") == m["subnet"]:
                    label, category = eni_owner(eni, instances)
                    m["used_by"].append({"what": label, "category": category, "id": r["id"]})
    return {"ready": True, "ip": str(address), "matches": matches}


# ---------------------------------------------------------------------------- compare: counts by type

@router.get("/counts")
def type_counts(accounts: str = Query(..., max_length=500)):
    """Resources per type in the given accounts (profiles or numbers, comma-separated), for prod vs non-prod."""
    names = [a for a in accounts.split(",") if a]
    db = inv.open_db()
    if db is None:
        return inv.not_ready()
    with closing(db):
        out = {}
        for name in names[:10]:
            row = db.execute("SELECT account_id FROM accounts WHERE profile = ? OR account_id = ?", (name, name)).fetchone()
            if row is None:
                raise HTTPException(404, f"{name} is not in the inventory.")
            out[name] = {r["type"]: r["n"] for r in db.execute(
                "SELECT type, COUNT(*) n FROM resources WHERE account_id = ? GROUP BY type", (row["account_id"],))}
    return {"ready": True, "counts": out}
