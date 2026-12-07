"""Shared Services' database (data/onprem-inventory.db) and JSON copies (data/onprem-inventory/).

The app started as On-prem Inventory; it now keeps every shared service, on-prem or in AWS. A service's
platform says which: on-prem ones live in a site's zones, AWS ones in an account and region. The file
and table names stay as they were, so nothing already uploaded moves."""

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
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY,
    service_id INTEGER NOT NULL REFERENCES services (id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    uploaded_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS documents_service ON documents (service_id);
"""

MAX_PDF_BYTES = 50 * 1024 * 1024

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
            for column in ("site", "zone", "account", "region", "places"):
                if column not in columns:
                    conn.execute(f"ALTER TABLE services ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
            if "platform" not in columns:
                conn.execute("ALTER TABLE services ADD COLUMN platform TEXT NOT NULL DEFAULT 'onprem'")
            if "removed_at" not in {r["name"] for r in conn.execute("PRAGMA table_info(documents)")}:
                conn.execute("ALTER TABLE documents ADD COLUMN removed_at TEXT NOT NULL DEFAULT ''")
            yield conn
    finally:
        conn.close()


PLATFORMS = {"onprem": "On-prem", "aws": "AWS"}
AWS_REGION = re.compile(r"^[a-z]{2}(-gov)?-[a-z]+-\d$")
AWS_ACCOUNT = re.compile(r"^\d{12}$")


def aws_details(data):
    """(account, region) an AWS service's JSON names, if any."""
    account = next((str(data[k]).strip() for k in ("aws_account", "aws_account_id", "account_id", "account")
                    if AWS_ACCOUNT.match(str(data.get(k, "")).strip())), "")
    region = next((str(data[k]).strip() for k in ("aws_region", "region")
                   if AWS_REGION.match(str(data.get(k, "")).strip())), "")
    return account, region


def detect_platform(data):
    """aws when the JSON says so (platform/cloud: aws) or names an AWS account or region; else onprem."""
    said = str(data.get("platform") or data.get("cloud") or "").strip().lower()
    if said in ("aws", "amazon", "amazon web services"):
        return "aws"
    if said in ("onprem", "on-prem", "on_prem", "datacenter", "data centre"):
        return "onprem"
    return "aws" if any(aws_details(data)) else "onprem"


def aws_names():
    """Account number -> profile name, from AWS Inventory and then ~/.aws/config, for labels."""
    names = {}
    try:
        from app.api import aws_inventory

        db = aws_inventory.open_db()
        if db is not None:
            try:
                names = {r["account_id"]: r["profile"] for r in db.execute("SELECT account_id, profile FROM accounts")}
            finally:
                db.close()
    except Exception:  # noqa: BLE001 — labels only
        names = {}
    try:
        from app import aws_config

        for number, profile in aws_config.account_names().items():
            names.setdefault(number, profile)
    except Exception:  # noqa: BLE001
        pass
    return names


def places_of(row):
    """An AWS service's accounts, each with its region: one service can live in several accounts
    (mc-secureaccess-nonp and mc-secureaccess-prod). Rows saved before this had one account and region."""
    try:
        places = json.loads(row["places"]) if "places" in row.keys() and row["places"] else []
    except ValueError:
        places = []
    if not places and (row["account"] or row["region"]):
        places = [{"account": row["account"], "region": row["region"]}]
    return places


def account_label(account, names=None, profile=""):
    """mc-secureaccess-nonp (123456789012): the profile name, always with the account number."""
    name = profile or (names or {}).get(account, "")
    if not account:
        return "account not set"
    return f"{name} ({account})" if name else account


def label_of(row, names=None):
    if (row["platform"] or "onprem") == "aws":
        places = places_of(row)
        if not places:
            return ""
        who = ", ".join(account_label(p["account"], names, p.get("profile", "")) for p in places)
        regions = sorted({p["region"] for p in places if p["region"]})
        return f"AWS › {who}" + (f" · {', '.join(regions)}" if regions else "")
    return location_label(row["site"], row["zone"])


def placed(row, names=None):
    """The location fields of a service row, for the API."""
    platform = row["platform"] or "onprem"
    places = [{**p, "name": p.get("profile") or (names or {}).get(p["account"], "")} for p in places_of(row)] if platform == "aws" else []
    return {"platform": platform, "platform_label": PLATFORMS.get(platform, platform), "site": row["site"], "zone": row["zone"],
            "zones": zone_list(row["zone"]) if platform == "onprem" else [], "account": row["account"], "region": row["region"],
            "account_name": (names or {}).get(row["account"], ""), "places": places, "location": label_of(row, names)}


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


def preview(raw: bytes, slug=None, platform=""):
    """What saving this file would do, without saving it. platform: onprem, aws, or empty to read it
    from the file; it only decides where a new service goes."""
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
            "environments": sorted(data["environments"]),
            "platform": service["platform"] if service else (platform if platform in PLATFORMS else detect_platform(data))}


def save(raw: bytes, filename, note="", slug=None, platform=""):
    info = preview(raw, slug, platform)
    if info["status"] == "identical":
        return {**info, "saved": False}
    data, _ = parse(raw)
    stamp = now()
    with connection() as db:
        service = db.execute("SELECT * FROM services WHERE slug = ?", (info["slug"],)).fetchone()
        if service is None:
            if info["platform"] == "aws":
                (site, zone), (account, region) = ("", ""), aws_details(data)
            else:
                (site, zone), (account, region) = KNOWN_LOCATIONS.get(info["slug"], ("", "")), ("", "")
            places = json.dumps([{"account": account, "region": region}]) if info["platform"] == "aws" and (account or region) else ""
            service_id = db.execute("INSERT INTO services (slug, name, platform, site, zone, account, region, places, created_at, updated_at) "
                                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                                    (info["slug"], info["name"], info["platform"], site, zone, account, region, places, stamp, stamp)).lastrowid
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
    for filename, raw, slug, *rest in files:
        try:
            item = {"filename": filename, "ok": True, **preview(raw, slug, rest[0] if rest else "")}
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
    return [save(raw, filename, note, slug, rest[0] if rest else "") | {"filename": filename} for filename, raw, slug, *rest in files]

def services():
    with connection() as db:
        rows = db.execute(
            "SELECT s.*, v.version, v.uploaded_at, v.content, (SELECT COUNT(*) FROM versions WHERE service_id = s.id) AS versions, "
            "(SELECT COUNT(*) FROM documents WHERE service_id = s.id AND removed_at = '') AS document_count "
            "FROM services s LEFT JOIN versions v ON v.service_id = s.id AND v.version = "
            "(SELECT MAX(version) FROM versions WHERE service_id = s.id) ORDER BY s.name").fetchall()
    out, names = [], aws_names() if any(r["platform"] == "aws" for r in rows) else {}
    for r in rows:
        content = json.loads(r["content"]) if r["content"] else {}
        out.append({"slug": r["slug"], "name": r["name"], **placed(r, names), "version": r["version"], "uploaded_at": r["uploaded_at"],
                    "documents": r["document_count"],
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
    return {"slug": s["slug"], "name": s["name"], **placed(s, aws_names() if s["platform"] == "aws" else {}),
            "documents": documents(s["slug"]), "removed_documents": documents(s["slug"], removed=True),
            "data": json.loads(current["content"]) if current else {},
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


def set_location(slug, site, zone, platform="onprem", account="", region="", places=None):
    """On-prem: a site and its zones. AWS: one or more accounts, each with its region
    (places = [{account, region}]; account and region alone mean one)."""
    if platform not in PLATFORMS:
        raise ValueError("Platform is onprem or aws.")
    clean = []
    if platform == "aws":
        for p in places if places is not None else ([{"account": account, "region": region}] if account or region else []):
            a, r = str(p.get("account") or "").strip(), str(p.get("region") or "").strip()
            profile, env = str(p.get("profile") or "").strip()[:128], str(p.get("env") or "").strip()[:20]
            if not a and not r and not profile:
                continue
            if a and not AWS_ACCOUNT.match(a):
                raise ValueError(f"An AWS account number is 12 digits ({a}).")
            if r and not AWS_REGION.match(r):
                raise ValueError(f"A region looks like us-east-1 ({r}).")
            entry = {"account": a, "region": r, **({"profile": profile} if profile else {}), **({"env": env} if env else {})}
            if entry not in clean:
                clean.append(entry)
        site = zone = ""
        account, region = (clean[0]["account"], clean[0]["region"]) if clean else ("", "")
    else:
        check_location(site, zone)
        zone, account, region = (normal_zone(site, zone) if site else ""), "", ""
    with connection() as db:
        return db.execute("UPDATE services SET platform = ?, site = ?, zone = ?, account = ?, region = ?, places = ?, updated_at = ? "
                          "WHERE slug = ?", (platform, site, zone, account, region, json.dumps(clean) if clean else "", now(), slug)).rowcount > 0


def link_aws_service(name, members, slug=None):
    """Creates (or re-links) an AWS shared service from the profiles ~/.aws/config found: one place per
    environment, each with its profile, account number and region. No JSON is involved.
    members = [{profile, account_id, region, env}]"""
    name = str(name or "").strip()
    if not name or not members:
        raise ValueError("A name and at least one account are needed.")
    slug = slug or slugify(name)
    places = [{"account": m.get("account_id", ""), "region": m.get("region", ""), "profile": m["profile"], "env": m.get("env_word") or m.get("env", "")}
              for m in members]
    with connection() as db:
        existing = db.execute("SELECT id FROM services WHERE slug = ?", (slug,)).fetchone()
        stamp = now()
        if existing is None:
            db.execute("INSERT INTO services (slug, name, platform, created_at, updated_at) VALUES (?,?,?,?,?)",
                       (slug, name, "aws", stamp, stamp))
    set_location(slug, "", "", "aws", places=places)
    return slug


def aws_service_accounts():
    """(profiles, account numbers) of every account in an AWS shared service: shared by default."""
    profiles, numbers = set(), set()
    try:
        with connection() as db:
            for r in db.execute("SELECT * FROM services WHERE platform = 'aws'").fetchall():
                for p in places_of(r):
                    if p.get("profile"):
                        profiles.add(p["profile"])
                    if p.get("account"):
                        numbers.add(p["account"])
    except Exception:  # noqa: BLE001 — no shared-services database yet
        pass
    return profiles, numbers


def delete_service(slug):
    with connection() as db:
        return db.execute("DELETE FROM services WHERE slug = ?", (slug,)).rowcount > 0


# ---------------------------------------------------------------------------- search

def search(q, limit=50):
    """Services whose name, id, location, PDF names or any value of the latest JSON hold every word of q.
    Each with up to three of the values that matched (path = value), the first one first."""
    words = [w.lower() for w in str(q or "").split() if w]
    if not words:
        return []
    with connection() as db:
        rows = db.execute("SELECT s.*, v.content FROM services s LEFT JOIN versions v ON v.service_id = s.id AND v.version = "
                          "(SELECT MAX(version) FROM versions WHERE service_id = s.id)").fetchall()
        docs = {}
        for r in db.execute("SELECT service_id, filename FROM documents WHERE removed_at = ''"):
            docs.setdefault(r["service_id"], []).append(r["filename"])
    names = aws_names() if any(r["platform"] == "aws" for r in rows) else {}
    out = []
    for r in rows:
        fields = [("name", r["name"]), ("id", r["slug"]), ("location", label_of(r, names))]
        fields += [("pdf", d) for d in docs.get(r["id"], [])]
        if r["platform"] == "aws":  # each account by number and by name, and its region, so any of them finds the service
            for p in places_of(r):
                fields += [(k, v) for k, v in (("aws account", p["account"]), ("aws profile", p.get("profile", "")),
                                               ("aws account name", names.get(p["account"], "")), ("aws env", p.get("env", "")),
                                               ("aws region", p["region"])) if v]
        fields += [(path, value) for path, value in diff.flatten(json.loads(r["content"]) if r["content"] else {}, "")]
        text = " ".join(f"{p} {v}" for p, v in fields).lower()
        if not all(w in text for w in words):
            continue
        hits = [f"{p} = {v}" for p, v in fields if any(w in f"{p} {v}".lower() for w in words)]
        exact = any(str(v).lower() == " ".join(words) for _, v in fields)
        out.append({"slug": r["slug"], "name": r["name"], "matches": hits[:3], "more": max(0, len(hits) - 3), "exact": exact})
    out.sort(key=lambda x: (not x["exact"], x["name"].lower()))
    return out[:limit]


# ---------------------------------------------------------------------------- documents (PDFs)

def pdf_key(name):
    """A PDF's name, compared loosely: lower case, no path, no browser copy suffix such as ' (5)'."""
    stem = Path(str(name or "")).name.lower()
    stem = re.sub(r"\.pdf$", "", stem)
    stem = re.sub(r"\s*\(\d+\)$", "", stem)
    return re.sub(r"[^a-z0-9]+", "", stem)


def add_document(slug, filename, raw: bytes, note=""):
    """Keeps a PDF (a TAD, say) with a service: saved next to its JSON copies, listed on its page.
    The same file uploaded again is not kept twice."""
    if not raw.startswith(b"%PDF-"):
        raise ValueError(f"{filename} is not a PDF.")
    if len(raw) > MAX_PDF_BYTES:
        raise ValueError(f"{filename} is larger than {MAX_PDF_BYTES // 1024 // 1024} MB.")
    sha = hashlib.sha256(raw).hexdigest()
    name = Path(filename).name[:200] or "document.pdf"
    with connection() as db:
        s = db.execute("SELECT id FROM services WHERE slug = ?", (slug,)).fetchone()
        if s is None:
            raise LookupError("Service not found.")
        same = db.execute("SELECT * FROM documents WHERE service_id = ? AND sha256 = ?", (s["id"], sha)).fetchone()
        if same:
            if same["removed_at"]:  # uploading a PDF that was removed brings the kept copy back
                db.execute("UPDATE documents SET removed_at = '' WHERE id = ?", (same["id"],))
                return {**document_row(db.execute("SELECT * FROM documents WHERE id = ?", (same["id"],)).fetchone()),
                        "duplicate": False, "restored": True}
            return {**document_row(same), "duplicate": True}
        stamp = now()
        folder = copies_folder() / slug / "documents"
        folder.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^A-Za-z0-9._() -]+", "_", name)
        path = folder / f"{stamp.replace(':', '').replace('-', '')}_{sha[:8]}_{safe}"
        if path.suffix.lower() != ".pdf":
            path = path.with_name(path.name + ".pdf")
        path.write_bytes(raw)
        doc_id = db.execute("INSERT INTO documents (service_id, filename, path, sha256, bytes, note, uploaded_at) VALUES (?,?,?,?,?,?,?)",
                            (s["id"], name, str(path), sha, len(raw), note.strip()[:500], stamp)).lastrowid
        return {**document_row(db.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()), "duplicate": False}


def document_row(r):
    return {"id": r["id"], "filename": r["filename"], "bytes": r["bytes"], "note": r["note"], "uploaded_at": r["uploaded_at"],
            "sha256": r["sha256"]}


def documents(slug, removed=False):
    with connection() as db:
        rows = db.execute("SELECT d.* FROM documents d JOIN services s ON s.id = d.service_id WHERE s.slug = ? "
                          f"AND d.removed_at {'!=' if removed else '='} '' ORDER BY d.uploaded_at DESC, d.id DESC",
                          (slug,)).fetchall()
    return [document_row(r) for r in rows]


def document_file(doc_id):
    with connection() as db:
        r = db.execute("SELECT path, filename FROM documents WHERE id = ?", (doc_id,)).fetchone()
    if r is None or not Path(r["path"]).exists():
        return None, None
    return Path(r["path"]), r["filename"]


def delete_document(doc_id):
    """Takes the PDF off the service's page. Nothing is erased: the file stays on disk and the entry can be
    restored, because an accidental click on the cross must cost nothing."""
    with connection() as db:
        return db.execute("UPDATE documents SET removed_at = ? WHERE id = ? AND removed_at = ''", (now(), doc_id)).rowcount > 0


def restore_document(doc_id):
    with connection() as db:
        return db.execute("UPDATE documents SET removed_at = '' WHERE id = ? AND removed_at != ''", (doc_id,)).rowcount > 0


def match_documents(filenames, pending=()):
    """For each PDF name, the service it belongs to: the one whose JSON names it as source_file
    (the latest version, or a file being uploaded with it: pending = [(slug, source_file)])."""
    known = {}
    for slug, source in pending:
        if source:
            known.setdefault(pdf_key(source), slug)
    with connection() as db:
        for r in db.execute("SELECT s.slug, v.content FROM services s JOIN versions v ON v.service_id = s.id "
                            "AND v.version = (SELECT MAX(version) FROM versions WHERE service_id = s.id)"):
            source = (json.loads(r["content"]) or {}).get("source_file")
            if source:
                known.setdefault(pdf_key(source), r["slug"])
    return {name: known.get(pdf_key(name)) for name in filenames}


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
