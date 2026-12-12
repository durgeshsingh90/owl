"""UC-7 (AWS account to Databricks SaaS): the sheet "AWS VPC to DBX RESTAPI connectivity". Source is the project's own AWS
account, VPC and region for the environment; the destination is the Databricks SaaS account (managed by the Databricks
team): the workspace URL from the project, port 443, and the Databricks VPC endpoint service of the region."""
from app.bmchelix import catalog

TITLE = "AWS VPC to DBX RESTAPI connectivity"
ACCOUNT = "DBX SaaS Account managed by DBX Team"
PORT = "443"
# Databricks' published REST API (workspace) PrivateLink endpoint service per AWS region. Only the regions confirmed so far;
# for another region the project holds the service id under Databricks (UC-7), which wins over this table.
REST_API_SERVICE = {"us-east-1": "vpce-svc-09143d1e626de2f04"}
# The Databricks workspace URL is static per environment. Dev is the one confirmed so far; it is used when none is typed on the project.
WORKSPACE_URL = {"dev": "scs-dev-tasdbx.cloud.databricks.com"}
OUTCOME = ["1 Create VPC endpoint in Source VPC", "2 Create a private hosted zone in source account Route53",
           "3 Create R53 records in Source VPC", "4 Create outbound rules in SG"]


def url_of(text):
    text = str(text or "").strip()
    return text if not text or "://" in text else f"https://{text}"


def service_of(region, override):
    """The VPC endpoint service name: the project's own (a full name or just vpce-svc-...), else the region's Databricks service."""
    given = str(override or "").strip()
    svc = given or REST_API_SERVICE.get(str(region or "").lower(), "")
    if not svc:
        return ""
    return svc if svc.startswith("com.amazonaws.vpce.") else f"com.amazonaws.vpce.{region}.{svc}"


def pick(project, env):
    notes = []
    acct = next((a for a in project.get("cloud_accounts", []) if a["env"] == env and a["cloud"] == "aws"), None) or {}
    mine = {}  # fixed values only: whatever a project holds under dbx is ignored
    region = acct.get("region", "")
    if not acct.get("account_id"):
        notes.append("No AWS account is set for this environment on the project.")
    elif not acct.get("network_id"):
        notes.append("No VPC is set for this environment on the project.")
    # Dev's destination details are fixed. Stage, MTF and Prod stay a dash until they are given (typed on the project, or added here).
    known = env in WORKSPACE_URL
    url = url_of(mine.get("url") or WORKSPACE_URL.get(env))
    service = service_of(region, mine.get("service")) if (known or mine.get("service")) else ""
    if not url:
        notes.append("Databricks destination details for this environment are not set yet; they are built into OWL, not typed per project.")
    elif not service:
        notes.append(f"No Databricks endpoint service known for region {region or '(not set)'}; add it under Databricks on the project.")
    return {"account_id": acct.get("account_id", ""), "vpc_id": acct.get("network_id", ""), "region": str(region).upper(),
            "dbx_account": ACCOUNT if (known or url or service) else "", "url": url, "port": PORT if (known or url or service) else "", "service": service, "notes": notes}


def build(project, env):
    """(workbook, expected cells): sheet "AWS account to Databricks SaaS" in the template's layout, and a Summary sheet."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, Side

    label = catalog.ENV_LABELS.get(env, env)
    v = pick(project, env)
    wb = Workbook()
    summary = wb.active
    summary.title = "Summary"
    ws = wb.create_sheet("AWS account to Databricks SaaS")
    wb.active = 1
    for col, width in (("A", 4), ("B", 40), ("C", 90)):
        ws.column_dimensions[col].width = width
    thin, thick = Side(style="thin"), Side(style="medium")
    expected = {}
    ws.merge_cells("B2:C2")
    ws["B2"] = f"{TITLE}({label})"
    ws["B2"].font = Font(bold=True, size=20, underline="single")
    ws["B2"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[2].height = 36
    row = 4

    def table(title, items):
        nonlocal row
        top, last = row, row + len(items)
        ws.merge_cells(start_row=row, start_column=2, end_row=row, end_column=3)
        ws.cell(row, 2, title).font = Font(bold=True, size=14)
        ws.cell(row, 2).alignment = Alignment(horizontal="center")
        row += 1
        for lab, val in items:
            val = val if str(val or "").strip() else "-"  # not there yet: a dash, never blank
            ws.cell(row, 2, lab).font = Font(size=14)
            cell = ws.cell(row, 3, val)
            cell.number_format = "@"
            cell.font = Font(size=14)
            cell.alignment = Alignment(horizontal="right", wrap_text=True)
            if str(val).startswith("https://") and "\n" not in str(val):
                cell.hyperlink = val
                cell.font = Font(size=14, underline="single", color="0563C1")
            expected[(ws.title, f"C{row}")] = val
            row += 1
        for r in range(top, last + 1):
            for c in (2, 3):
                ws.cell(r, c).border = Border(left=thick if c == 2 else thin, right=thick if c == 3 else thin,
                                              top=thick if r == top else thin, bottom=thick if r == last else thin)

    table("Source", [("AWS account no,", v["account_id"]), ("VPC id (env)", v["vpc_id"]), ("Region", v["region"])])
    row += 2
    table("Destination", [("Databricks Account - SaaS", v["dbx_account"]), ("DNS record name/URL", v["url"]), ("Ports", v["port"]),
                          ("VPC endpoint service name", v["service"])])
    row += 2
    ws.cell(row, 2, "Outcome of this task will be:").font = Font(bold=True, size=14, underline="single")
    row += 1
    for line in OUTCOME:
        ws.cell(row, 2, line).font = Font(size=14)
        row += 1
    for n in v["notes"]:
        row += 1
        ws.cell(row, 2, f"Note: {n}").font = Font(italic=True, color="9C0006")
    summary.append(["Item", "Value"])
    for lab, val in (("Change", f"{TITLE}({label})"), ("Project", project.get("name", "")), ("Environment", label),
                     ("Source AWS account", v["account_id"]), ("Source VPC", v["vpc_id"]), ("Region", v["region"]),
                     ("Databricks workspace URL", v["url"]), ("Port", v["port"]), ("VPC endpoint service name", v["service"])):
        summary.append([lab, val if str(val or "").strip() else "-"])
    for cell in summary[1]:
        cell.font = Font(bold=True)
    summary.column_dimensions["A"].width = 30
    summary.column_dimensions["B"].width = 100
    return wb, expected
