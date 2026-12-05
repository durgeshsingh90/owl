"""On-prem Inventory's database (data/onprem-inventory.db) and JSON copies (data/onprem-inventory/)."""

import hashlib
import json
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from app.onprem import diff

SCHEMA = """
CREATE TABLE IF NOT EXISTS services (
    id INTEGER PRIMARY KEY,
    slug TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    site TEXT NOT NULL DEFAULT '',
    zone TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS versions (
    id INTEGER PRIMARY KEY,
    service_id INTEGER NOT NULL REFERENCES services (id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    filename TEXT NOT NULL,
    copy_path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    content TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    added INTEGER NOT NULL DEFAULT 0,
    removed INTEGER NOT NULL DEFAULT 0,
    changed INTEGER NOT NULL DEFAULT 0,
    uploaded_at TEXT NOT NULL,
    UNIQUE (service_id, version)
);
CREATE TABLE IF NOT EXISTS version_changes (
    version_id INTEGER NOT NULL REFERENCES versions (id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    path TEXT NOT NULL,
    old TEXT,
    new TEXT
);
CREATE INDEX IF NOT EXISTS version_changes_version ON version_changes (version_id);
"""

MAX_BYTES = 5 * 1024 * 1024

# Where a service lives when its first file is uploaded; change it on the service's page.
# A service can span several zones of one site: zone holds them comma-separated ("EZ1,EZ2,EZ3").
KNOWN_LOCATIONS = {"das": ("us_traditional", "DMZ-4"), "akms": ("us_traditional", "DMZ-4"),
                   "apigw": ("us_central", "EZ1,EZ2,EZ3"), "heracles": ("us_traditional", "DMZ-1"),
                   "dcaas360": ("us_traditional", "DMZ-1")}
# Names with no (ABC) suffix that have a short id.
NAME_SLUGS = {"heracles web authentication": "heracles", "axo manager": "axon-manager", "axon manager": "axon-manager"}


def zones():
    from app.bmchelix import catalog

    return catalog.ZONES


def zone_list(zone):
    return [z.strip() for z in str(zone or "").split(",") if z.strip()]


def location_label(site, zone):
    z = zones().get(site)
    return f"{z['label']} › {' / '.join(zone_list(zone))}" if z and zone_list(zone) else ""


def check_location(site, zone):
    if not site and not zone_list(zone):
        return
    if site not in zones() or not zone_list(zone):
        raise ValueError(f"Unknown on-prem location {site} / {zone}.")
    for z in zone_list(zone):
        if z not in zones()[site]["zones"]:
            raise ValueError(f"Unknown on-prem location {site} / {z}.")


def normal_zone(site, zone):
    """Zones in catalog order, comma-separated."""
    wanted = set(zone_list(zone))
    return ",".join(z for z in zones().get(site, {}).get("zones", []) if z in wanted)


def database_path():
    default = Path(__file__).resolve().parents[2] / "data" / "onprem-inventory.db"
    return Path(os.environ.get("OWL_ONPREM_DB_PATH") or default)


def copies_folder():
    folder = database_path().with_name("onprem-inventory")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@contextmanager
def connection():
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        with conn:
            conn.executescript(SCHEMA)
            columns = {r["name"] for r in conn.execute("PRAGMA table_info(services)")}
            for column in ("site", "zone"):
                if column not in columns:
                    conn.execute(f"ALTER TABLE services ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
            yield conn
    finally:
        conn.close()


def slugify(name):
    """DCaaS Attestation Service (DAS) -> das; otherwise a lower-case slug of the name."""
    if name.strip().lower() in NAME_SLUGS:
        return NAME_SLUGS[name.strip().lower()]
    m = re.search(r"\(([A-Za-z0-9]{2,12})\)\s*$", name.strip())
    base = m.group(1) if m else name
    return re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-")[:40] or "service"


def parse(raw: bytes):
    if len(raw) > MAX_BYTES:
        raise ValueError("The file is larger than 5 MB.")
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as error:
        raise ValueError(f"Not valid JSON: {error}") from error
    if not isinstance(data, dict):
        raise ValueError("The file must be a JSON object (with an \"application\" name and \"environments\").")
    name = str(data.get("application") or "").strip()
    if not name:
        raise ValueError("The file has no \"application\" name.")
    if not isinstance(data.get("environments"), dict) or not data["environments"]:
        raise ValueError("The file has no \"environments\" object.")
    return data, name


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"))


def latest(db, service_id):
    row = db.execute("SELECT * FROM versions WHERE service_id = ? ORDER BY version DESC LIMIT 1", (service_id,)).fetchone()
    return dict(row) if row else None


def preview(raw: bytes, slug=None):
    """What saving this file would do, without saving it."""
    data, name = parse(raw)
    slug = slug or slugify(name)
    with connection() as db:
        service = db.execute("SELECT * FROM services WHERE slug = ?", (slug,)).fetchone()
        current = latest(db, service["id"]) if service else None
    sha = hashlib.sha256(canonical(data).encode()).hexdigest()
    if current is None:
        changes = diff.compare({}, data)
        status = "new"
    elif current["sha256"] == sha:
        changes, status = [], "identical"
    else:
        changes = diff.compare(json.loads(current["content"]), data)
        status = "changed"
    return {"slug": slug, "name": name, "status": status, "sha256": sha, "changes": changes,
            "counts": diff.counts(changes), "current_version": current["version"] if current else 0,
            "environments": sorted(data["environments"])}


def save(raw: bytes, filename, note="", slug=None):
    info = preview(raw, slug)
    if info["status"] == "identical":
        return {**info, "saved": False}
    data, _ = parse(raw)
    stamp = now()
    with connection() as db:
        service = db.execute("SELECT * FROM services WHERE slug = ?", (info["slug"],)).fetchone()
        if service is None:
            site, zone = KNOWN_LOCATIONS.get(info["slug"], ("", ""))
            service_id = db.execute("INSERT INTO services (slug, name, site, zone, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                                    (info["slug"], info["name"], site, zone, stamp, stamp)).lastrowid
        else:
            service_id = service["id"]
            db.execute("UPDATE services SET name = ?, updated_at = ? WHERE id = ?", (info["name"], stamp, service_id))
        version = info["current_version"] + 1
        folder = copies_folder() / info["slug"]
        folder.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(filename).name)[:80] or "upload.json"
        copy = folder / f"v{version:04d}_{stamp.replace(':', '').replace('-', '')}_{safe}"
        if not copy.name.endswith(".json"):
            copy = copy.with_name(copy.name + ".json")
        copy.write_bytes(raw)  # the file exactly as uploaded
        c = info["counts"]
        version_id = db.execute(
            "INSERT INTO versions (service_id, version, filename, copy_path, sha256, content, note, added, removed, changed, uploaded_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (service_id, version, Path(filename).name, str(copy), info["sha256"], json.dumps(data), note.strip(),
             c["added"], c["removed"], c["changed"], stamp)).lastrowid
        db.executemany("INSERT INTO version_changes (version_id, kind, path, old, new) VALUES (?,?,?,?,?)",
                       [(version_id, ch["kind"], ch["path"], ch.get("old"), ch.get("new")) for ch in info["changes"]])
    return {**info, "saved": True, "version": version}



MAX_FILES = 50


def preview_many(files):
    """Preview several files at once: [(filename, raw, slug|None)] -> one entry per file, in order.
    A file that can't be read, or a second file for the same service, gets an error instead."""
    if not files:
        raise ValueError("Choose at least one JSON file.")
    if len(files) > MAX_FILES:
        raise ValueError(f"Upload at most {MAX_FILES} files at once.")
    out, seen = [], {}
    for filename, raw, slug in files:
        try:
            item = {"filename": filename, "ok": True, **preview(raw, slug)}
            item.pop("sha256", None)
        except ValueError as error:
            out.append({"filename": filename, "ok": False, "error": str(error)})
            continue
        if item["slug"] in seen:
            item = {"filename": filename, "ok": False, "slug": item["slug"], "name": item["name"],
                    "error": f"Same service ({item['slug']}) as {seen[item['slug']]}; upload one file per service."}
        else:
            seen[item["slug"]] = filename
        out.append(item)
    return out


def save_many(files, note=""):
    """Save several files. Every file is checked first; if any can't be saved, nothing is saved."""
    checked = preview_many(files)
    bad = [f"{c['filename']}: {c['error']}" for c in checked if not c["ok"]]
    if bad:
        raise ValueError("Nothing was saved. " + " | ".join(bad))
    return [save(raw, filename, note, slug) | {"filename": filename} for filename, raw, slug in files]

def services():
    with connection() as db:
        rows = db.execute(
            "SELECT s.*, v.version, v.uploaded_at, v.content, (SELECT COUNT(*) FROM versions WHERE service_id = s.id) AS versions "
            "FROM services s LEFT JOIN versions v ON v.service_id = s.id AND v.version = "
            "(SELECT MAX(version) FROM versions WHERE service_id = s.id) ORDER BY s.name").fetchall()
    out = []
    for r in rows:
        content = json.loads(r["content"]) if r["content"] else {}
        out.append({"slug": r["slug"], "name": r["name"], "site": r["site"], "zone": r["zone"], "zones": zone_list(r["zone"]),
                    "location": location_label(r["site"], r["zone"]), "version": r["version"], "uploaded_at": r["uploaded_at"],
                    "versions": r["versions"], "environments": sorted((content.get("environments") or {}).keys()),
                    "source_file": content.get("source_file", "")})
    return out


def service(slug):
    with connection() as db:
        s = db.execute("SELECT * FROM services WHERE slug = ?", (slug,)).fetchone()
        if s is None:
            return None
        current = latest(db, s["id"])
        versions = [dict(r) for r in db.execute(
            "SELECT id, version, filename, sha256, note, added, removed, changed, uploaded_at FROM versions "
            "WHERE service_id = ? ORDER BY version DESC", (s["id"],))]
    return {"slug": s["slug"], "name": s["name"], "site": s["site"], "zone": s["zone"], "zones": zone_list(s["zone"]),
            "location": location_label(s["site"], s["zone"]), "data": json.loads(current["content"]) if current else {},
            "version": current["version"] if current else 0, "uploaded_at": current["uploaded_at"] if current else None,
            "versions": versions}


def version_detail(slug, version):
    with connection() as db:
        row = db.execute("SELECT v.* FROM versions v JOIN services s ON s.id = v.service_id WHERE s.slug = ? AND v.version = ?",
                         (slug, version)).fetchone()
        if row is None:
            return None
        changes = [dict(r) for r in db.execute("SELECT kind, path, old, new FROM version_changes WHERE version_id = ? ORDER BY rowid",
                                               (row["id"],))]
    out = dict(row)
    out.pop("content")
    out["changes"] = changes
    return out



def history(slug):
    """Every version of a service, newest first, each with its upload date and what it changed."""
    with connection() as db:
        s = db.execute("SELECT id FROM services WHERE slug = ?", (slug,)).fetchone()
        if s is None:
            return None
        rows = [dict(r) for r in db.execute(
            "SELECT id, version, filename, note, added, removed, changed, uploaded_at FROM versions WHERE service_id = ? "
            "ORDER BY version DESC", (s["id"],))]
        for r in rows:
            r["changes"] = [dict(c) for c in db.execute(
                "SELECT kind, path, old, new FROM version_changes WHERE version_id = ? ORDER BY rowid", (r.pop("id"),))]
    return rows


def recent(limit=30):
    """The latest uploads across all services, newest first."""
    with connection() as db:
        return [dict(r) for r in db.execute(
            "SELECT s.slug, s.name, v.version, v.filename, v.note, v.added, v.removed, v.changed, v.uploaded_at "
            "FROM versions v JOIN services s ON s.id = v.service_id ORDER BY v.uploaded_at DESC, v.id DESC LIMIT ?", (limit,))]

def copy_path(slug, version):
    with connection() as db:
        row = db.execute("SELECT v.copy_path, v.filename FROM versions v JOIN services s ON s.id = v.service_id "
                         "WHERE s.slug = ? AND v.version = ?", (slug, version)).fetchone()
    if row is None or not Path(row["copy_path"]).exists():
        return None, None
    return Path(row["copy_path"]), row["filename"]


def set_location(slug, site, zone):
    check_location(site, zone)
    with connection() as db:
        return db.execute("UPDATE services SET site = ?, zone = ?, updated_at = ? WHERE slug = ?",
                          (site, normal_zone(site, zone) if site else "", now(), slug)).rowcount > 0


def delete_service(slug):
    with connection() as db:
        return db.execute("DELETE FROM services WHERE slug = ?", (slug,)).rowcount > 0


def env_values(slug, env):
    """Every value the current version holds for one environment, as path → value.

    Besides environments.<env>, any top-level section keyed by environment counts: firewall_targets.mtf,
    dns_entries.mtf_ksc (env_site keys), and any added later. A key that is itself an environment
    (stage_int) belongs to that environment, not to stage.
    """
    current = service(slug)
    if not current or not current["version"]:
        return None
    data = current["data"]
    environments = data.get("environments") or {}
    out = {}
    env_data = environments.get(env)
    if env_data is not None:
        for path, value in diff.flatten(env_data, ""):
            out.setdefault(path, []).append(value)
    for section, value in data.items():
        if section in ("application", "source_file", "environments") or not isinstance(value, dict):
            continue
        for key, inner in value.items():
            if key == env or (key.startswith(env + "_") and key not in environments):
                for path, v in diff.flatten(inner, f"{section}.{key}" if key != env else section):
                    out.setdefault(path, []).append(v)
    return {k: v if k.endswith("[]") else v[0] for k, v in out.items()}


def size_bytes():
    path = database_path()
    total = sum(p.stat().st_size for p in (path, path.with_name(path.name + "-wal")) if p.exists())
    folder = path.with_name("onprem-inventory")
    if folder.is_dir():
        total += sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())
    return total
