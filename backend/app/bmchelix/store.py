"""BMC Helix's own SQLite database: projects, cloud accounts, changes, use cases, rules, uploads."""

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from app.bmchelix import catalog

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY,
    code TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    program_name TEXT NOT NULL DEFAULT '',
    product_name TEXT NOT NULL DEFAULT '',
    product_type TEXT NOT NULL DEFAULT '',
    product_id TEXT NOT NULL DEFAULT '',
    product_uuid TEXT NOT NULL DEFAULT '',
    use_case TEXT NOT NULL DEFAULT '',
    reference TEXT NOT NULL DEFAULT '',
    change_owner TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    justification TEXT NOT NULL DEFAULT '',
    envs TEXT NOT NULL DEFAULT '[]',
    clouds TEXT NOT NULL DEFAULT '[]',
    zones TEXT NOT NULL DEFAULT '[]',
    shared_services TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tech_assets (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    asset_id TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    owner TEXT NOT NULL DEFAULT '',
    uuid TEXT NOT NULL DEFAULT '',
    tat TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS deployable_assets (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    tech_asset TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    uuid TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS cloud_accounts (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    env TEXT NOT NULL,
    cloud TEXT NOT NULL,
    account_id TEXT NOT NULL DEFAULT '',
    account_name TEXT NOT NULL DEFAULT '',
    region TEXT NOT NULL DEFAULT '',
    network_id TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'manual',
    UNIQUE (project_id, env, cloud)
);
CREATE TABLE IF NOT EXISTS changes (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    env TEXT NOT NULL,
    crq TEXT NOT NULL,
    url TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    window_start TEXT NOT NULL DEFAULT '',
    window_end TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    inventory_snapshot TEXT NOT NULL DEFAULT '',
    raised_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS changes_project_env ON changes (project_id, env);
CREATE UNIQUE INDEX IF NOT EXISTS changes_crq ON changes (crq);
CREATE TABLE IF NOT EXISTS use_cases (
    code TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    also_involves TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'draft',
    rule_sets TEXT NOT NULL DEFAULT '[]',
    reaches_onprem INTEGER NOT NULL DEFAULT 0,
    position INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS rule_sets (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    position INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS rules (
    id TEXT PRIMARY KEY,
    set_id TEXT NOT NULL REFERENCES rule_sets (id) ON DELETE CASCADE,
    text TEXT NOT NULL,
    type TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    severity TEXT NOT NULL,
    example TEXT NOT NULL DEFAULT '',
    draft INTEGER NOT NULL DEFAULT 0,
    position INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS onprem_files (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    filename TEXT NOT NULL,
    uploaded_at TEXT NOT NULL,
    records INTEGER NOT NULL,
    content TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS work_items (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    name TEXT NOT NULL,
    team TEXT NOT NULL DEFAULT '',
    envs TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS prerequisites (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    text TEXT NOT NULL,
    done INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS discovery_targets (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    env TEXT NOT NULL,
    kind TEXT NOT NULL,
    host TEXT NOT NULL,
    port INTEGER,
    label TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS discovery_results (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    env TEXT NOT NULL,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    status TEXT NOT NULL,
    observed TEXT NOT NULL DEFAULT '',
    command TEXT NOT NULL DEFAULT '',
    output TEXT NOT NULL DEFAULT '',
    ran_at TEXT NOT NULL,
    expected_reason TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS excel_files (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    env TEXT NOT NULL,
    version INTEGER NOT NULL,
    filename TEXT NOT NULL,
    path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    template TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS smartit_jobs (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    env TEXT NOT NULL,
    folder TEXT NOT NULL,
    pid INTEGER,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    phase TEXT NOT NULL DEFAULT 'starting',
    crq TEXT NOT NULL DEFAULT '',
    change_id INTEGER,
    message TEXT NOT NULL DEFAULT ''
);
"""

# Columns added after the first release: (table, column, declaration).
COLUMNS = (
    ("use_cases", "steps", "TEXT NOT NULL DEFAULT '[]'"),
    ("use_cases", "excel_template", "TEXT NOT NULL DEFAULT ''"),
    ("use_cases", "excel_map", "TEXT NOT NULL DEFAULT '{}'"),
    ("use_cases", "change_details", "TEXT NOT NULL DEFAULT '{}'"),
    ("projects", "plan", "TEXT NOT NULL DEFAULT '{}'"),
    ("projects", "onprem_services", "TEXT NOT NULL DEFAULT '[]'"),
    ("projects", "ingress", "TEXT"),  # on-prem scope per direction: {"services": [...], "zones": [{"site", "zone"}]}; NULL = saved before the two lists
    ("projects", "egress", "TEXT"),
    ("projects", "jira_feature", "TEXT NOT NULL DEFAULT ''"),
    ("deployable_assets", "port", "TEXT NOT NULL DEFAULT '443'"),  # Mastercard endpoint port the dauuid reaches
    ("deployable_assets", "flags", "TEXT NOT NULL DEFAULT ''"),  # vpcEndpoints, s3GatewayEndpoint, dynamoDbGatewayEndpoint (true/false)
    ("deployable_assets", "services", "TEXT NOT NULL DEFAULT ''"),  # extra Mastercard services the dauuid reaches, with their ports: {"AKMS": "9000"}
    ("projects", "dbx", "TEXT NOT NULL DEFAULT '{}'"),  # UC-7 per environment: {"dev": {"url": "...", "service": "..."}}
    ("projects", "uaa", "TEXT NOT NULL DEFAULT '{}'"),  # UC-10 per environment: {"dev": {"ad_group": "...", "sep": "..."}}
    ("projects", "eks_scope", "TEXT NOT NULL DEFAULT '{}'"),  # which tech assets the EKS egress sheet covers
)


def data_folder():
    """Files BMC Helix writes (Excel, templates, Smart IT jobs, browser profile), beside its database."""
    folder = database_path().with_name("bmc-helix")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def database_path():
    default = Path(__file__).resolve().parents[2] / "data" / "bmc-helix.db"
    return Path(os.environ.get("OWL_BMC_HELIX_DB_PATH") or default)


def now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@contextmanager
def connection():
    conn = sqlite3.connect(database_path(), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        with conn:
            yield conn
    finally:
        conn.close()


_ready: set[str] = set()


def ensure():
    """Create the database and seed the catalog the first time (per database path)."""
    path = database_path()
    if str(path) in _ready and path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with connection() as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)
        added = set()
        for table, column, declaration in COLUMNS:
            if column not in {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")
                added.add((table, column))
        if ("use_cases", "steps") in added:  # a database from before steps existed: give it the starting steps
            for code, steps in catalog.STEPS.items():
                db.execute("UPDATE use_cases SET steps = ? WHERE code = ?",
                           (json.dumps([{"name": n, "team": t} for n, t in steps]), code))
        if not db.execute("SELECT 1 FROM use_cases LIMIT 1").fetchone():
            for i, (code, platform, name, desc, also, status, sets, onprem) in enumerate(catalog.USE_CASES):
                db.execute(
                    "INSERT INTO use_cases (code, platform, name, description, also_involves, status, rule_sets, "
                    "reaches_onprem, position) VALUES (?,?,?,?,?,?,?,?,?)",
                    (code, platform, name, desc, also, status, json.dumps(sets), int(onprem), i),
                )
            for code, steps in catalog.STEPS.items():
                db.execute("UPDATE use_cases SET steps = ? WHERE code = ?",
                           (json.dumps([{"name": n, "team": t} for n, t in steps]), code))
        have = {r["code"] for r in db.execute("SELECT code FROM use_cases")}
        for i, (code, platform, name, desc, also, status, sets, onprem) in enumerate(catalog.USE_CASES):
            if code in have and code == "UC-10":  # renamed after it was first added
                db.execute("UPDATE use_cases SET name = ?, description = ? WHERE code = ?", (name, desc, code))
            if code not in have:  # a use case added after this database was made
                steps = catalog.STEPS.get(code, [])
                db.execute("INSERT INTO use_cases (code, platform, name, description, also_involves, status, rule_sets, reaches_onprem, position, steps) "
                           "VALUES (?,?,?,?,?,?,?,?,?,?)", (code, platform, name, desc, also, status, json.dumps(sets), int(onprem),
                                                            db.execute("SELECT COALESCE(MAX(position), 0) + 1 FROM use_cases").fetchone()[0],
                                                            json.dumps([{"name": n, "team": t} for n, t in steps])))
        if not db.execute("SELECT 1 FROM rule_sets LIMIT 1").fetchone():
            for i, (set_id, name, kind, rules) in enumerate(catalog.RULE_SETS):
                db.execute("INSERT INTO rule_sets VALUES (?,?,?,?)", (set_id, name, kind, i))
                for j, (rid, text, type_, at, sev, example) in enumerate(rules):
                    db.execute(
                        "INSERT INTO rules VALUES (?,?,?,?,?,?,?,1,?)",
                        (rid, set_id, text, type_, at, sev, example, j),
                    )
        for key, value in catalog.DEFAULT_SETTINGS.items():
            db.execute("INSERT OR IGNORE INTO settings VALUES (?,?)", (key, json.dumps(value)))
    _ready.add(str(path))


def settings():
    ensure()
    with connection() as db:
        return {r["key"]: json.loads(r["value"]) for r in db.execute("SELECT key, value FROM settings")}


def save_settings(values: dict):
    ensure()
    with connection() as db:
        for key, value in values.items():
            db.execute("INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       (key, json.dumps(value)))


def size_bytes():
    path = database_path()
    return sum(p.stat().st_size for p in (path, path.with_name(path.name + "-wal")) if p.exists())
