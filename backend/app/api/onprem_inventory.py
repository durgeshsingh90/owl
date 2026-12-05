"""On-prem Inventory API: upload a service's JSON (preview the differences first), browse it, see its history."""

from app.onprem import store
from fastapi import APIRouter, HTTPException, Query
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


@router.get("/services")
def list_services():
    return {"services": store.services()}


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


@router.get("/services/{slug}")
def get_service(slug: str):
    found = store.service(slug)
    if found is None:
        raise HTTPException(404, "Service not found.")
    return found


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


class Location(BaseModel):
    site: str = Field("", max_length=40)
    zone: str = Field("", max_length=40)


@router.get("/locations")
def locations():
    return {"locations": [{"site": k, "label": v["label"], "zones": v["zones"]} for k, v in store.zones().items()]}


@router.put("/services/{slug}/location")
def put_location(slug: str, value: Location):
    try:
        if not store.set_location(slug, value.site, value.zone):
            raise HTTPException(404, "Service not found.")
    except ValueError as error:
        raise HTTPException(400, str(error))
    return store.service(slug)


@router.delete("/services/{slug}")
def delete(slug: str, confirm: str = Query("")):
    if confirm != slug:
        raise HTTPException(400, f"Type {slug} to delete this service and all its versions.")
    if not store.delete_service(slug):
        raise HTTPException(404, "Service not found.")
    return {"ok": True}
