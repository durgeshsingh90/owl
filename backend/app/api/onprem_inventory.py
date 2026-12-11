"""Shared Services API (on-prem and AWS shared services): upload a service's JSON (preview the differences
first), browse it, see its history. The path keeps its first name, /api/onprem-inventory."""

from app.onprem import store
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/onprem-inventory")


class Upload(BaseModel):
    filename: str = Field(min_length=1, max_length=300)
    text: str = Field(max_length=store.MAX_BYTES)
    note: str = Field("", max_length=1000)
    slug: str | None = Field(None, pattern=r"^[a-z0-9-]{1,40}$")


def raw(value: Upload):
    return value.text.encode("utf-8")


class BatchFile(BaseModel):
    filename: str = Field(min_length=1, max_length=300)
    text: str = Field(max_length=store.MAX_BYTES)
    slug: str | None = Field(None, pattern=r"^[a-z0-9-]{1,40}$")


class Batch(BaseModel):
    files: list[BatchFile] = Field(min_length=1, max_length=store.MAX_FILES)
    note: str = Field("", max_length=1000)
    platform: str = Field("", pattern=r"^(|onprem|aws)$")  # where new services go; empty: read from each file


def batch_files(value: Batch):
    if sum(len(f.text) for f in value.files) > 10 * store.MAX_BYTES:
        raise HTTPException(400, f"The files together are larger than {10 * store.MAX_BYTES // 1024 // 1024} MB; upload them in parts.")
    return [(f.filename, f.text.encode("utf-8"), f.slug, value.platform) for f in value.files]


@router.get("/services")
def list_services():
    """Every service; an AWS service linked by profile also lists all the profiles it has now (its environments in the
    AWS config), so the sidebar says what the service page shows."""
    try:
        from app.api import aws_inventory_home

        aws_inventory_home.ensure_shared_services()  # one service per family of shared accounts, with every environment
    except Exception:  # noqa: BLE001 - the list still shows what is saved
        pass
    services = store.services()
    for s in services:
        if s.get("platform") == "aws" and any(p.get("profile") for p in s.get("places") or []):
            try:
                s["profiles"] = [{"profile": m["profile"], "env": m.get("env_word", "")} for m in service_family(s)["members"]]
            except Exception:  # noqa: BLE001 - the sidebar still lists the saved places
                s["profiles"] = []
    return {"services": services}


@router.get("/search")
def search(q: str = Query("", max_length=200)):
    return {"query": q, "results": store.search(q)}


@router.post("/preview")
def preview(value: Upload):
    try:
        return store.preview(raw(value), value.slug)
    except ValueError as error:
        raise HTTPException(400, str(error))


@router.post("/upload")
def upload(value: Upload):
    try:
        return store.save(raw(value), value.filename, value.note, value.slug)
    except ValueError as error:
        raise HTTPException(400, str(error))


@router.post("/preview-batch")
def preview_batch(value: Batch):
    """Several files at once; one entry per file, with an error for a file that can't be saved."""
    try:
        return {"files": store.preview_many(batch_files(value))}
    except ValueError as error:
        raise HTTPException(400, str(error))


@router.post("/upload-batch")
def upload_batch(value: Batch):
    """Save several files; nothing is saved if any of them can't be."""
    try:
        return {"files": store.save_many(batch_files(value), value.note)}
    except ValueError as error:
        raise HTTPException(400, str(error))


@router.get("/services/{slug}")
def get_service(slug: str):
    found = store.service(slug)
    if found is None:
        raise HTTPException(404, "Service not found.")
    return found


@router.get("/recent")
def recent_uploads(limit: int = Query(30, ge=1, le=200)):
    return {"uploads": store.recent(limit)}


@router.get("/services/{slug}/history")
def get_history(slug: str):
    found = store.history(slug)
    if found is None:
        raise HTTPException(404, "Service not found.")
    return {"versions": found}


@router.get("/services/{slug}/versions/{version}")
def get_version(slug: str, version: int):
    found = store.version_detail(slug, version)
    if found is None:
        raise HTTPException(404, "Version not found.")
    return found


@router.get("/services/{slug}/versions/{version}/download")
def download(slug: str, version: int):
    path, filename = store.copy_path(slug, version)
    if path is None:
        raise HTTPException(404, "The saved copy is missing.")
    return FileResponse(path, filename=f"{slug}-v{version}-{filename}", media_type="application/json")


@router.get("/services/{slug}/env/{env}")
def env_values(slug: str, env: str):
    values = store.env_values(slug, env)
    if values is None:
        raise HTTPException(404, "Service not found.")
    return {"slug": slug, "env": env, "values": values}


# ---------------------------------------------------------------------------- AWS shared services by account

def aws_family(q):
    """What ~/.aws/config says about q (an account number or a name): all its environments, and which of them
    AWS Inventory has."""
    from app.api import aws_inventory_home

    return aws_inventory_home.lookup_view(q)


@router.get("/aws/resolve")
def aws_resolve(q: str = Query("", max_length=128)):
    return aws_family(q)


class AwsService(BaseModel):
    q: str = Field(min_length=1, max_length=128)  # an account number, a profile name, or the part they share
    name: str = Field("", max_length=120)


def members_for(found):
    from app.api import aws_inventory

    _, remembered = aws_inventory.saved()
    out = []
    for m in found["members"]:
        number = m["account_id"] or (remembered.get(m["inventory_profile"] or m["profile"]) or {}).get("account_id", "")
        out.append({**m, "account_id": number or ""})
    return out


@router.post("/aws/services")
def add_aws_service(value: AwsService):
    """Adds (or re-reads) an AWS shared service from an account number or name. Every environment found in the
    AWS config is linked; no file is uploaded."""
    found = aws_family(value.q)
    if not found["found"]:
        raise HTTPException(404, f"No profile in {found['config']} matches {value.q}." if found["config_found"]
                            else f"There is no AWS config file at {found['config']}.")
    try:
        slug = store.link_aws_service(value.name.strip() or found["base"], members_for(found))
    except ValueError as error:
        raise HTTPException(400, str(error))
    return {"slug": slug, **found}


class AwsPick(BaseModel):
    name: str = Field("", max_length=120)
    profiles: list[str] = Field(min_length=1, max_length=50)  # AWS Inventory accounts, by profile


@router.post("/aws/services/accounts")
def add_aws_service_from_accounts(value: AwsPick):
    """Creates (or re-links) an AWS shared service from accounts picked in AWS Inventory: one place per account."""
    from app import aws_config
    from app.api import aws_inventory, aws_inventory_home as home

    settings, remembered = aws_inventory.saved()
    state = home.ui()
    unknown = [p for p in value.profiles if p not in remembered]
    if unknown:
        raise HTTPException(404, f"Not in AWS Inventory: {', '.join(unknown)}.")
    members = []
    for profile in dict.fromkeys(value.profiles):
        entry = remembered[profile]
        base, word = aws_config.split_name(profile)
        members.append({"profile": profile, "account_id": entry.get("account_id") or "",
                        "region": next((r for r in home.regions_of(entry, settings) if r != "all"), settings.get("global_region", "")),
                        "env_word": word or home.meta(state, profile)["env"] or "", "env": home.meta(state, profile)["env"] or ""})
    first_base = aws_config.split_name(value.profiles[0])[0] or value.profiles[0]
    try:
        slug = store.link_aws_service(value.name.strip() or first_base, members)
    except ValueError as error:
        raise HTTPException(400, str(error))
    return {"slug": slug, "accounts": len(members)}


def family_query(slug):
    s = store.service(slug)
    if s is None or s["platform"] != "aws":
        raise HTTPException(404, "AWS service not found.")
    first = next((p for p in s["places"] if p.get("profile") or p.get("account")), None)
    if first is None:
        raise HTTPException(404, "This service has no account yet.")
    return s, first.get("profile") or first["account"]


def service_family(s):
    """Every account of the service as ~/.aws/config and AWS Inventory have it now: the environments of each of its
    accounts' families, plus any account of the service the config does not know (picked from AWS Inventory)."""
    from app.api import aws_inventory, aws_inventory_home as home

    members, seen, found_any = [], set(), False
    for p in s["places"]:
        key = p.get("profile") or p.get("account")
        if not key:
            continue
        family = aws_family(key)
        found_any = found_any or family["found"]
        for m in family["members"]:
            if m["profile"] not in seen:
                seen.add(m["profile"])
                members.append(m)
    _, remembered = aws_inventory.saved()
    state = home.ui()
    for p in s["places"]:
        profile = p.get("profile")
        if profile and profile not in seen:  # in the service, not in the config file
            seen.add(profile)
            here = profile in remembered
            members.append({"profile": profile, "account_id": p.get("account", ""), "env_word": p.get("env", ""),
                            "in_inventory": here, "inventory_profile": profile if here else "",
                            **({"shared": home.meta(state, profile)["shared"],
                                "is_shared": home.is_shared(state, profile, p.get("account", ""))} if here else {})})
    return {"found": found_any or bool(members), "members": members}


@router.get("/services/{slug}/aws-status")
def aws_status(slug: str):
    """The service's accounts (all of them) as ~/.aws/config has them now, and which ones AWS Inventory has."""
    s = store.service(slug)
    if s is None or s["platform"] != "aws":
        raise HTTPException(404, "AWS service not found.")
    return service_family(s)


@router.post("/services/{slug}/relink")
def aws_relink(slug: str):
    """Read the AWS config again: environments created since are added to the service; its accounts stay."""
    s = store.service(slug)
    if s is None or s["platform"] != "aws":
        raise HTTPException(404, "AWS service not found.")
    found = service_family(s)
    if not found["found"]:
        raise HTTPException(404, "The accounts are no longer in the AWS config.")
    store.link_aws_service(s["name"], members_for(found), slug=slug)
    return {"slug": slug, **found}


class Location(BaseModel):
    platform: str = Field("onprem", pattern=r"^(onprem|aws)$")
    site: str = Field("", max_length=40)
    zone: str = Field("", max_length=40)
    account: str = Field("", max_length=12)
    region: str = Field("", max_length=30)
    places: list[dict] | None = Field(None, max_length=50)  # AWS: [{account, region}], one per account


def aws_accounts():
    """The accounts AWS Inventory knows, with their regions, to place an AWS shared service in."""
    try:
        from app.api import aws_inventory

        db = aws_inventory.open_db()
        if db is None:
            return []
        try:
            import json as _json
            return [{"account_id": r["account_id"], "profile": r["profile"], "regions": _json.loads(r["regions"] or "[]") or []}
                    for r in db.execute("SELECT account_id, profile, regions FROM accounts ORDER BY profile")]
        finally:
            db.close()
    except Exception:  # noqa: BLE001 — the picker then takes a typed account number
        return []


@router.get("/locations")
def locations():
    return {"locations": [{"site": k, "label": v["label"], "zones": v["zones"]} for k, v in store.zones().items()],
            "aws_accounts": aws_accounts()}


@router.put("/services/{slug}/location")
def put_location(slug: str, value: Location):
    try:
        if not store.set_location(slug, value.site, value.zone, value.platform, value.account.strip(), value.region.strip(), value.places):
            raise HTTPException(404, "Service not found.")
    except ValueError as error:
        raise HTTPException(400, str(error))
    return store.service(slug)


@router.get("/services/{slug}/documents")
def list_documents(slug: str):
    if store.service(slug) is None:
        raise HTTPException(404, "Service not found.")
    return {"documents": store.documents(slug), "removed": store.documents(slug, removed=True)}


@router.post("/services/{slug}/documents")
async def add_document(slug: str, request: Request, filename: str = Query(..., min_length=1, max_length=300),
                       note: str = Query("", max_length=500)):
    """The PDF itself is the request body (Content-Type: application/pdf), so no form library is needed."""
    raw = await request.body()
    try:
        return store.add_document(slug, filename, raw, note)
    except LookupError as error:
        raise HTTPException(404, str(error))
    except ValueError as error:
        raise HTTPException(400, str(error))


@router.get("/documents/{doc_id}")
def open_document(doc_id: int, download: bool = False):
    path, filename = store.document_file(doc_id)
    if path is None:
        raise HTTPException(404, "The PDF is missing.")
    return FileResponse(path, filename=filename, media_type="application/pdf",
                        content_disposition_type="attachment" if download else "inline")


@router.delete("/documents/{doc_id}")
def remove_document(doc_id: int):
    if not store.delete_document(doc_id):
        raise HTTPException(404, "Document not found.")
    return {"ok": True}


@router.post("/documents/{doc_id}/restore")
def restore_document(doc_id: int):
    if not store.restore_document(doc_id):
        raise HTTPException(404, "Nothing to restore.")
    return {"ok": True}


class Match(BaseModel):
    filenames: list[str] = Field(default_factory=list, max_length=200)
    pending: list[list[str]] = Field(default_factory=list, max_length=200)  # [slug, source_file] of JSONs being uploaded


@router.post("/documents/match")
def match_documents(value: Match):
    return {"matches": store.match_documents(value.filenames, [tuple(p[:2]) for p in value.pending if len(p) >= 2])}


@router.delete("/services/{slug}")
def delete(slug: str, confirm: str = Query("")):
    if confirm != slug:
        raise HTTPException(400, f"Type {slug} to delete this service and all its versions.")
    if not store.delete_service(slug):
        raise HTTPException(404, "Service not found.")
    return {"ok": True}
