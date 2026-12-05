"""Smart IT automation jobs: start scripts/changepilot_smartit.py, follow it, record the CRQ it captures.

One job at a time. The worker runs with the same Python as OWL's backend and opens the installed
Chrome (or Edge) with Change Pilot's own browser profile, so the Smart IT SSO session is kept
between runs. Change Pilot never saves in Smart IT; the engineer does.
"""

import importlib.util
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from app.changepilot import catalog, context, store

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "changepilot_smartit.py"
ACTIVE = ("starting", "waiting_login", "filling", "verifying", "waiting_save")
_processes: dict[int, subprocess.Popen] = {}


def playwright_ready():
    return importlib.util.find_spec("playwright") is not None


def check_field_map(fields):
    if not isinstance(fields, list) or not fields:
        raise ValueError("The field map must be a list with at least one field.")
    keys = set()
    for i, f in enumerate(fields, start=1):
        if not isinstance(f, dict):
            raise ValueError(f"Field {i} is not an object.")
        key = str(f.get("key", "")).strip()
        if not key or key in keys:
            raise ValueError(f"Field {i}: 'key' is missing or repeated.")
        keys.add(key)
        if f.get("kind", "text") not in catalog.FIELD_KINDS:
            raise ValueError(f"{key}: kind must be one of {', '.join(catalog.FIELD_KINDS)}.")
        loc = f.get("locator")
        if not isinstance(loc, dict) or not any(loc.get(k) for k in ("css", "ng_model", "placeholder", "role", "label")):
            raise ValueError(f"{key}: locator needs one of css, ng_model, placeholder, role or label.")
        if f.get("readback", "exact") not in ("exact", "contains", "none"):
            raise ValueError(f"{key}: readback must be exact, contains or none.")
        bad = context.unknown(f.get("value", ""))
        if bad:
            raise ValueError(f"{key}: unknown placeholder {', '.join('{' + b + '}' for b in bad)}.")
    return fields


def folder_for(job_id):
    folder = store.data_folder() / "jobs" / str(job_id)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def active_job():
    with store.connection() as db:
        row = db.execute(f"SELECT * FROM smartit_jobs WHERE phase IN ({','.join('?' * len(ACTIVE))}) ORDER BY id DESC LIMIT 1",
                         ACTIVE).fetchone()
    if row and not alive(row):
        refresh(dict(row))
        return None
    return dict(row) if row else None


def alive(row):
    proc = _processes.get(row["id"])
    if proc is not None:
        return proc.poll() is None
    pid = row["pid"]
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def start(project, env, values, settings):
    if not playwright_ready():
        raise ValueError("Playwright is not installed for OWL's Python. In the owl folder run: "
                         "backend/.venv/bin/pip install playwright  (it uses your installed Chrome; no browser download needed).")
    running = active_job()
    if running:
        raise ValueError(f"A Smart IT job is already running (job {running['id']}). Stop it first.")
    fields = check_field_map(settings.get("field_map") or catalog.DEFAULT_FIELD_MAP)
    rendered = [{**f, "value": context.render(f.get("value", ""), values)} for f in fields]
    profile = store.data_folder() / "browser-profile"
    profile.mkdir(parents=True, exist_ok=True)
    with store.connection() as db:
        job_id = db.execute("INSERT INTO smartit_jobs (project_id, env, folder, started_at) VALUES (?,?,?,?)",
                            (project["id"], env, "", store.now())).lastrowid
        folder = folder_for(job_id)
        db.execute("UPDATE smartit_jobs SET folder = ? WHERE id = ?", (str(folder), job_id))
    spec = {"url": settings.get("smartit_create_url"), "channel": settings.get("browser_channel", "chrome"),
            "profile_dir": str(profile), "wait_minutes": int(settings.get("crq_wait_minutes", 20)), "fields": rendered,
            "headless": bool(os.environ.get("OWL_CHANGE_PILOT_HEADLESS"))}
    (folder / "job.json").write_text(json.dumps(spec, indent=2), encoding="utf-8")
    log = open(folder / "worker.log", "w", encoding="utf-8")  # noqa: SIM115 - the child keeps it
    kwargs = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    try:
        proc = subprocess.Popen([sys.executable, str(SCRIPT), str(folder)], stdout=log, stderr=subprocess.STDOUT, **kwargs)
    finally:
        log.close()  # the worker has its own handle
    _processes[job_id] = proc
    with store.connection() as db:
        db.execute("UPDATE smartit_jobs SET pid = ? WHERE id = ?", (proc.pid, job_id))
    return job_id


def status_file(row):
    try:
        return json.loads((Path(row["folder"]) / "status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def refresh(row):
    """Copy the worker's status into the job row; a worker that died without finishing is marked failed."""
    status = status_file(row)
    phase = status.get("phase") or row["phase"]
    message = status.get("message") or row["message"]
    if phase in ACTIVE and not alive(row):
        phase, message = "failed", (message + " — the worker stopped unexpectedly. See worker.log.").strip(" —")
    finished = row["finished_at"] or (store.now() if phase not in ACTIVE else None)
    with store.connection() as db:
        db.execute("UPDATE smartit_jobs SET phase = ?, message = ?, crq = ?, finished_at = ? WHERE id = ?",
                   (phase, message, status.get("crq", row["crq"]) or "", finished, row["id"]))
    row.update(phase=phase, message=message, crq=status.get("crq", row["crq"]) or "", finished_at=finished)
    return row, status


def get(job_id):
    with store.connection() as db:
        row = db.execute("SELECT * FROM smartit_jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        return None, {}
    return refresh(dict(row))


def stop(job_id):
    row, _ = get(job_id)
    if row is None:
        return False
    (Path(row["folder"]) / "stop").write_text("stop", encoding="utf-8")
    deadline = time.time() + 6
    while time.time() < deadline and alive(row):
        time.sleep(0.3)
    if alive(row):
        try:
            proc = _processes.get(row["id"])
            if proc is not None:
                proc.terminate()
            elif row["pid"]:
                os.kill(row["pid"], signal.SIGTERM)
        except OSError:
            pass
    return True


def screenshot_path(row, name):
    path = (Path(row["folder"]) / name).resolve()
    if path.parent != Path(row["folder"]).resolve() or path.suffix != ".png" or not path.exists():
        return None
    return path
