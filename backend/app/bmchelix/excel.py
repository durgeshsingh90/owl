"""The Excel attached to each change: the use case's template filled from a cell map, or a default workbook.

Every file is written to a new versioned name, read back cell by cell and fingerprinted (sha256),
so the attachment is provably the file that was checked.
"""

import hashlib
import json
import re
from pathlib import Path

from app.bmchelix import catalog, context, store

CELL = re.compile(r"^(?:(?P<sheet>[^!]{1,31})!)?(?P<cell>[A-Z]{1,3}[1-9][0-9]{0,6})$")
MAX_TEMPLATE_BYTES = 5 * 1024 * 1024


class ExcelError(ValueError):
    pass


def openpyxl():
    try:
        import openpyxl as module
    except ImportError as error:
        raise ExcelError("Excel needs the openpyxl package: in the owl folder run "
                         "backend/.venv/bin/pip install openpyxl (or pip install -r backend/requirements.txt).") from error
    return module


def template_folder():
    folder = store.data_folder() / "templates"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def template_path(code):
    return template_folder() / f"{re.sub(r'[^A-Za-z0-9_-]', '_', code)}.xlsx"


def check_map(mapping):
    if not isinstance(mapping, dict):
        raise ExcelError("The cell map must be an object like {\"B2\": \"{project_name}\"}.")
    for key, value in mapping.items():
        if not CELL.match(str(key)):
            raise ExcelError(f"'{key}' is not a cell such as B2 or Details!B2.")
        bad = context.unknown(value)
        if bad:
            raise ExcelError(f"{key}: unknown placeholder {', '.join('{' + b + '}' for b in bad)}.")
    return mapping


def save_template(code, data: bytes):
    if len(data) > MAX_TEMPLATE_BYTES:
        raise ExcelError("The template is larger than 5 MB.")
    path = template_path(code)
    tmp = path.with_name(path.stem + ".upload.xlsx")
    tmp.write_bytes(data)
    try:
        openpyxl().load_workbook(tmp).close()
    except ExcelError:
        tmp.unlink(missing_ok=True)
        raise
    except Exception as error:  # noqa: BLE001 - any parse failure means "not a workbook"
        tmp.unlink(missing_ok=True)
        raise ExcelError("That file is not an .xlsx workbook.") from error
    tmp.replace(path)
    return path


def _target(workbook, key):
    m = CELL.match(key)
    if m["sheet"] and m["sheet"] not in workbook.sheetnames:
        raise ExcelError(f"The template has no sheet '{m['sheet']}'.")
    sheet = workbook[m["sheet"]] if m["sheet"] else workbook.worksheets[0]
    return sheet, m["cell"]


def _default_workbook(values, project, env, work_items, use_case=None):
    xl = openpyxl()
    wb = xl.Workbook()
    ws = wb.active
    ws.title = "Change"
    bold = xl.styles.Font(bold=True)
    rows = [("Project", values["project_name"]), ("Project code", values["project_code"]), ("Environment", values["env_label"]),
            ("Use case", f"{values['use_case']} {values['use_case_name']}".strip()), ("Program", values["program_name"]),
            ("Product", values["product_name"]), ("Product type", values["product_type"]), ("Product ID", values["product_id"]),
            ("Product UUID", values["product_uuid"]), ("Reference", values["reference"]), ("Jira feature", values["jira_feature"]), ("Change owner", values["change_owner"]),
            ("Change class", values["change_class"]), ("Window start", values["window_start"]), ("Window end", values["window_end"]),
            ("Summary", values["summary_env"]), ("Description", values["description"]), ("AWS account", values["account_id"]),
            ("AWS account name", values["account_name"]), ("AWS region", values["region"]), ("AWS VPC", values["vpc_id"]),
            ("Azure subscription", values["azure_subscription"]), ("Azure region", values["azure_region"]),
            ("Azure VNet", values["azure_vnet"]), ("On-prem zones", values["onprem_zones"]),
            ("Shared services", values["shared_services"])]
    for i, (label, value) in enumerate(rows, start=1):
        ws.cell(i, 1, label).font = bold
        ws.cell(i, 2, value)
    ws.column_dimensions["A"].width = 22
    ws.column_dimensions["B"].width = 90
    assets = wb.create_sheet("Tech assets")
    assets.append(["Asset ID", "Name", "Owner", "UUID", "TAT"])
    for a in project.get("tech_assets", []):
        assets.append([a["asset_id"], a["name"], a["owner"], a["uuid"], a["tat"]])
    onprem = wb.create_sheet("Shared services")
    onprem.append(["Service", "Field", "Value"])
    from app.bmchelix import direction as _direction
    from app.bmchelix import inventory as _inventory

    for slug in _direction.relevant(project, use_case)["services"]:
        for path, value in (_inventory.onprem_service_values(slug, env) or {}).items():
            onprem.append([slug, path, ", ".join(value) if isinstance(value, list) else value])
    for cell in onprem[1]:
        cell.font = bold
    items = wb.create_sheet("Work items")
    items.append(["Work item", "Done by", catalog.ENV_LABELS[env]])
    for w in work_items:
        items.append([w["name"], w.get("team", ""), {"needed": "Needed", "exists": "Exists", "not_needed": "Not needed"}.get(
            (w.get("envs") or {}).get(env, "needed"), "")])
    for sheet in (assets, items):
        for cell in sheet[1]:
            cell.font = bold
    expected = {("Change", f"B{i}"): v for i, (_, v) in enumerate(rows, start=1)}
    return wb, expected


def generate(project, env, plan, use_case, settings, work_items):
    xl = openpyxl()
    values = context.context(project, env, plan, use_case, settings, work_items)
    template = template_path(use_case["code"]) if use_case and use_case.get("excel_template") else None
    mapping = json.loads(use_case.get("excel_map") or "{}") if use_case else {}
    if template and template.exists():
        check_map(mapping)
        wb = xl.load_workbook(template)
        expected = {}
        for key, tpl in mapping.items():
            sheet, cell = _target(wb, key)
            text = context.render(tpl, values)
            sheet[cell] = text
            expected[(sheet.title, cell)] = text
        used = template.name
    elif use_case and use_case.get("code") == "UC-2":  # ingress / PrivateLink: the sheet filled from the project and AWS Inventory
        from app.bmchelix import ingress

        wb, expected = ingress.build(project, env)
        used = ""
    elif use_case and use_case.get("code") == "UC-5":  # EKS fine-grained policy: the egress sheet per tech asset and dauuid
        from app.bmchelix import eksegress

        wb, expected = eksegress.build(project, env)
        used = ""
    elif use_case and use_case.get("code") == "UC-10":  # user authenticated access: the firewall review form
        from app.bmchelix import uaa

        wb, expected = uaa.build(project, env)
        used = ""
    elif use_case and use_case.get("code") == "UC-7":  # AWS account to Databricks SaaS
        from app.bmchelix import dbx

        wb, expected = dbx.build(project, env)
        used = ""
    else:
        wb, expected = _default_workbook(values, project, env, work_items, use_case)
        used = ""
    folder = store.data_folder() / "excel" / project["code"]
    folder.mkdir(parents=True, exist_ok=True)
    with store.connection() as db:
        version = db.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM excel_files WHERE project_id = ? AND env = ?",
                             (project["id"], env)).fetchone()[0]
    filename = f"{project['code']}_{catalog.ENV_LABELS[env].upper()}_v{version}.xlsx"
    path = folder / filename
    wb.save(path)
    wb.close()
    check = xl.load_workbook(path)
    try:
        for (sheet, cell), value in expected.items():
            actual = check[sheet][cell].value
            if str(actual if actual is not None else "") != str(value):
                raise ExcelError(f"Read-back failed at {sheet}!{cell}: wrote {value!r}, read {actual!r}.")
    finally:
        check.close()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with store.connection() as db:
        file_id = db.execute(
            "INSERT INTO excel_files (project_id, env, version, filename, path, sha256, template, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (project["id"], env, version, filename, str(path), digest, used, store.now())).lastrowid
    return {"id": file_id, "filename": filename, "path": str(path), "sha256": digest, "version": version,
            "template": used, "cells": len(expected)}


def files(project_id, env=None):
    with store.connection() as db:
        sql, args = "SELECT id, env, version, filename, path, sha256, template, created_at FROM excel_files WHERE project_id = ?", [project_id]
        if env:
            sql += " AND env = ?"
            args.append(env)
        rows = [dict(r) for r in db.execute(sql + " ORDER BY created_at DESC, version DESC", args)]
    for r in rows:
        r["exists"] = Path(r["path"]).exists()
    return rows
