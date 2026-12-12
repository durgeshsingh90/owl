"""UC-5 (EKS fine-grained access policy): the egress sheet "Egress Connectivity from new dauuid through fine grain
network policy", filled from the project. Hierarchy: program, product, tech asset, deployable asset (dauuid).

For each tech asset the project uses (all of them, or the ones picked): hosting env, application env, region, the EKS
cluster (read from AWS Inventory, in the project's account for the environment), the asset UUID, the account id, and
one pair of tables per deployable asset (port, and the endpoint flags). Whatever is not there yet shows as -."""
import json
from contextlib import closing

from app.bmchelix import catalog, externals, inventory, sharedlink

TITLE = "Egress Connectivity from new dauuid through fine grain network policy"
HOSTING = {"dev": "non-p", "stage": "non-p", "mtf": "prod", "prod": "prod"}
# The sheet's defaults: the Mastercard endpoint port and the three flags (the sheet says "default value is false").
PORT = "443"
FLAGS = (("vpcEndpoints", True), ("s3GatewayEndpoint", True), ("dynamoDbGatewayEndpoint", False))


EXTRA_SERVICES = ("AKMS", "DCaaS")  # when a dauuid uses one, its own port goes on the sheet too
LABELS = {"AKMS": "AKMS", "DCaaS": "DCaaS attestation"}
FIXED_PORTS = {"DCaaS": "443"}  # DCaaS attestation always uses 443; AKMS has its own port


def services_of(saved):
    """The extra services a deployable asset uses, with their port (empty until it is known)."""
    return {k: FIXED_PORTS.get(k) or str(v or "").strip() for k, v in (saved or {}).items() if k in EXTRA_SERVICES}


def ports_text(dau):
    """The Mastercard endpoint ports of a dauuid: 443 always, then the ports of the on-prem egress services (API Gateway, AKMS, DCaaS...)."""
    return dau.get("ports") or PORT


def flags_of(saved):
    """The three flags of a deployable asset as booleans: what was saved, else the sheet's default."""
    saved = saved or {}
    return {name: bool(saved.get(name, default)) for name, default in FLAGS}


def selected_assets(project):
    assets = [a for a in project.get("tech_assets", []) if a.get("asset_id") or a.get("name") or a.get("uuid")]
    scope = project.get("eks_scope") or {}
    if scope.get("all", True):
        return assets
    wanted = set(scope.get("assets") or [])
    return [a for a in assets if a.get("asset_id") in wanted]


def clusters(account_id):
    """The EKS clusters AWS Inventory holds for an account: name, region and the words they are tagged with."""
    db, _ = inventory._aws_db()
    if db is None or not account_id:
        return []
    with closing(db):
        try:
            rows = db.execute("SELECT resource_id, name, region, data FROM resources WHERE account_id = ? AND type = 'eks/clusters' "
                              "ORDER BY region, resource_id", (account_id,)).fetchall()
        except Exception:  # noqa: BLE001 - an older inventory has no such table or column
            return []
    return [{"name": r["name"] or r["resource_id"], "region": r["region"], "text": sharedlink._text(r["name"], r["data"]) + " " + str(r["data"] or "").lower()}
            for r in rows]


def cluster_for(found, asset, daus):
    """The cluster of a tech asset: the one tagged with its UUID (or a deployable asset's); else the only one in the account."""
    keys = [str(k).lower() for k in [asset.get("uuid"), *[d.get("uuid") for d in daus]] if str(k or "").strip()]
    tagged = [c for c in found if any(k in c["text"] for k in keys)]
    if tagged:
        return tagged[0]["name"], ""
    if len(found) == 1:
        return found[0]["name"], ""
    if found:
        return "", f"{len(found)} EKS clusters in the account, none tagged with the UUID of {asset.get('name') or asset.get('asset_id')}: {', '.join(c['name'] for c in found)}."
    return "", ""


def pick(project, env):
    notes = []
    acct = next((a for a in project.get("cloud_accounts", []) if a["env"] == env and a["cloud"] == "aws"), None) or {}
    account, region = acct.get("account_id", ""), acct.get("region", "")
    if not account:
        notes.append("No AWS account is set for this environment on the project.")
    found = clusters(account)
    if account and not found:
        notes.append(f"AWS Inventory has no EKS cluster for account {account}; sync that account.")
    ext, ext_notes = externals.for_env(project, env)
    notes += ext_notes
    ports = ", ".join(dict.fromkeys([PORT] + [p for e in ext for p in e["ports"]]))
    assets = selected_assets(project)
    if not assets:
        notes.append("No tech assets selected for EKS egress.")
    blocks = []
    for a in assets:
        daus = [d for d in project.get("deployable_assets", []) if d.get("tech_asset") == a.get("asset_id")]
        if not daus:
            notes.append(f"{a.get('name') or a.get('asset_id')} has no deployable asset; add one on the project.")
        cluster, why = cluster_for(found, a, daus)
        if why:
            notes.append(why)
        blocks.append({"asset_id": a.get("asset_id", ""), "name": a.get("name", ""), "assetuuid": a.get("uuid", ""), "cluster": cluster,
                       "daus": [{"name": d.get("name", ""), "uuid": d.get("uuid", ""), "services": {}, "ports": ports, "flags": flags_of(d.get("flags"))} for d in daus]})
    return {"hosting": HOSTING[env], "app_env": catalog.ENV_LABELS[env], "region": (region or "").upper(), "account_id": account,
            "blocks": blocks, "external": ext, "ports": ports, "notes": list(dict.fromkeys(notes))}


def build(project, env, into=None):
    """(workbook, expected cells): sheet "Connectivity between dauuid's" and a Summary sheet. With `into` (a workbook), only the
    egress sheet is added to it."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    label = catalog.ENV_LABELS.get(env, env)
    v = pick(project, env)
    dash = lambda x: x if str(x or "").strip() else "-"  # noqa: E731
    wb = into if into is not None else Workbook()
    if into is None:
        summary = wb.active
        summary.title = "Summary"
    else:
        summary = Workbook().active  # not kept: the form has no summary sheet
    ws = wb.create_sheet("Connectivity between dauuid's")
    if into is None:
        wb.active = 1
    for col, width in (("A", 4), ("B", 44), ("C", 44), ("D", 40)):
        ws.column_dimensions[col].width = width
    thin, thick = Side(style="thin"), Side(style="medium")
    expected = {}
    ws.merge_cells("B1:D2")
    ws["B1"] = f"{TITLE}({label})"
    ws["B1"].font = Font(bold=True, size=20, underline="single")
    ws["B1"].alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for c in ("B1", "C1", "D1", "B2", "C2", "D2"):
        ws[c].fill = PatternFill("solid", fgColor="D4E83A")
    ws.row_dimensions[1].height = 32
    ws.row_dimensions[2].height = 32
    row = 3

    def box(top, last, cols):
        for r in range(top, last + 1):
            for c in cols:
                ws.cell(r, c).border = Border(left=thick if c == cols[0] else thin, right=thick if c == cols[-1] else thin,
                                              top=thick if r == top else thin, bottom=thick if r == last else thin)

    def pairs(items):
        nonlocal row
        top = row
        for lab, val in items:
            val = dash(val)
            ws.cell(row, 2, lab).font = Font(size=14)
            cell = ws.cell(row, 3, val)
            cell.number_format = "@"
            cell.font = Font(size=14)
            cell.alignment = Alignment(horizontal="left", wrap_text=True)
            expected[(ws.title, f"C{row}")] = val
            row += 1
        box(top, row - 1, (2, 3))

    if not v["blocks"]:
        pairs([("Hosting env", v["hosting"]), ("Application env", v["app_env"]), ("Region", v["region"]), ("Eks Cluster Name", ""),
               ("Assetuuid", ""), ("Account ID", v["account_id"])])
    for b in v["blocks"]:
        pairs([("Hosting env", v["hosting"]), ("Application env", v["app_env"]), ("Region", v["region"]), ("Eks Cluster Name", b["cluster"]),
               ("Assetuuid", b["assetuuid"]), ("Account ID", v["account_id"])])
        row += 2
        daus = b["daus"] or [{"name": "", "uuid": "", "services": {}, "flags": flags_of(None)}]
        top = row
        ws.merge_cells(start_row=row, start_column=2, end_row=row, end_column=3)
        ws.cell(row, 2, "For Egress connectivity from DAUUID to Components outside EKS").font = Font(bold=True, size=13)
        row += 1
        ws.cell(row, 2, "Dauuid").font = Font(size=13)
        ws.cell(row, 3, "Mastercard Endpoint Ports\n(Port on which destination is listening)").font = Font(size=13)
        ws.cell(row, 3).alignment = Alignment(wrap_text=True)
        ws.row_dimensions[row].height = 40
        row += 1
        for d in daus:
            ws.cell(row, 2, dash(d["uuid"])).font = Font(size=13)
            ws.cell(row, 3, ports_text(d)).font = Font(size=13)
            ws.cell(row, 3).alignment = Alignment(horizontal="right", wrap_text=True)
            expected[(ws.title, f"B{row}")] = dash(d["uuid"])
            row += 1
        box(top, row - 1, (2, 3))
        row += 2
        top = row
        ws.merge_cells(start_row=row, start_column=2, end_row=row, end_column=4)
        ws.cell(row, 2, "For Egress connectivity from DAUUID to IAM, STS, S3, DynamoDB AWS services").font = Font(bold=True, size=13)
        row += 1
        ws.cell(row, 2, "Dauuid").font = Font(size=13)
        ws.cell(row, 3, "flags").font = Font(size=13)
        ws.cell(row, 4, "value (true/false) - Default value is false").font = Font(size=13)
        row += 1
        for d in daus:
            start = row
            for flag, _ in FLAGS:
                ws.cell(row, 3, flag).font = Font(size=13)
                ws.cell(row, 4, "TRUE" if d["flags"][flag] else "FALSE").font = Font(size=13)
                ws.cell(row, 4).alignment = Alignment(horizontal="center")
                row += 1
            ws.merge_cells(start_row=start, start_column=2, end_row=row - 1, end_column=2)
            ws.cell(start, 2, dash(d["uuid"])).font = Font(size=13)
            ws.cell(start, 2).alignment = Alignment(horizontal="center", vertical="center")
        box(top, row - 1, (2, 3, 4))
        row += 2
        top = row  # on-prem connectivity: left to fill in by hand, as in the sheet
        ws.merge_cells(start_row=row, start_column=2, end_row=row, end_column=3)
        ws.cell(row, 2, "For Egress connectivity from DAUUID to Components outside EKS(on-prem connectivity)").font = Font(bold=True, size=13)
        row += 1
        ws.cell(row, 2, "Dauuid").font = Font(size=13)
        ws.cell(row, 3, "externalEndpoints").font = Font(size=13)
        row += 1
        for d in daus:
            ws.cell(row, 2, dash(d["uuid"])).font = Font(size=13)
            ws.cell(row, 3, "\n".join(externals.line(e) for e in v["external"]) or "-").font = Font(size=13)
            ws.cell(row, 3).alignment = Alignment(wrap_text=True)
            ws.row_dimensions[row].height = 20 * max(1, len(v["external"]))
            row += 1
        box(top, row - 1, (2, 3))
        row += 2
    for n in v["notes"]:
        ws.cell(row, 2, f"Note: {n}").font = Font(italic=True, color="9C0006")
        row += 1
    summary.append(["Tech asset", "Assetuuid", "EKS cluster", "Deployable asset", "Dauuid", "Account ID", "Region", "Port", *[f for f, _ in FLAGS]])
    for b in v["blocks"]:
        for d in b["daus"] or [{"name": "", "uuid": "", "services": {}, "flags": flags_of(None)}]:
            summary.append([dash(b["name"] or b["asset_id"]), dash(b["assetuuid"]), dash(b["cluster"]), dash(d["name"]), dash(d["uuid"]),
                            dash(v["account_id"]), dash(v["region"]), ports_text(d).replace("\n", ", "), *["TRUE" if d["flags"][f] else "FALSE" for f, _ in FLAGS]])
    for cell in summary[1]:
        cell.font = Font(bold=True)
    for col in "ABCDEFGHIJK":
        summary.column_dimensions[col].width = 34
    return wb, expected
