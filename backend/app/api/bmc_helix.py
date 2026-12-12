"""BMC Helix API: projects, readiness, the changes register, patterns and rules, connections.

BMC Helix never writes to Smart IT. A change number is recorded here after the engineer
saves the change in Smart IT; the register then tracks it environment by environment.
"""

import base64
import binascii
import csv
import io
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.bmchelix import catalog, context, direction, discovery, excel, inventory, readiness, smartit, store
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field, field_validator

router = APIRouter(prefix="/api/bmc-helix")

CRQ = re.compile(r"^CRQ\d{6,20}$")
JSON_FIELDS = ("envs", "clouds", "zones", "shared_services", "onprem_services")


# ------------------------------------------------------------------ models


class TechAsset(BaseModel):
    asset_id: str = Field("", max_length=200)
    name: str = Field("", max_length=300)
    owner: str = Field("", max_length=200)
    uuid: str = Field("", max_length=100)
    tat: str = Field("", max_length=100)


class DeployableAsset(BaseModel):
    tech_asset: str = Field("", max_length=200)  # the asset id of the tech asset it belongs to
    name: str = Field("", max_length=300)
    uuid: str = Field("", max_length=100)  # the dauuid
    services: dict[str, str] = Field(default_factory=dict)  # AKMS / DCaaS the dauuid uses, with their port; port 443 itself is always there
    flags: dict[str, bool] = Field(default_factory=dict)  # vpcEndpoints, s3GatewayEndpoint, dynamoDbGatewayEndpoint; missing: the sheet's defaults


class EksScope(BaseModel):
    all: bool = True  # every tech asset, or only the ones listed
    assets: list[str] = Field(default_factory=list, max_length=200)  # asset ids


class CloudAccount(BaseModel):
    env: str
    cloud: str
    account_id: str = Field("", max_length=100)
    account_name: str = Field("", max_length=200)
    region: str = Field("", max_length=50)
    network_id: str = Field("", max_length=200)
    source: str = Field("manual", pattern="^(manual|aws_inventory|azure_inventory)$")


class Zone(BaseModel):
    site: str
    zone: str


class OnpremScope(BaseModel):
    """One direction's on-prem scope: the services and zones the project needs for ingress (or egress)."""
    services: list[str] = Field(default_factory=list, max_length=50)
    zones: list[Zone] = Field(default_factory=list, max_length=20)


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=300)
    program_name: str = Field("", max_length=300)
    product_name: str = Field("", max_length=300)
    product_type: str = Field("", max_length=200)
    product_id: str = Field("", max_length=200)
    product_uuid: str = Field("", max_length=100)
    use_case: str = Field("", max_length=20)
    reference: str = Field("", max_length=300)
    jira_feature: str = Field("", max_length=100)  # optional: the Jira feature (epic) number, G1457-183
    change_owner: str = Field("", max_length=200)
    summary: str = Field("", max_length=5000)
    description: str = Field("", max_length=50000)
    justification: str = Field("", max_length=20000)
    envs: list[str] = []
    clouds: list[str] = []
    zones: list[Zone] = []
    shared_services: list[str] = Field(default_factory=list, max_length=50)
    onprem_services: list[str] = Field(default_factory=list, max_length=20)
    ingress: OnpremScope | None = None  # on-prem scope per direction; zones/onprem_services above become their union
    egress: OnpremScope | None = None
    tech_assets: list[TechAsset] = Field(default_factory=list, max_length=200)
    deployable_assets: list[DeployableAsset] = Field(default_factory=list, max_length=1000)
    eks_scope: EksScope = Field(default_factory=EksScope)
    uaa: dict[str, dict[str, str]] = Field(default_factory=dict)  # UC-10 per environment: AD group and destination .sep record
    dbx: dict[str, dict[str, str]] = Field(default_factory=dict)  # per environment: Databricks workspace URL and optional endpoint service
    cloud_accounts: list[CloudAccount] = Field(default_factory=list, max_length=40)

    @field_validator("envs")
    @classmethod
    def known_envs(cls, value):
        bad = [v for v in value if v not in catalog.ENVS]
        if bad:
            raise ValueError(f"Unknown environment: {', '.join(bad)}")
        return [e for e in catalog.ENVS if e in value]

    @field_validator("clouds")
    @classmethod
    def known_clouds(cls, value):
        bad = [v for v in value if v not in catalog.CLOUDS]
        if bad:
            raise ValueError(f"Unknown cloud: {', '.join(bad)}")
        return [c for c in catalog.CLOUDS if c in value]

    @field_validator("zones")
    @classmethod
    def known_zones(cls, value):
        seen, out = set(), []
        for z in value:
            if z.site not in catalog.ZONES or z.zone not in catalog.ZONES[z.site]["zones"]:
                raise ValueError(f"Unknown on-prem zone: {z.site} / {z.zone}")
            if (z.site, z.zone) not in seen:
                seen.add((z.site, z.zone))
                out.append(z)
        return out


class ChangeIn(BaseModel):
    project_id: int
    env: str
    crq: str = Field(max_length=30)
    url: str = Field("", max_length=2000)
    summary: str = Field("", max_length=5000)
    window_start: str = Field("", max_length=40)
    window_end: str = Field("", max_length=40)
    status: str = "pending_approval"
    notes: str = Field("", max_length=5000)
    override_reason: str = Field("", max_length=1000)


class ChangeUpdate(BaseModel):
    crq: str | None = Field(None, max_length=30)
    url: str | None = Field(None, max_length=2000)
    summary: str | None = Field(None, max_length=5000)
    window_start: str | None = Field(None, max_length=40)
    window_end: str | None = Field(None, max_length=40)
    status: str | None = None
    notes: str | None = Field(None, max_length=5000)


class ChangeDetails(BaseModel):
    """What every change for an approved pattern carries: reference, owner, justification."""
    reference: str = Field("", max_length=200)
    change_owner: str = Field("", max_length=200)
    justification: str = Field("", max_length=5000)
    summary: str = Field("", max_length=500)  # the change template: what the change record's Summary and Description say
    description: str = Field("", max_length=5000)


DETAIL_FIELDS = ("reference", "change_owner", "justification", "summary", "description")


def pattern_details(use_case):
    try:
        return json.loads((use_case or {}).get("change_details") or "{}")
    except ValueError:
        return {}


def apply_pattern(project, use_case):
    """Reference, owner and justification come from the approved pattern; a project's own older values fill
    only what the pattern leaves empty."""
    details = pattern_details(use_case)
    for field in DETAIL_FIELDS:
        if str(details.get(field) or "").strip():
            project[field] = details[field]
    return project


class UseCaseUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=300)
    description: str = Field("", max_length=5000)
    also_involves: str = Field("", max_length=500)
    status: str = Field(pattern="^(approved|proposed|draft)$")
    rule_sets: list[str] = []
    reaches_onprem: bool = False
    change_details: ChangeDetails | None = None


class RuleIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    type: str
    checked_at: str
    severity: str
    example: str = Field("", max_length=500)

    @field_validator("type")
    @classmethod
    def known_type(cls, v):
        if v not in catalog.RULE_TYPES:
            raise ValueError(f"Type must be one of {', '.join(catalog.RULE_TYPES)}")
        return v

    @field_validator("checked_at")
    @classmethod
    def known_stage(cls, v):
        if v not in catalog.CHECKED_AT:
            raise ValueError(f"Checked at must be one of {', '.join(catalog.CHECKED_AT)}")
        return v

    @field_validator("severity")
    @classmethod
    def known_severity(cls, v):
        if v not in catalog.SEVERITIES:
            raise ValueError("Severity must be block or warn")
        return v


class NewRule(RuleIn):
    id: str = Field("", max_length=20)


class RuleSetIn(BaseModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,30}$")
    name: str = Field(min_length=1, max_length=200)
    kind: str = Field("format", pattern="^(format|process)$")


class OnpremUpload(BaseModel):
    kind: str
    filename: str = Field(min_length=1, max_length=300)
    content: list | dict


class SettingsIn(BaseModel):
    smartit_url: str = Field(pattern=r"^https?://", max_length=500)
    warn_days: int = Field(ge=1, le=365)
    block_days: int = Field(ge=1, le=365)
    summary_words: int = Field(ge=10, le=500)


# ------------------------------------------------------------------ helpers


def decode_project(row):
    project = dict(row)
    for field in JSON_FIELDS:
        project[field] = json.loads(project[field] or "[]")
    saved = {}
    for way in ("ingress", "egress"):
        try:
            saved[way] = json.loads(project.get(way) or "null")
        except ValueError:
            saved[way] = None
    if saved["ingress"] is None and saved["egress"] is None:
        # Saved before the two lists existed: its single on-prem scope counts for both directions until it is edited.
        old = {"services": project["onprem_services"], "zones": project["zones"]}
        saved = {"ingress": old, "egress": old}
    project["ingress"], project["egress"] = direction.clean(saved["ingress"]), direction.clean(saved["egress"])
    return project


def load_project(db, project_id):
    row = db.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Project not found.")
    project = decode_project(row)
    project["plan"] = json.loads(project.get("plan") or "{}")
    project["tech_assets"] = [dict(r) for r in db.execute(
        "SELECT asset_id, name, owner, uuid, tat FROM tech_assets WHERE project_id = ? ORDER BY position", (project_id,))]
    from app.bmchelix import eksegress

    project["deployable_assets"] = []
    for r in db.execute("SELECT tech_asset, name, uuid, flags, services FROM deployable_assets WHERE project_id = ? ORDER BY position", (project_id,)):
        try:
            saved = json.loads(r["flags"] or "{}")
        except ValueError:
            saved = {}
        try:
            extra = json.loads(r["services"] or "{}")
        except ValueError:
            extra = {}
        project["deployable_assets"].append({"tech_asset": r["tech_asset"], "name": r["name"], "uuid": r["uuid"],
                                             "flags": eksegress.flags_of(saved), "services": eksegress.services_of(extra)})
    try:
        scope = json.loads(project.get("eks_scope") or "{}")
    except ValueError:
        scope = {}
    try:
        dbx = json.loads(project.get("dbx") or "{}")
    except ValueError:
        dbx = {}
    project["dbx"] = dbx if isinstance(dbx, dict) else {}
    try:
        uaa = json.loads(project.get("uaa") or "{}")
    except ValueError:
        uaa = {}
    project["uaa"] = uaa if isinstance(uaa, dict) else {}
    project["eks_scope"] = {"all": bool(scope.get("all", True)), "assets": list(scope.get("assets") or [])}
    project["cloud_accounts"] = [dict(r) for r in db.execute(
        "SELECT env, cloud, account_id, account_name, region, network_id, source FROM cloud_accounts WHERE project_id = ?",
        (project_id,))]
    return apply_pattern(project, use_case_row(db, project.get("use_case")))


def project_changes(db, project_id):
    return [dict(r) for r in db.execute(
        "SELECT * FROM changes WHERE project_id = ? ORDER BY raised_at", (project_id,))]


def prerequisites(db, project_id):
    return [dict(r) for r in db.execute("SELECT id, text, done FROM prerequisites WHERE project_id = ? ORDER BY position", (project_id,))]


def work_items(db, project_id):
    return [dict(r) | {"envs": json.loads(r["envs"])} for r in db.execute(
        "SELECT id, name, team, envs FROM work_items WHERE project_id = ? ORDER BY position", (project_id,))]


def use_case_row(db, code):
    if not code:
        return None
    row = db.execute("SELECT * FROM use_cases WHERE code = ?", (code,)).fetchone()
    return dict(row) if row else None


def evaluate(db, project, settings):
    """Readiness for every environment, plus each environment's state."""
    changes = project_changes(db, project["id"])
    use_case = use_case_row(db, project["use_case"])
    common = readiness.project_checks(project, settings, use_case)
    extras = {"plan": project["plan"], "prerequisites": prerequisites(db, project["id"]), "discovery": {}}
    for r in db.execute("SELECT * FROM discovery_results WHERE project_id = ?", (project["id"],)):
        extras["discovery"].setdefault(r["env"], []).append(dict(r))
    envs = {}
    for env in catalog.ENVS:
        checks = common + readiness.env_checks(project, env, settings, changes, use_case, extras) if env in project["envs"] else []
        envs[env] = {"env": env, "label": catalog.ENV_LABELS[env], "checks": checks,
                     "state": readiness.env_state(project, env, checks, changes),
                     "changes": [c for c in changes if c["env"] == env]}
    return envs, changes, use_case


def write_project(db, project_id, value: ProjectIn):
    stamp = store.now()
    if value.use_case and not db.execute("SELECT 1 FROM use_cases WHERE code = ?", (value.use_case,)).fetchone():
        raise HTTPException(400, f"Unknown use case {value.use_case}.")
    fields = value.model_dump(exclude={"tech_assets", "cloud_accounts", "deployable_assets", "eks_scope", "dbx", "uaa", "ingress", "egress"})
    if value.ingress is not None or value.egress is not None:
        for way in ("ingress", "egress"):
            for z in (getattr(value, way) or OnpremScope()).zones:
                if z.site not in catalog.ZONES or z.zone not in catalog.ZONES[z.site]["zones"]:
                    raise HTTPException(400, f"Unknown on-prem zone: {z.site} / {z.zone}")
        both = direction.union(*[(getattr(value, way).model_dump() if getattr(value, way) else {}) for way in ("ingress", "egress")])
        fields["onprem_services"], fields["zones"] = both["services"], both["zones"]
        fields["ingress"] = json.dumps(direction.clean(value.ingress.model_dump() if value.ingress else {}))
        fields["egress"] = json.dumps(direction.clean(value.egress.model_dump() if value.egress else {}))
    else:
        fields["zones"] = [z.model_dump() for z in value.zones]
    fields["uaa"] = json.dumps({e: {"ad_group": str(v.get("ad_group", "")).strip(), "sep": str(v.get("sep", "")).strip()}
                                for e, v in value.uaa.items() if e in catalog.ENVS and isinstance(v, dict)})
    fields["dbx"] = json.dumps({e: {"url": str(v.get("url", "")).strip(), "service": str(v.get("service", "")).strip()}
                                for e, v in value.dbx.items() if e in catalog.ENVS and isinstance(v, dict)})
    fields["eks_scope"] = json.dumps(value.eks_scope.model_dump())
    for field in JSON_FIELDS:
        fields[field] = json.dumps(fields[field])
    if project_id is None:
        next_id = (db.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM projects").fetchone()[0])
        fields.update(code=f"PRJ-{next_id:04d}", created_at=stamp, updated_at=stamp)
        cols = ", ".join(fields)
        project_id = db.execute(f"INSERT INTO projects ({cols}) VALUES ({', '.join('?' * len(fields))})",
                                tuple(fields.values())).lastrowid
    else:
        fields["updated_at"] = stamp
        sets = ", ".join(f"{k} = ?" for k in fields)
        db.execute(f"UPDATE projects SET {sets} WHERE id = ?", (*fields.values(), project_id))
    db.execute("DELETE FROM tech_assets WHERE project_id = ?", (project_id,))
    for i, asset in enumerate(value.tech_assets):
        if any(str(v).strip() for v in asset.model_dump().values()):
            db.execute("INSERT INTO tech_assets (project_id, position, asset_id, name, owner, uuid, tat) VALUES (?,?,?,?,?,?,?)",
                       (project_id, i, asset.asset_id.strip(), asset.name.strip(), asset.owner.strip(),
                        asset.uuid.strip(), asset.tat.strip()))
    db.execute("DELETE FROM deployable_assets WHERE project_id = ?", (project_id,))
    for i, da in enumerate(value.deployable_assets):
        if da.name.strip() or da.uuid.strip():
            from app.bmchelix import eksegress

            db.execute("INSERT INTO deployable_assets (project_id, position, tech_asset, name, uuid, port, flags, services) VALUES (?,?,?,?,?,?,?,?)",
                       (project_id, i, da.tech_asset.strip(), da.name.strip(), da.uuid.strip(), eksegress.PORT,
                        json.dumps(eksegress.flags_of(da.flags)), json.dumps(eksegress.services_of(da.services))))
    db.execute("DELETE FROM cloud_accounts WHERE project_id = ?", (project_id,))
    seen = set()
    for account in value.cloud_accounts:
        key = (account.env, account.cloud)
        if account.env not in value.envs or account.cloud not in value.clouds or account.cloud == "onprem" or key in seen:
            continue
        seen.add(key)
        db.execute("INSERT INTO cloud_accounts (project_id, env, cloud, account_id, account_name, region, network_id, source) "
                   "VALUES (?,?,?,?,?,?,?,?)",
                   (project_id, account.env, account.cloud, account.account_id.strip(), account.account_name.strip(),
                    account.region.strip(), account.network_id.strip(), account.source))
    return project_id


def normal_crq(value):
    crq = str(value or "").strip().upper()
    if not CRQ.match(crq):
        raise HTTPException(400, "Change number must look like CRQ000001234567.")
    return crq


def check_status(value):
    if value not in catalog.CHANGE_STATUSES:
        raise HTTPException(400, f"Status must be one of {', '.join(catalog.CHANGE_STATUSES)}.")
    return value


def check_url(value):
    if value and not re.match(r"^https?://", value):
        raise HTTPException(400, "Change link must start with http:// or https://.")
    return value


def window_ok(start, end):
    for v in (start, end):
        if v:
            try:
                datetime.fromisoformat(v.replace("Z", "+00:00"))
            except ValueError:
                raise HTTPException(400, f"'{v}' is not a date and time (use 2026-12-11T10:00).")
    if start and end and end <= start:
        raise HTTPException(400, "The window must end after it starts.")


def change_row(db, row):
    out = dict(row)
    project = db.execute("SELECT code, name, use_case FROM projects WHERE id = ?", (row["project_id"],)).fetchone()
    out.update(project_code=project["code"], project_name=project["name"], use_case=project["use_case"])
    return out


# ------------------------------------------------------------------ catalog and overview


@router.get("/catalog")
def get_catalog():
    store.ensure()
    with store.connection() as db:
        use_cases = [dict(r) | {"rule_sets": json.loads(r["rule_sets"]), "reaches_onprem": bool(r["reaches_onprem"]),
                                "steps": json.loads(r["steps"]), "excel_map": json.loads(r["excel_map"]),
                                "change_details": pattern_details(dict(r))}
                     for r in db.execute("SELECT * FROM use_cases ORDER BY position")]
    return {
        "envs": [{"id": e, "label": catalog.ENV_LABELS[e]} for e in catalog.ENVS],
        "clouds": [{"id": c, "label": catalog.CLOUD_LABELS[c]} for c in catalog.CLOUDS],
        "zones": [{"site": k, "label": v["label"], "zones": v["zones"]} for k, v in catalog.ZONES.items()],
        "product_types": catalog.PRODUCT_TYPES,
        "use_cases": use_cases,
        "change_statuses": list(catalog.CHANGE_STATUSES),
        "onprem_kinds": [{"id": k, **v} for k, v in catalog.ONPREM_KINDS.items()],
        "rule_types": list(catalog.RULE_TYPES), "checked_at": list(catalog.CHECKED_AT),
        "settings": store.settings(),
        "change_classes": list(catalog.CHANGE_CLASSES), "field_kinds": list(catalog.FIELD_KINDS),
        "placeholders": context.PLACEHOLDERS, "default_field_map": catalog.DEFAULT_FIELD_MAP,
    }


@router.get("/overview")
def overview():
    store.ensure()
    soon = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
    today = datetime.now(timezone.utc).date().isoformat()
    with store.connection() as db:
        counts = {r["status"]: r["n"] for r in db.execute("SELECT status, COUNT(*) n FROM changes GROUP BY status")}
        upcoming = db.execute(
            "SELECT COUNT(*) FROM changes WHERE status IN ('pending_approval','scheduled') AND window_start >= ? AND window_start <= ?",
            (today, soon)).fetchone()[0]
        projects = db.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
    return {"projects": projects, "changes": counts, "scheduled_next_7_days": upcoming,
            "aws": inventory.aws_status(), "onprem": inventory.onprem_files(), "settings": store.settings()}


# ------------------------------------------------------------------ projects


@router.get("/projects")
def list_projects():
    store.ensure()
    settings = store.settings()
    out = []
    with store.connection() as db:
        ids = [r["id"] for r in db.execute("SELECT id FROM projects ORDER BY updated_at DESC")]
        for pid in ids:
            project = load_project(db, pid)
            envs, changes, use_case = evaluate(db, project, settings)
            nxt = next_step(project, envs)
            out.append({"id": pid, "code": project["code"], "name": project["name"], "use_case": project["use_case"],
                        "use_case_name": use_case["name"] if use_case else "", "clouds": project["clouds"],
                        "owner": project["change_owner"], "updated_at": project["updated_at"],
                        "envs": {e: v["state"] for e, v in envs.items()}, "next": nxt,
                        "details": {k: v for k, v in project.items() if k != "plan"}})
    try:
        names = {s["slug"]: s["name"] for s in inventory.onprem_services()}
    except Exception:  # noqa: BLE001
        names = {}
    return {"projects": out, "service_names": names, "zone_labels": {k: v["label"] for k, v in catalog.ZONES.items()}}


def next_step(project, envs):
    for env in catalog.ENVS:
        state = envs[env]["state"]
        label = catalog.ENV_LABELS[env]
        if state == "ready":
            return f"Raise {label} change"
        if state == "raised":
            return f"Wait for {label} change to close"
        if state == "waiting":
            clouds = [catalog.CLOUD_LABELS[c] for c in project["clouds"] if c in ("aws", "azure")]
            return f"Add the {label} {' / '.join(clouds)} account when it is created"
        if state == "blocked":
            fails = [c for c in envs[env]["checks"] if c["status"] == "fail"]
            return f"Fix {len(fails)} check{'s' if len(fails) != 1 else ''} for {label}"
    return "Completed" if project["envs"] else "Choose environments"


@router.post("/projects")
def create_project(value: ProjectIn):
    store.ensure()
    with store.connection() as db:
        project_id = write_project(db, None, value)
    return get_project(project_id)


@router.get("/projects/{project_id}")
def get_project(project_id: int):
    store.ensure()
    settings = store.settings()
    with store.connection() as db:
        project = load_project(db, project_id)
        envs, _, use_case = evaluate(db, project, settings)
        confirm = readiness.to_confirm(use_case)
    return {"project": project, "use_case": use_case, "envs": envs, "to_confirm": confirm,
            "summary_words": readiness.words(project["summary"]), "settings": settings}


@router.put("/projects/{project_id}")
def update_project(project_id: int, value: ProjectIn):
    store.ensure()
    with store.connection() as db:
        load_project(db, project_id)
        write_project(db, project_id, value)
    return get_project(project_id)


@router.delete("/projects/{project_id}")
def delete_project(project_id: int, confirm: str = Query("")):
    store.ensure()
    with store.connection() as db:
        project = load_project(db, project_id)
        if confirm != project["code"]:
            raise HTTPException(400, f"Type the project code {project['code']} to delete it and its change history.")
        db.execute("DELETE FROM projects WHERE id = ?", (project_id,))
    return {"ok": True}


# ------------------------------------------------------------------ changes register


@router.get("/changes")
def list_changes(env: str = "", status: str = "", q: str = Query("", max_length=200), project_id: int | None = None):
    store.ensure()
    sql, args = "SELECT c.* FROM changes c JOIN projects p ON p.id = c.project_id WHERE 1=1", []
    if env:
        sql += " AND c.env = ?"
        args.append(env)
    if status:
        sql += " AND c.status = ?"
        args.append(status)
    if project_id:
        sql += " AND c.project_id = ?"
        args.append(project_id)
    if q.strip():
        like = f"%{q.strip()}%"
        sql += " AND (c.crq LIKE ? OR c.summary LIKE ? OR p.name LIKE ? OR p.code LIKE ?)"
        args += [like] * 4
    sql += " ORDER BY CASE c.env WHEN 'dev' THEN 0 WHEN 'stage' THEN 1 WHEN 'mtf' THEN 2 ELSE 3 END, c.window_start DESC, c.raised_at DESC"
    with store.connection() as db:
        rows = [change_row(db, r) for r in db.execute(sql, args)]
    return {"changes": rows}


@router.post("/changes")
def record_change(value: ChangeIn):
    """Record a change number after it was saved in Smart IT. Enforces order and no duplicates."""
    store.ensure()
    with store.connection() as db:
        return insert_change(db, value)


def insert_change(db, value: ChangeIn, excel_sha=""):
    crq = normal_crq(value.crq)
    check_status(value.status)
    check_url(value.url)
    window_ok(value.window_start, value.window_end)
    settings = store.settings()
    project = load_project(db, value.project_id)
    if value.env not in project["envs"]:
        raise HTTPException(400, f"{value.env} is not in this project's scope.")
    if db.execute("SELECT 1 FROM changes WHERE crq = ?", (crq,)).fetchone():
        raise HTTPException(409, f"{crq} is already recorded.")
    envs, changes, use_case = evaluate(db, project, settings)
    checks = {c["id"]: c for c in envs[value.env]["checks"]}
    if checks.get("E-DUP", {}).get("status") == "fail":
        raise HTTPException(409, f"An open change is already recorded for {catalog.ENV_LABELS[value.env]}: "
                                 f"{checks['E-DUP']['detail']}. Close or cancel it first.")
    notes = value.notes.strip()
    if checks.get("E-GATE", {}).get("status") == "fail":
        reason = value.override_reason.strip()
        if len(reason) < 10:
            raise HTTPException(409, checks["E-GATE"]["detail"] + ". To record it anyway, give a reason (10+ characters).")
        notes = (notes + "\n" if notes else "") + f"Order overridden: {reason}"
    window = (project["plan"].get("windows") or {}).get(value.env, {})
    start = value.window_start or window.get("start", "")
    end = value.window_end or window.get("end", "")
    snapshot = {}
    aws = next((a for a in project["cloud_accounts"] if a["env"] == value.env and a["cloud"] == "aws"), None)
    if aws:
        found = inventory.aws_account(aws["account_id"])
        snapshot = {"aws_account": aws["account_id"], "last_sync": found["last_sync"] if found else None}
    if excel_sha:
        snapshot["excel_sha256"] = excel_sha
    summary = value.summary.strip() or f"[{catalog.ENV_LABELS[value.env].upper()}] {project['summary']}".strip()
    stamp = store.now()
    new_id = db.execute(
        "INSERT INTO changes (project_id, env, crq, url, summary, window_start, window_end, status, notes, "
        "inventory_snapshot, raised_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (project["id"], value.env, crq, value.url.strip(), summary, start, end,
         value.status, notes, json.dumps(snapshot) if snapshot else "", stamp, stamp)).lastrowid
    db.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (stamp, project["id"]))
    row = db.execute("SELECT * FROM changes WHERE id = ?", (new_id,)).fetchone()
    return change_row(db, row)


@router.put("/changes/{change_id}")
def update_change(change_id: int, value: ChangeUpdate):
    store.ensure()
    with store.connection() as db:
        row = db.execute("SELECT * FROM changes WHERE id = ?", (change_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Change not found.")
        fields = {k: v for k, v in value.model_dump().items() if v is not None}
        if "crq" in fields:
            fields["crq"] = normal_crq(fields["crq"])
            if db.execute("SELECT 1 FROM changes WHERE crq = ? AND id != ?", (fields["crq"], change_id)).fetchone():
                raise HTTPException(409, f"{fields['crq']} is already recorded.")
        if "status" in fields:
            check_status(fields["status"])
            if fields["status"] in catalog.OPEN_STATUSES and row["status"] not in catalog.OPEN_STATUSES:
                other = db.execute(
                    "SELECT crq FROM changes WHERE project_id = ? AND env = ? AND id != ? AND status IN "
                    f"({','.join('?' * len(catalog.OPEN_STATUSES))})",
                    (row["project_id"], row["env"], change_id, *catalog.OPEN_STATUSES)).fetchone()
                if other:
                    raise HTTPException(409, f"{other['crq']} is already open for this environment.")
        if "url" in fields:
            check_url(fields["url"])
        window_ok(fields.get("window_start", row["window_start"]), fields.get("window_end", row["window_end"]))
        if fields:
            fields["updated_at"] = store.now()
            db.execute(f"UPDATE changes SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
                       (*fields.values(), change_id))
            db.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (fields["updated_at"], row["project_id"]))
        return change_row(db, db.execute("SELECT * FROM changes WHERE id = ?", (change_id,)).fetchone())


@router.get("/changes.csv")
def export_changes():
    rows = list_changes(env="", status="", q="", project_id=None)["changes"]
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["Change", "Link", "Environment", "Project code", "Project", "Use case", "Summary",
                     "Window start", "Window end", "Status", "Raised", "Notes"])
    for r in rows:
        writer.writerow([r["crq"], r["url"], catalog.ENV_LABELS.get(r["env"], r["env"]), r["project_code"],
                         r["project_name"], r["use_case"], r["summary"], r["window_start"], r["window_end"],
                         r["status"], r["raised_at"], r["notes"]])
    return Response(buffer.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="bmc-helix-changes.csv"'})


# ------------------------------------------------------------------ patterns and rules


@router.put("/use-cases/{code}")
def update_use_case(code: str, value: UseCaseUpdate):
    store.ensure()
    with store.connection() as db:
        if not db.execute("SELECT 1 FROM use_cases WHERE code = ?", (code,)).fetchone():
            raise HTTPException(404, "Use case not found.")
        known = {r["id"] for r in db.execute("SELECT id FROM rule_sets")}
        bad = [s for s in value.rule_sets if s not in known]
        if bad:
            raise HTTPException(400, f"Unknown rule set: {', '.join(bad)}")
        db.execute("UPDATE use_cases SET name=?, description=?, also_involves=?, status=?, rule_sets=?, reaches_onprem=? "
                   "WHERE code=?", (value.name, value.description, value.also_involves, value.status,
                                    json.dumps(value.rule_sets), int(value.reaches_onprem), code))
        if value.change_details is not None:
            details = value.change_details.model_dump()
            details = {k: v.strip() for k, v in details.items()}
            db.execute("UPDATE use_cases SET change_details = ? WHERE code = ?", (json.dumps(details), code))
    return {"ok": True}


@router.get("/rule-sets")
def list_rule_sets():
    store.ensure()
    with store.connection() as db:
        sets = [dict(r) for r in db.execute("SELECT * FROM rule_sets ORDER BY position")]
        for s in sets:
            s["rules"] = [dict(r) for r in db.execute("SELECT * FROM rules WHERE set_id = ? ORDER BY position", (s["id"],))]
            s["used_by"] = [r["code"] for r in db.execute("SELECT code, rule_sets FROM use_cases ORDER BY position")
                            if s["id"] in json.loads(r["rule_sets"])]
    return {"rule_sets": sets}


@router.post("/rule-sets")
def create_rule_set(value: RuleSetIn):
    store.ensure()
    with store.connection() as db:
        if db.execute("SELECT 1 FROM rule_sets WHERE id = ?", (value.id,)).fetchone():
            raise HTTPException(409, "A rule set with that id exists.")
        position = db.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM rule_sets").fetchone()[0]
        db.execute("INSERT INTO rule_sets VALUES (?,?,?,?)", (value.id, value.name, value.kind, position))
    return {"ok": True}


@router.post("/rule-sets/{set_id}/rules")
def add_rule(set_id: str, value: NewRule):
    store.ensure()
    with store.connection() as db:
        if not db.execute("SELECT 1 FROM rule_sets WHERE id = ?", (set_id,)).fetchone():
            raise HTTPException(404, "Rule set not found.")
        rule_id = value.id.strip().upper()
        if not rule_id:
            existing = [r["id"] for r in db.execute("SELECT id FROM rules WHERE set_id = ?", (set_id,))]
            prefix = existing[0].split("-")[0] if existing else set_id[:2].upper()
            numbers = [int(i.split("-")[1]) for i in existing if "-" in i and i.split("-")[1].isdigit()]
            rule_id = f"{prefix}-{(max(numbers) if numbers else 0) + 1:02d}"
        if not re.match(r"^[A-Z0-9]{1,6}-[0-9A-Z]{1,6}$", rule_id):
            raise HTTPException(400, "Rule id must look like TG-06.")
        if db.execute("SELECT 1 FROM rules WHERE id = ?", (rule_id,)).fetchone():
            raise HTTPException(409, f"Rule {rule_id} exists.")
        position = db.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM rules WHERE set_id = ?", (set_id,)).fetchone()[0]
        db.execute("INSERT INTO rules VALUES (?,?,?,?,?,?,?,0,?)",
                   (rule_id, set_id, value.text, value.type, value.checked_at, value.severity, value.example, position))
    return {"ok": True, "id": rule_id}


@router.put("/rules/{rule_id}")
def update_rule(rule_id: str, value: RuleIn):
    store.ensure()
    with store.connection() as db:
        cur = db.execute("UPDATE rules SET text=?, type=?, checked_at=?, severity=?, example=?, draft=0 WHERE id=?",
                         (value.text, value.type, value.checked_at, value.severity, value.example, rule_id))
        if cur.rowcount == 0:
            raise HTTPException(404, "Rule not found.")
    return {"ok": True}


@router.delete("/rules/{rule_id}")
def delete_rule(rule_id: str):
    store.ensure()
    with store.connection() as db:
        if db.execute("DELETE FROM rules WHERE id = ?", (rule_id,)).rowcount == 0:
            raise HTTPException(404, "Rule not found.")
    return {"ok": True}


# ------------------------------------------------------------------ connections


@router.get("/shared-links")
def shared_links(project_id: int | None = None):
    """AWS -> Shared services (SPM, SAS): the project's source (account, VPC, region) and each shared service's destination
    (account, VPC, DNS name, port, VPC endpoint service name) for every environment, read from the project and AWS
    Inventory. Without a project only the destinations are filled in."""
    from app.bmchelix import sharedlink

    store.ensure()
    project = None
    if project_id is not None:
        with store.connection() as db:
            project = load_project(db, project_id)
    return {"project": {"id": project["id"], "name": project["name"], "code": project["code"]} if project else None,
            "envs": list(catalog.ENVS), "env_labels": catalog.ENV_LABELS, "services": sharedlink.build(project)}


class PinIn(BaseModel):
    service: str
    env: str
    vpc_id: str = ""


@router.put("/shared-links/pin")
def shared_links_pin(value: PinIn):
    """Pick the VPC a shared service uses in one environment (empty: guess from names again)."""
    from app.bmchelix import sharedlink

    if value.env not in catalog.ENVS or value.service not in {d["name"] for d in sharedlink.DEFAULTS} | {"UC-2 central"}:
        raise HTTPException(404, "Unknown shared service or environment.")
    store.ensure()
    sharedlink.pin(value.service, value.env, value.vpc_id.strip())
    return {"ok": True}


@router.get("/shared-links/export")
def shared_links_export(project_id: int, env: str):
    """The connectivity sheet (.xlsx) of one environment: source and destination for each shared service the project
    picked (all of them when it picked none)."""
    from app.bmchelix import sharedlink

    store.ensure()
    if env not in catalog.ENVS:
        raise HTTPException(404, "Unknown environment.")
    with store.connection() as db:
        project = load_project(db, project_id)
    services = sharedlink.build(project)
    services = [x for x in services if x["picked"]] or services
    if not services:
        raise HTTPException(404, "No shared services to export.")
    name = re.sub(r"[^A-Za-z0-9 ._-]", "", f"{project['code']} {catalog.ENV_LABELS[env]} connectivity").strip() + ".xlsx"
    try:
        book = sharedlink.workbook(project, env, services)
    except ImportError as error:
        raise HTTPException(500, "Excel export needs the openpyxl package: in the owl folder run "
                                 "backend/.venv/bin/pip install openpyxl, then restart OWL.") from error
    except Exception as error:  # noqa: BLE001 - say what failed instead of saving an error page as a file
        raise HTTPException(500, f"Could not build the Excel file: {type(error).__name__}: {error}") from error
    return Response(book, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/uaa")
def uaa_details(project_id: int):
    """UC-10: per environment of the project, the AD group, the .sep record, its IPs (nslookup), port and protocol."""
    from app.bmchelix import uaa

    store.ensure()
    with store.connection() as db:
        project = load_project(db, project_id)
    envs = list(catalog.ENVS)  # the form is raised for every project, every environment
    return {"project": {"id": project["id"], "name": project["name"], "code": project["code"]}, "envs": envs, "env_labels": catalog.ENV_LABELS,
            "values": {e: uaa.pick(project, e, lookup=uaa.cached) for e in envs}}


@router.post("/uaa/refresh")
def uaa_refresh(project_id: int, env: str = ""):
    """Run nslookup now for the .sep record of one environment (or all of them) and remember the IPs found."""
    from app.bmchelix import uaa

    store.ensure()
    with store.connection() as db:
        project = load_project(db, project_id)
    for e in ([env] if env else catalog.ENVS):
        sep = str(((project.get("uaa") or {}).get(e) or {}).get("sep", "")).strip().rstrip(".")
        if sep:
            uaa.refresh(sep)
    return uaa_details(project_id)


@router.get("/uaa/export")
def uaa_export(project_id: int, env: str):
    """The UC-10 firewall access request form (.xlsx) of one environment, built on the spot."""
    from app.bmchelix import uaa

    store.ensure()
    if env not in catalog.ENVS:
        raise HTTPException(404, "Unknown environment.")
    with store.connection() as db:
        project = load_project(db, project_id)
    try:
        wb, _ = uaa.build(project, env)
        buf = io.BytesIO()
        wb.save(buf)
    except ImportError as error:
        raise HTTPException(500, "Excel export needs the openpyxl package: in the owl folder run "
                                 "backend/.venv/bin/pip install openpyxl, then restart OWL.") from error
    except Exception as error:  # noqa: BLE001
        raise HTTPException(500, f"Could not build the Excel file: {type(error).__name__}: {error}") from error
    name = re.sub(r"[^A-Za-z0-9 ._-]", "", f"{project['code']} {catalog.ENV_LABELS[env]} Firewall access request form").strip() + ".xlsx"
    return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/dbx")
def dbx_details(project_id: int):
    """UC-7: per environment of the project, what the Databricks connectivity sheet carries."""
    from app.bmchelix import dbx

    store.ensure()
    with store.connection() as db:
        project = load_project(db, project_id)
    envs = [e for e in catalog.ENVS if any(a["env"] == e and a["cloud"] == "aws" for a in project.get("cloud_accounts", []))]
    return {"project": {"id": project["id"], "name": project["name"], "code": project["code"]}, "envs": envs, "env_labels": catalog.ENV_LABELS,
            "values": {e: dbx.pick(project, e) for e in envs}}


@router.get("/dbx/export")
def dbx_export(project_id: int, env: str):
    """The UC-7 sheet (.xlsx) of one environment, built on the spot."""
    from app.bmchelix import dbx

    store.ensure()
    if env not in catalog.ENVS:
        raise HTTPException(404, "Unknown environment.")
    with store.connection() as db:
        project = load_project(db, project_id)
    try:
        wb, _ = dbx.build(project, env)
        buf = io.BytesIO()
        wb.save(buf)
    except ImportError as error:
        raise HTTPException(500, "Excel export needs the openpyxl package: in the owl folder run "
                                 "backend/.venv/bin/pip install openpyxl, then restart OWL.") from error
    except Exception as error:  # noqa: BLE001
        raise HTTPException(500, f"Could not build the Excel file: {type(error).__name__}: {error}") from error
    name = re.sub(r"[^A-Za-z0-9 ._-]", "", f"{project['code']} {catalog.ENV_LABELS[env]} UC-7 Databricks").strip() + ".xlsx"
    return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/eks-egress")
def eks_egress(project_id: int):
    """UC-5: per environment of the project, what the EKS egress sheet carries, for the tech assets it uses."""
    from app.bmchelix import eksegress

    store.ensure()
    with store.connection() as db:
        project = load_project(db, project_id)
    envs = [e for e in catalog.ENVS if any(a["env"] == e and a["cloud"] == "aws" for a in project.get("cloud_accounts", []))]
    return {"project": {"id": project["id"], "name": project["name"], "code": project["code"]}, "envs": envs, "env_labels": catalog.ENV_LABELS,
            "scope": project["eks_scope"], "values": {e: eksegress.pick(project, e) for e in envs}}


@router.get("/eks-egress/export")
def eks_egress_export(project_id: int, env: str):
    """The UC-5 egress sheet (.xlsx) of one environment, built on the spot."""
    from app.bmchelix import eksegress

    store.ensure()
    if env not in catalog.ENVS:
        raise HTTPException(404, "Unknown environment.")
    with store.connection() as db:
        project = load_project(db, project_id)
    try:
        wb, _ = eksegress.build(project, env)
        buf = io.BytesIO()
        wb.save(buf)
    except ImportError as error:
        raise HTTPException(500, "Excel export needs the openpyxl package: in the owl folder run "
                                 "backend/.venv/bin/pip install openpyxl, then restart OWL.") from error
    except Exception as error:  # noqa: BLE001
        raise HTTPException(500, f"Could not build the Excel file: {type(error).__name__}: {error}") from error
    name = re.sub(r"[^A-Za-z0-9 ._-]", "", f"{project['code']} {catalog.ENV_LABELS[env]} UC-5 EKS egress").strip() + ".xlsx"
    return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/ingress")
def ingress_details(project_id: int):
    """UC-2 (ingress, centralized NLB with PrivateLink): for each environment of the project, the centralized VPC
    (account, VPC) and the application VPC (account, VPC, DNS name, NLB DNS name, endpoint service id, port) as the
    UC-2 sheet shows them. A value not there yet comes back empty, with a note on why."""
    from app.bmchelix import ingress

    store.ensure()
    with store.connection() as db:
        project = load_project(db, project_id)
    envs = [e for e in catalog.ENVS if any(a["env"] == e and a["cloud"] == "aws" for a in project.get("cloud_accounts", []))]
    return {"project": {"id": project["id"], "name": project["name"], "code": project["code"]}, "envs": envs,
            "env_labels": catalog.ENV_LABELS, "values": {e: ingress.pick(project, e) for e in envs}}


@router.get("/ingress/export")
def ingress_export(project_id: int, env: str):
    """The UC-2 sheet (.xlsx) of one environment, built on the spot."""
    from app.bmchelix import ingress

    store.ensure()
    if env not in catalog.ENVS:
        raise HTTPException(404, "Unknown environment.")
    with store.connection() as db:
        project = load_project(db, project_id)
    try:
        wb, _ = ingress.build(project, env)
        buf = io.BytesIO()
        wb.save(buf)
    except ImportError as error:
        raise HTTPException(500, "Excel export needs the openpyxl package: in the owl folder run "
                                 "backend/.venv/bin/pip install openpyxl, then restart OWL.") from error
    except Exception as error:  # noqa: BLE001
        raise HTTPException(500, f"Could not build the Excel file: {type(error).__name__}: {error}") from error
    name = re.sub(r"[^A-Za-z0-9 ._-]", "", f"{project['code']} {catalog.ENV_LABELS[env]} UC-2 ingress").strip() + ".xlsx"
    return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/inventory/aws/accounts")
def aws_accounts():
    return inventory.aws_accounts()


@router.get("/inventory/aws/accounts/{account_id}/networks")
def aws_networks(account_id: str):
    return {"networks": inventory.aws_networks(account_id)}


@router.get("/inventory/onprem")
def onprem_files():
    return {"files": inventory.onprem_files(), "kinds": [{"id": k, **v} for k, v in catalog.ONPREM_KINDS.items()]}


@router.post("/inventory/onprem")
def upload_onprem(value: OnpremUpload):
    records, errors = inventory.validate_onprem(value.kind, value.content)
    if errors:
        raise HTTPException(400, {"message": "The file was not saved.", "errors": errors})
    file_id = inventory.save_onprem(value.kind, value.filename, records)
    return {"ok": True, "id": file_id, "records": len(records)}


@router.get("/settings")
def get_settings():
    return store.settings()


@router.put("/settings")
def put_settings(value: SettingsIn):
    if value.block_days < value.warn_days:
        raise HTTPException(400, "Blocking must start at or after the warning.")
    store.save_settings(value.model_dump())
    return store.settings()


# ------------------------------------------------------------------ plan


class WorkItemIn(BaseModel):
    name: str = Field(min_length=1, max_length=500)
    team: str = Field("", max_length=200)
    envs: dict[str, str] = {}


class PrerequisiteIn(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    done: bool = False


class WindowIn(BaseModel):
    start: str = Field("", max_length=40)
    end: str = Field("", max_length=40)
    change_class: str = Field("", max_length=40)


class PlanIn(BaseModel):
    work_items: list[WorkItemIn] = Field(default_factory=list, max_length=200)
    prerequisites: list[PrerequisiteIn] = Field(default_factory=list, max_length=100)
    windows: dict[str, WindowIn] = {}


def plan_view(db, project):
    use_case = use_case_row(db, project["use_case"])
    return {"work_items": work_items(db, project["id"]), "prerequisites": prerequisites(db, project["id"]),
            "windows": project["plan"].get("windows") or {}, "locked_at": project["plan"].get("locked_at"),
            "steps": json.loads(use_case["steps"]) if use_case else [], "envs": project["envs"],
            "change_classes": list(catalog.CHANGE_CLASSES)}


def save_plan_json(db, project_id, plan):
    db.execute("UPDATE projects SET plan = ?, updated_at = ? WHERE id = ?", (json.dumps(plan), store.now(), project_id))


@router.get("/projects/{project_id}/plan")
def get_plan(project_id: int):
    store.ensure()
    with store.connection() as db:
        return plan_view(db, load_project(db, project_id))


@router.put("/projects/{project_id}/plan")
def put_plan(project_id: int, value: PlanIn):
    store.ensure()
    with store.connection() as db:
        project = load_project(db, project_id)
        if project["plan"].get("locked_at"):
            raise HTTPException(409, "The plan is locked. Unlock it to change it.")
        for env, w in value.windows.items():
            if env not in catalog.ENVS:
                raise HTTPException(400, f"Unknown environment {env}.")
            window_ok(w.start, w.end)
            if w.change_class and w.change_class not in catalog.CHANGE_CLASSES:
                raise HTTPException(400, f"Change class must be one of {', '.join(catalog.CHANGE_CLASSES)}.")
        states = ("needed", "exists", "not_needed")
        db.execute("DELETE FROM work_items WHERE project_id = ?", (project_id,))
        for i, item in enumerate(value.work_items):
            envs = {e: (s if s in states else "needed") for e, s in item.envs.items() if e in catalog.ENVS}
            db.execute("INSERT INTO work_items (project_id, position, name, team, envs) VALUES (?,?,?,?,?)",
                       (project_id, i, item.name.strip(), item.team.strip(), json.dumps(envs)))
        db.execute("DELETE FROM prerequisites WHERE project_id = ?", (project_id,))
        for i, p in enumerate(value.prerequisites):
            db.execute("INSERT INTO prerequisites (project_id, position, text, done) VALUES (?,?,?,?)",
                       (project_id, i, p.text.strip(), int(p.done)))
        plan = dict(project["plan"])
        plan["windows"] = {e: w.model_dump() for e, w in value.windows.items()}
        save_plan_json(db, project_id, plan)
        return plan_view(db, load_project(db, project_id))


@router.post("/projects/{project_id}/plan/generate")
def generate_plan(project_id: int):
    """Work items from the use case's steps, needed in every environment in scope; existing items are kept."""
    store.ensure()
    with store.connection() as db:
        project = load_project(db, project_id)
        if project["plan"].get("locked_at"):
            raise HTTPException(409, "The plan is locked.")
        use_case = use_case_row(db, project["use_case"])
        if not use_case:
            raise HTTPException(400, "Choose a use case for the project first.")
        have = {w["name"] for w in work_items(db, project_id)}
        position = len(have)
        for step in json.loads(use_case["steps"]):
            if step["name"] in have:
                continue
            db.execute("INSERT INTO work_items (project_id, position, name, team, envs) VALUES (?,?,?,?,?)",
                       (project_id, position, step["name"], step.get("team", ""), json.dumps({e: "needed" for e in project["envs"]})))
            position += 1
        return plan_view(db, project)


@router.post("/projects/{project_id}/plan/lock")
def lock_plan(project_id: int):
    store.ensure()
    with store.connection() as db:
        project = load_project(db, project_id)
        plan = dict(project["plan"], locked_at=store.now())
        save_plan_json(db, project_id, plan)
        return plan_view(db, load_project(db, project_id))


@router.post("/projects/{project_id}/plan/unlock")
def unlock_plan(project_id: int):
    store.ensure()
    with store.connection() as db:
        project = load_project(db, project_id)
        if db.execute("SELECT 1 FROM changes WHERE project_id = ? AND status != 'cancelled'", (project_id,)).fetchone():
            raise HTTPException(409, "A change is already recorded for this project; the plan stays locked.")
        plan = dict(project["plan"])
        plan.pop("locked_at", None)
        save_plan_json(db, project_id, plan)
        return plan_view(db, load_project(db, project_id))


# ------------------------------------------------------------------ discovery


class TargetIn(BaseModel):
    kind: str
    host: str = Field(min_length=1, max_length=253)
    port: int | None = Field(None, ge=1, le=65535)
    label: str = Field("", max_length=200)


class TargetsIn(BaseModel):
    targets: list[TargetIn] = Field(default_factory=list, max_length=discovery.MAX_TARGETS)


class ExpectedIn(BaseModel):
    reason: str = Field("", max_length=500)


def env_param(project, env):
    if env not in project["envs"]:
        raise HTTPException(400, f"{env} is not in this project's scope.")
    return env


def discovery_view(db, project_id, env):
    targets = [dict(r) for r in db.execute("SELECT id, kind, host, port, label FROM discovery_targets WHERE project_id = ? AND env = ? ORDER BY id",
                                           (project_id, env))]
    results = [dict(r) for r in db.execute("SELECT * FROM discovery_results WHERE project_id = ? AND env = ? ORDER BY id",
                                           (project_id, env))]
    return {"env": env, "targets": targets, "results": results, "ran_at": results[0]["ran_at"] if results else None}


@router.get("/projects/{project_id}/discovery")
def get_discovery(project_id: int, env: str):
    store.ensure()
    with store.connection() as db:
        env_param(load_project(db, project_id), env)
        return discovery_view(db, project_id, env)


@router.put("/projects/{project_id}/discovery/targets")
def put_targets(project_id: int, env: str, value: TargetsIn):
    store.ensure()
    for t in value.targets:
        if t.kind not in discovery.KINDS:
            raise HTTPException(400, f"Check type must be one of {', '.join(discovery.KINDS)}.")
        if not discovery.valid_host(t.host):
            raise HTTPException(400, f"'{t.host}' is not a valid host name or IP address.")
        if t.kind == "tcp" and not t.port:
            raise HTTPException(400, f"{t.host}: a port check needs a port.")
    with store.connection() as db:
        env_param(load_project(db, project_id), env)
        db.execute("DELETE FROM discovery_targets WHERE project_id = ? AND env = ?", (project_id, env))
        for t in value.targets:
            db.execute("INSERT INTO discovery_targets (project_id, env, kind, host, port, label) VALUES (?,?,?,?,?,?)",
                       (project_id, env, t.kind, t.host.strip(), t.port if t.kind == "tcp" else None, t.label.strip()))
        return discovery_view(db, project_id, env)


@router.post("/projects/{project_id}/discovery/run")
def run_discovery(project_id: int, env: str):
    store.ensure()
    with store.connection() as db:
        project = load_project(db, project_id)
        env_param(project, env)
        targets = [dict(r) for r in db.execute("SELECT kind, host, port FROM discovery_targets WHERE project_id = ? AND env = ?",
                                               (project_id, env))]
        previous = {r["name"]: r["expected_reason"] for r in db.execute(
            "SELECT name, expected_reason FROM discovery_results WHERE project_id = ? AND env = ?", (project_id, env))}
    results = discovery.run(project, env, targets)  # outside the transaction: checks take seconds
    stamp = store.now()
    with store.connection() as db:
        db.execute("DELETE FROM discovery_results WHERE project_id = ? AND env = ?", (project_id, env))
        for r in results:
            keep = previous.get(r["name"], "") if r["status"] == "fail" else ""
            db.execute("INSERT INTO discovery_results (project_id, env, kind, name, status, observed, command, output, ran_at, expected_reason) "
                       "VALUES (?,?,?,?,?,?,?,?,?,?)", (project_id, env, r["kind"], r["name"], r["status"], r["observed"],
                                                       r["command"], r["output"], stamp, keep))
        return discovery_view(db, project_id, env)


@router.put("/discovery/results/{result_id}")
def mark_expected(result_id: int, value: ExpectedIn):
    store.ensure()
    reason = value.reason.strip()
    if reason and len(reason) < 5:
        raise HTTPException(400, "Give a short reason (5+ characters).")
    with store.connection() as db:
        if db.execute("UPDATE discovery_results SET expected_reason = ? WHERE id = ?", (reason, result_id)).rowcount == 0:
            raise HTTPException(404, "Result not found.")
    return {"ok": True}


# ------------------------------------------------------------------ Excel


def build_values(db, project, env, excel_file=None):
    settings = store.settings()
    use_case = use_case_row(db, project["use_case"])
    return context.context(project, env, project["plan"], use_case, settings, work_items(db, project["id"]), excel_file), use_case, settings


@router.post("/projects/{project_id}/excel")
def make_excel(project_id: int, env: str):
    store.ensure()
    with store.connection() as db:
        project = load_project(db, project_id)
        env_param(project, env)
        use_case = use_case_row(db, project["use_case"])
        items = work_items(db, project_id)
    try:
        return excel.generate(project, env, project["plan"], use_case, store.settings(), items)
    except excel.ExcelError as error:
        raise HTTPException(400, str(error))


@router.get("/projects/{project_id}/excel")
def list_excel(project_id: int, env: str = ""):
    store.ensure()
    return {"files": excel.files(project_id, env or None)}


@router.get("/excel/{file_id}/download")
def download_excel(file_id: int):
    store.ensure()
    with store.connection() as db:
        row = db.execute("SELECT filename, path FROM excel_files WHERE id = ?", (file_id,)).fetchone()
    if row is None or not Path(row["path"]).exists():
        raise HTTPException(404, "File not found.")
    return FileResponse(row["path"], filename=row["filename"],
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


class TemplateIn(BaseModel):
    filename: str = Field(min_length=1, max_length=300)
    content_base64: str = Field(max_length=8 * 1024 * 1024)


@router.post("/use-cases/{code}/template")
def upload_template(code: str, value: TemplateIn):
    store.ensure()
    with store.connection() as db:
        if not db.execute("SELECT 1 FROM use_cases WHERE code = ?", (code,)).fetchone():
            raise HTTPException(404, "Use case not found.")
    try:
        data = base64.b64decode(value.content_base64, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(400, "The file could not be read.")
    try:
        excel.save_template(code, data)
    except excel.ExcelError as error:
        raise HTTPException(400, str(error))
    with store.connection() as db:
        db.execute("UPDATE use_cases SET excel_template = ? WHERE code = ?", (value.filename, code))
    return {"ok": True}


@router.delete("/use-cases/{code}/template")
def delete_template(code: str):
    store.ensure()
    with store.connection() as db:
        db.execute("UPDATE use_cases SET excel_template = '' WHERE code = ?", (code,))
    return {"ok": True}


@router.get("/use-cases/{code}/template")
def download_template(code: str):
    store.ensure()
    path = excel.template_path(code)
    with store.connection() as db:
        row = db.execute("SELECT excel_template FROM use_cases WHERE code = ?", (code,)).fetchone()
    if row is None or not row["excel_template"] or not path.exists():
        raise HTTPException(404, "No template for this use case.")
    return FileResponse(path, filename=row["excel_template"])


class UseCaseExtras(BaseModel):
    steps: list[WorkItemIn] = Field(default_factory=list, max_length=100)
    excel_map: dict[str, str] = {}


@router.put("/use-cases/{code}/extras")
def update_use_case_extras(code: str, value: UseCaseExtras):
    """A use case's steps (they become work items) and its Excel cell map."""
    store.ensure()
    try:
        excel.check_map(value.excel_map)
    except excel.ExcelError as error:
        raise HTTPException(400, str(error))
    with store.connection() as db:
        cur = db.execute("UPDATE use_cases SET steps = ?, excel_map = ? WHERE code = ?",
                         (json.dumps([{"name": s.name.strip(), "team": s.team.strip()} for s in value.steps]),
                          json.dumps(value.excel_map), code))
        if cur.rowcount == 0:
            raise HTTPException(404, "Use case not found.")
    return {"ok": True}


@router.get("/placeholders")
def placeholders():
    return {"placeholders": context.PLACEHOLDERS}


@router.get("/projects/{project_id}/values")
def project_values(project_id: int, env: str):
    """What every placeholder holds for this environment, to check maps before running anything."""
    store.ensure()
    with store.connection() as db:
        project = load_project(db, project_id)
        env_param(project, env)
        values, _, _ = build_values(db, project, env)
    return {"values": values}


# ------------------------------------------------------------------ Smart IT automation


class SmartitSettingsIn(BaseModel):
    smartit_create_url: str = Field(pattern=r"^https?://", max_length=1000)
    browser_channel: str = Field(pattern="^(chrome|msedge|chromium)$")
    crq_wait_minutes: int = Field(ge=1, le=120)
    smartit_date_format: str = Field(min_length=2, max_length=60)
    field_map: list[dict]


@router.put("/settings/smartit")
def put_smartit_settings(value: SmartitSettingsIn):
    try:
        smartit.check_field_map(value.field_map)
        datetime(2026, 12, 9, 10, 0).strftime(value.smartit_date_format)
    except ValueError as error:
        raise HTTPException(400, str(error))
    store.save_settings(value.model_dump())
    return store.settings()


@router.post("/settings/smartit/reset-field-map")
def reset_field_map():
    store.save_settings({"field_map": catalog.DEFAULT_FIELD_MAP})
    return store.settings()


@router.get("/smartit/status")
def smartit_status():
    store.ensure()
    job = smartit.active_job()
    return {"playwright": smartit.playwright_ready(), "active": job}


@router.post("/projects/{project_id}/smartit")
def start_smartit(project_id: int, env: str, force: bool = False):
    """Open Smart IT in Chrome and fill this environment's change. The engineer reviews and saves."""
    store.ensure()
    settings = store.settings()
    with store.connection() as db:
        project = load_project(db, project_id)
        env_param(project, env)
        envs, _, use_case = evaluate(db, project, settings)
        fails = [c for c in envs[env]["checks"] if c["status"] == "fail"]
        hard = [c for c in fails if c["id"] in ("E-DUP",)]
        if hard or (fails and not force):
            raise HTTPException(409, "Readiness checks fail: " + "; ".join(c["name"] for c in fails)
                                + ("" if hard else ". Fix them, or start anyway (force)."))
        items = work_items(db, project_id)
    fields = settings.get("field_map") or catalog.DEFAULT_FIELD_MAP
    excel_file = None
    if any("{excel_path}" in str(f.get("value", "")) or "{excel_filename}" in str(f.get("value", "")) for f in fields):
        try:
            excel_file = excel.generate(project, env, project["plan"], use_case, settings, items)
        except excel.ExcelError as error:
            raise HTTPException(400, f"Excel: {error}")
    values = context.context(project, env, project["plan"], use_case, settings, items, excel_file)
    try:
        job_id = smartit.start(project, env, values, settings)
    except ValueError as error:
        raise HTTPException(409, str(error))
    return smartit_job(job_id)


@router.get("/smartit/jobs/{job_id}")
def smartit_job(job_id: int):
    store.ensure()
    row, status = smartit.get(job_id)
    if row is None:
        raise HTTPException(404, "Job not found.")
    record_error = ""
    if row["phase"] == "done" and row["crq"] and not row["change_id"]:
        with store.connection() as db:
            sha = ""
            excel_row = db.execute("SELECT sha256 FROM excel_files WHERE project_id = ? AND env = ? ORDER BY id DESC LIMIT 1",
                                   (row["project_id"], row["env"])).fetchone()
            if excel_row:
                sha = excel_row["sha256"]
            try:
                change = insert_change(db, ChangeIn(project_id=row["project_id"], env=row["env"], crq=row["crq"],
                                                    url=status.get("url", "") if str(status.get("url", "")).startswith("http") else "",
                                                    status="pending_approval", notes="Raised with BMC Helix's Smart IT automation."),
                                       excel_sha=sha)
                db.execute("UPDATE smartit_jobs SET change_id = ? WHERE id = ?", (change["id"], job_id))
                row["change_id"] = change["id"]
            except HTTPException as error:
                record_error = str(error.detail)
    return {"job": row, "status": status, "record_error": record_error}


@router.post("/smartit/jobs/{job_id}/stop")
def stop_smartit(job_id: int):
    store.ensure()
    if not smartit.stop(job_id):
        raise HTTPException(404, "Job not found.")
    return smartit_job(job_id)


@router.get("/smartit/jobs/{job_id}/screenshots/{name}")
def smartit_screenshot(job_id: int, name: str):
    store.ensure()
    row, _ = smartit.get(job_id)
    path = smartit.screenshot_path(row, name) if row else None
    if path is None:
        raise HTTPException(404, "Screenshot not found.")
    return FileResponse(path, media_type="image/png")
