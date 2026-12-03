"""Change Raise: fill Smart IT's create-change form from OWL, in a real browser on this machine.

The page posts a change; this starts app/changeraise/runner.py as its own process (like AWS
Inventory's sync), which opens Chrome, waits while you sign in, fills the form step by step and
stops for you to check it. Each run is a folder under backend/data/change-raise/runs: its
request, the field map and settings it used, status.json, screenshots and trace.
One run at a time: they share the browser profile that keeps you signed in.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from app.changeraise import model, store
from app.core.database import connection
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError

router = APIRouter(prefix="/api/change-raise")

BACKEND = Path(__file__).resolve().parents[2]
FINAL = {"done", "failed", "stopped", "ended"}
RUN_ID = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{4}$")
RUN_FILE = re.compile(r"^[\w.-]+\.(png|zip)$")
PROCESS = None  # the runner this backend started (subprocess.Popen)


def errors(error: ValidationError):
    """Pydantic's errors as 'field: message' lines the form can show next to its fields."""
    out = []
    for item in error.errors():
        where = ".".join(str(p) for p in item["loc"]) or "change"
        out.append({"field": where, "message": item["msg"].removeprefix("Value error, ")})
    return out


def parse(cls, value):
    try:
        return cls.model_validate(value)
    except ValidationError as error:
        raise HTTPException(422, {"message": "Fix the highlighted fields.", "errors": errors(error)}) from None


# ----------------------------------------------------------------------------- meta


@router.get("/meta")
def meta():
    """What the form offers, the settings, and whether this machine can run Playwright."""
    try:
        fields, edited = store.field_map()
        field_map = {"ok": True, "edited": edited, "verified": fields.verified, "url": fields.url,
                     "mapped": sorted({s.field for s in fields.steps if s.field}), "error": None}
    except (ValidationError, ValueError) as error:
        field_map = {"ok": False, "edited": True, "verified": False, "url": "", "mapped": [],
                     "error": str(error)[:2000]}
    return {
        "options": {"change_class": model.CLASSES, "impact": model.IMPACTS, "urgency": model.URGENCIES,
                    "risk_level": model.RISKS, "kinds": model.KINDS},
        "settings": store.settings().model_dump(),
        "field_map": field_map,
        "playwright": importlib.util.find_spec("playwright") is not None,
        "running": current_run(),
    }


@router.put("/settings")
def put_settings(value: store.Settings):
    store.save_settings(value)
    return value.model_dump()


@router.get("/fields")
def get_fields():
    path = store.field_map_path()
    edited = path.exists()
    text = (path if edited else model.DEFAULT_FIELD_MAP).read_text(encoding="utf-8")
    return {"edited": edited, "text": text}


class FieldsText(BaseModel):
    text: str = Field(max_length=500_000)


@router.put("/fields")
def put_fields(value: FieldsText):
    """Save your edited field map; refused unless it is valid, so a run never meets a broken one."""
    try:
        data = json.loads(value.text)
    except ValueError as error:
        raise HTTPException(422, {"message": f"Not valid JSON: {error}", "errors": []}) from None
    parse(model.FieldMap, data)
    store.folder().mkdir(parents=True, exist_ok=True)
    tmp = store.field_map_path().with_suffix(".tmp")
    # Kept readable: it is edited by hand in Settings.
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, store.field_map_path())
    return get_fields()


@router.delete("/fields")
def reset_fields():
    """Back to the field map shipped with OWL."""
    store.field_map_path().unlink(missing_ok=True)
    return get_fields()


class Check(BaseModel):
    request: dict


@router.post("/validate")
def validate(body: Check):
    """Everything a run would refuse, without starting one."""
    try:
        request = model.ChangeRequest.model_validate(body.request)
    except ValidationError as error:
        return {"ok": False, "errors": errors(error), "unmapped": []}
    fields, _ = store.field_map()
    unmapped = fields.unmapped(request)
    return {"ok": not unmapped, "errors": [], "unmapped": unmapped}


# ------------------------------------------------------------------------ templates


class Template(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    # A partial change: a template need not have a summary or dates yet.
    payload: dict


def check_template(value: Template):
    known = set(model.ChangeRequest.model_fields)
    unknown = sorted(set(value.payload) - known)
    if unknown:
        raise HTTPException(422, {"message": f"Unknown fields: {', '.join(unknown)}", "errors": []})
    if len(json.dumps(value.payload)) > 200_000:
        raise HTTPException(413, "The template is too large.")
    return value.name.strip(), json.dumps(value.payload, sort_keys=True)


@router.get("/templates")
def templates():
    with connection() as db:
        rows = db.execute("SELECT id,name,payload,updated_at,uses FROM change_raise_templates "
                          "ORDER BY uses DESC, name COLLATE NOCASE").fetchall()
    return {"templates": [{"id": r["id"], "name": r["name"], "payload": json.loads(r["payload"]),
                           "updated_at": r["updated_at"], "uses": r["uses"]} for r in rows]}


@router.post("/templates")
def add_template(value: Template):
    name, payload = check_template(value)
    now = time.time()
    with connection() as db:
        try:
            cursor = db.execute("INSERT INTO change_raise_templates(name,payload,created_at,updated_at) "
                                "VALUES(?,?,?,?)", (name, payload, now, now))
        except Exception as error:
            if "UNIQUE" in str(error):
                raise HTTPException(409, f"A template named {name!r} exists. Choose another name or update it.") from None
            raise
    return {"id": cursor.lastrowid}


@router.put("/templates/{template_id}")
def update_template(template_id: int, value: Template):
    name, payload = check_template(value)
    with connection() as db:
        try:
            changed = db.execute("UPDATE change_raise_templates SET name=?,payload=?,updated_at=? WHERE id=?",
                                 (name, payload, time.time(), template_id)).rowcount
        except Exception as error:
            if "UNIQUE" in str(error):
                raise HTTPException(409, f"A template named {name!r} exists.") from None
            raise
    if not changed:
        raise HTTPException(404, "No such template.")
    return {"id": template_id}


@router.post("/templates/{template_id}/used")
def used_template(template_id: int):
    with connection() as db:
        db.execute("UPDATE change_raise_templates SET uses=uses+1 WHERE id=?", (template_id,))
    return {"ok": True}


@router.delete("/templates/{template_id}")
def delete_template(template_id: int):
    with connection() as db:
        if not db.execute("DELETE FROM change_raise_templates WHERE id=?", (template_id,)).rowcount:
            raise HTTPException(404, "No such template.")
    return {"ok": True}


# ----------------------------------------------------------------------------- runs


def alive(pid):
    if PROCESS is not None and PROCESS.pid == pid:
        return PROCESS.poll() is None  # also reaps it once it ended
    if not pid:
        return False
    if os.name == "nt":
        from app.api.aws_inventory import windows_alive

        return windows_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def run_folder(run_id):
    if not RUN_ID.match(run_id):
        raise HTTPException(404, "No such run.")
    path = store.runs_folder() / run_id
    if not (path / "run.json").exists():
        raise HTTPException(404, "No such run.")
    return path


def run_state(path: Path, detail=False):
    meta = store.read_json(path / "run.json", {}) or {}
    status = store.read_json(path / "status.json", {}) or {}
    phase = status.get("phase", "starting")
    running = phase not in FINAL and alive(meta.get("pid"))
    if phase not in FINAL and not running:
        status = {**status, "phase": "ended",
                  "message": "The run ended without reporting how (closed or crashed). See its output below."}
    request = store.read_json(path / "request.json", {}) or {}
    out = {"id": path.name, "mode": meta.get("mode"), "started": meta.get("started"),
           "finished": status.get("finished"), "phase": status["phase"] if "phase" in status else phase,
           "running": running, "message": status.get("message", ""), "crq": status.get("crq"),
           "summary": request.get("summary", ""), "stop_requested": (path / "stop").exists() and running}
    if detail:
        out |= {"steps": status.get("steps", []), "step": status.get("step"), "total": status.get("total"),
                "error": status.get("error"), "screenshots": status.get("screenshots", []),
                "trace": (path / "trace.zip").exists(), "request": request, "log": tail(path / "runner.log")}
    return out


def tail(path, lines=80):
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 32 * 1024))
            text = f.read().decode("utf-8", "replace")
    except FileNotFoundError:
        return []
    return text.splitlines()[-lines:]


def all_runs():
    folder = store.runs_folder()
    if not folder.exists():
        return []
    return sorted((p for p in folder.iterdir() if RUN_ID.match(p.name) and (p / "run.json").exists()),
                  key=lambda p: p.name, reverse=True)


def current_run():
    for path in all_runs()[:5]:  # a running one is always among the newest
        state = run_state(path)
        if state["running"]:
            return state["id"]
    return None


@router.get("/runs")
def runs(limit: int = 50):
    return {"runs": [run_state(p) for p in all_runs()[: max(1, min(limit, 500))]], "running": current_run()}


@router.get("/runs/{run_id}")
def run(run_id: str):
    return run_state(run_folder(run_id), detail=True)


class Start(BaseModel):
    request: dict
    mode: str = Field(default="fill", pattern="^(fill|save)$")


@router.post("/runs")
def start(body: Start):
    """Check everything, copy what the run needs into its folder, and start the runner."""
    global PROCESS
    if importlib.util.find_spec("playwright") is None:
        raise HTTPException(400, "Playwright is not installed. Run: backend/.venv/bin/python -m pip install playwright")
    request = parse(model.ChangeRequest, body.request)
    try:
        fields, _ = store.field_map()
    except (ValidationError, ValueError) as error:
        raise HTTPException(400, f"The field map is not valid; fix it in Settings. {str(error)[:500]}") from None
    unmapped = fields.unmapped(request)
    if unmapped:
        raise HTTPException(422, {"message": "These fields have values but the field map has no step for them: "
                                  + ", ".join(unmapped) + ". Clear them or map them in Settings.",
                                  "errors": [{"field": f, "message": "Not in the field map."} for f in unmapped]})
    if current_run():
        raise HTTPException(409, "A run is in progress. Stop it, or close its browser window, first.")
    settings = store.settings()
    run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
    path = store.runs_folder() / run_id
    path.mkdir(parents=True)
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    store.write_json(path / "request.json", request.model_dump(mode="json"))
    store.write_json(path / "fields.json", fields.model_dump(mode="json"))
    store.write_json(path / "settings.json", settings.model_dump())
    store.write_json(path / "run.json", {"mode": body.mode, "started": started, "pid": None})
    command = [sys.executable, "-u", "-m", "app.changeraise.runner", str(path)]
    options = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True})
    if PROCESS is not None:
        PROCESS.poll()
    with open(path / "runner.log", "w", encoding="utf-8") as output:
        try:
            PROCESS = subprocess.Popen(command, cwd=BACKEND, stdin=subprocess.DEVNULL, stdout=output,
                                       stderr=subprocess.STDOUT, env={**os.environ, "PYTHONIOENCODING": "utf-8"}, **options)
        except OSError as error:
            shutil.rmtree(path, ignore_errors=True)
            raise HTTPException(500, f"Could not start the runner: {error}") from None
    store.write_json(path / "run.json", {"mode": body.mode, "started": started, "pid": PROCESS.pid})
    return run_state(path, detail=True)


class Stop(BaseModel):
    force: bool = False


@router.post("/runs/{run_id}/stop")
def stop(run_id: str, body: Stop = Stop()):
    """Stop between steps (the runner reads the stop file within a second); force ends the
    runner and its browser at once."""
    path = run_folder(run_id)
    state = run_state(path)
    if not state["running"]:
        raise HTTPException(409, "This run is not running.")
    (path / "stop").write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    if body.force:
        pid = (store.read_json(path / "run.json", {}) or {}).get("pid")
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=30)
            else:
                os.killpg(pid, signal.SIGKILL)  # the runner leads its own group, with its browser
        except (ProcessLookupError, PermissionError, OSError, subprocess.TimeoutExpired):
            pass
        if PROCESS is not None and PROCESS.pid == pid:
            try:
                PROCESS.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
        status = store.read_json(path / "status.json", {}) or {}
        if status.get("phase") not in FINAL:
            store.write_json(path / "status.json", {**status, "phase": "stopped", "finished": time.strftime(
                "%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "message": "Quit at once. Nothing was saved by this run "
                "unless you saved it yourself."})
    return run_state(path, detail=True)


@router.get("/runs/{run_id}/files/{name}")
def run_file(run_id: str, name: str):
    path = run_folder(run_id)
    if not RUN_FILE.match(name) or not (path / name).is_file():
        raise HTTPException(404, "No such file.")
    return FileResponse(path / name, headers={"Cache-Control": "no-store"})


@router.delete("/runs/{run_id}")
def delete_run(run_id: str):
    path = run_folder(run_id)
    if run_state(path)["running"]:
        raise HTTPException(409, "Stop the run first.")
    shutil.rmtree(path)
    return {"ok": True}
