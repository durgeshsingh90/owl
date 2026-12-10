"""Where project details come from: the AWS Inventory database, and on-prem JSON uploads.

AWS is read through the AWS Inventory app's own helpers (same database the inventory scripts
write). Azure Inventory is planned; until it exists, Azure rows are entered by hand.
"""

import json
from contextlib import closing
from datetime import datetime, timezone

from app.bmchelix import catalog, store


def age_days(stamp):
    """Whole days since an ISO time or an inventory run id (20261103T041200Z); None when unknown."""
    if not stamp:
        return None
    text = str(stamp)
    try:
        if len(text) >= 15 and text[8] == "T" and text[:8].isdigit():
            when = datetime.strptime(text[:15], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
        else:
            when = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return max(0, (datetime.now(timezone.utc) - when).days)


# ------------------------------------------------------------------ AWS


def _aws_db():
    from app.api import aws_inventory  # imported late: it reads the scripts' settings

    try:
        return aws_inventory.open_db(), str(aws_inventory.database_path())
    except Exception:  # noqa: BLE001 - an unreadable inventory reads as "not ready"
        return None, ""


def aws_accounts():
    db, path = _aws_db()
    if db is None:
        return {"ready": False, "path": path, "accounts": []}
    with closing(db):
        rows = db.execute(
            "SELECT account_id, profile, alias, last_sync, regions FROM accounts ORDER BY COALESCE(alias, profile, account_id)"
        ).fetchall()
    accounts = []
    for r in rows:
        try:
            regions = json.loads(r["regions"] or "[]")
        except ValueError:
            regions = []
        accounts.append({
            "account_id": r["account_id"], "name": r["alias"] or r["profile"] or "",
            "profile": r["profile"] or "", "regions": regions, "last_sync": r["last_sync"],
            "age_days": age_days(r["last_sync"]),
        })
    return {"ready": True, "path": path, "accounts": accounts}


def aws_account(account_id):
    for account in aws_accounts()["accounts"]:
        if account["account_id"] == account_id:
            return account
    return None


def aws_networks(account_id):
    """VPCs the inventory holds for one account."""
    db, _ = _aws_db()
    if db is None:
        return []
    with closing(db):
        rows = db.execute(
            "SELECT region, resource_id, name FROM resources WHERE account_id = ? AND type = 'ec2/vpcs' "
            "ORDER BY region, name, resource_id", (account_id,)
        ).fetchall()
    return [{"region": r["region"], "vpc_id": r["resource_id"], "name": r["name"] or ""} for r in rows]


def aws_status():
    data = aws_accounts()
    syncs = [a["last_sync"] for a in data["accounts"] if a["last_sync"]]
    last = max(syncs) if syncs else None
    return {"ready": data["ready"], "path": data["path"], "accounts": len(data["accounts"]),
            "last_sync": last, "age_days": age_days(last)}


# ------------------------------------------------------------------ on-prem JSON

MAX_RECORDS = 50000


def validate_onprem(kind, content):
    """The records of an uploaded file, and what is wrong with them (an empty list when valid)."""
    if kind not in catalog.ONPREM_KINDS:
        return [], [f"Unknown file type '{kind}'."]
    records = content.get("records") if isinstance(content, dict) else content
    if not isinstance(records, list):
        return [], ["The file must be a JSON list of records, or an object with a 'records' list."]
    if len(records) > MAX_RECORDS:
        return [], [f"Too many records ({len(records)}); the limit is {MAX_RECORDS}."]
    needed = catalog.ONPREM_KINDS[kind]["fields"]
    sites = {key: value["zones"] for key, value in catalog.ZONES.items()}
    labels = {value["label"].lower(): key for key, value in catalog.ZONES.items()}
    errors = []
    for i, record in enumerate(records):
        if not isinstance(record, dict):
            errors.append(f"Record {i + 1}: not an object.")
            continue
        site = str(record.get("site", "")).strip()
        site_key = site if site in sites else labels.get(site.lower())
        if not site_key:
            errors.append(f"Record {i + 1}: site '{site}' is not US Traditional or US Central.")
        elif str(record.get("zone", "")).strip() not in sites[site_key]:
            errors.append(f"Record {i + 1}: zone '{record.get('zone', '')}' is not a zone of {catalog.ZONES[site_key]['label']}.")
        for field in needed:
            if not str(record.get(field, "")).strip():
                errors.append(f"Record {i + 1}: '{field}' is missing.")
        if len(errors) >= 20:
            errors.append("Stopped after 20 problems.")
            break
    return records, errors


def save_onprem(kind, filename, records):
    """Store a valid upload; it replaces the active file of the same type (older ones stay as history)."""
    store.ensure()
    with store.connection() as db:
        db.execute("UPDATE onprem_files SET active = 0 WHERE kind = ?", (kind,))
        cur = db.execute(
            "INSERT INTO onprem_files (kind, filename, uploaded_at, records, content, active) VALUES (?,?,?,?,?,1)",
            (kind, filename, store.now(), len(records), json.dumps(records)),
        )
        return cur.lastrowid


def onprem_services():
    """Services in On-prem services and AWS Inventory (the source of truth for on-prem service details)."""
    from app.onprem import store as onprem

    try:
        return onprem.services()
    except Exception:  # noqa: BLE001 - an unreadable on-prem database reads as "no services"
        return []


def onprem_service_values(slug, env):
    """One service's values for one environment, read now from the service store; None if the service is unknown."""
    from app.onprem import store as onprem

    try:
        return onprem.env_values(slug, env)
    except Exception:  # noqa: BLE001
        return None


def onprem_files():
    store.ensure()
    with store.connection() as db:
        rows = db.execute(
            "SELECT id, kind, filename, uploaded_at, records FROM onprem_files WHERE active = 1 ORDER BY kind"
        ).fetchall()
    return [{**dict(r), "label": catalog.ONPREM_KINDS[r["kind"]]["label"], "age_days": age_days(r["uploaded_at"])}
            for r in rows]


def onprem_records(kind, zones=None):
    """Active records of one type, optionally only those in the given (site, zone) pairs."""
    store.ensure()
    with store.connection() as db:
        row = db.execute("SELECT content FROM onprem_files WHERE kind = ? AND active = 1", (kind,)).fetchone()
    records = json.loads(row["content"]) if row else []
    if zones:
        wanted = {z for _, z in zones}
        records = [r for r in records if str(r.get("zone", "")).strip() in wanted]
    return records
