"""UC-2 (ingress: outside AWS to an AWS account, a centralized NLB with PrivateLink): the change's Excel, filled from
what OWL knows. The application VPC is the project's own account and VPC for the environment; its endpoint service,
NLB, DNS name and port come from that account in AWS Inventory; the centralized VPC is the account of the centralized
endpoint service (nonp for dev and stage, prod for MTF and prod)."""

from app.bmchelix import catalog, inventory, sharedlink

CENTRAL_BASE = "mc-centralized-endpoint-service"
TITLE = "From outside AWS(Mastercard datacenter, F5, data bricks, etc) to AWS account - ingress connectivity - Create centralized NLB/privatelink"
OUTCOME = ("Create VPC endpoint  in Centralized VPC", "Create centralized NLB", "Create R53 records in Centralized VPC")


def _vpc_of_endpoint(account, eps):
    """The centralized VPC that already holds a VPC endpoint to the application's endpoint service, if one exists."""
    ids = {e.get("endpoint_service_name") for e in eps if e.get("endpoint_service_name")} | {e.get("service_full_name") for e in eps if e.get("service_full_name")}
    if not ids:
        return []
    db, _ = inventory._aws_db()
    if db is None:
        return []
    from contextlib import closing
    import json
    found = set()
    with closing(db):
        try:
            rows = db.execute("SELECT vpc_id, data FROM resources WHERE account_id = ? AND type = 'ec2/vpc_endpoints'", (account,)).fetchall()
        except Exception:  # noqa: BLE001
            return []
    for r in rows:
        try:
            name = json.loads(r["data"] or "{}").get("ServiceName", "")
        except ValueError:
            continue
        if name and any(i and (name == i or name.endswith(f".{i}") or name.endswith(i)) for i in ids):
            found.add(r["vpc_id"])
    return [{"vpc_id": v, "name": ""} for v in sorted(x for x in found if x)]


def _vpc_texts(account):
    """Every VPC of an account with the words it is named and tagged with."""
    db, _ = inventory._aws_db()
    if db is None:
        return {}
    from contextlib import closing
    with closing(db):
        try:
            rows = db.execute("SELECT resource_id, name, data FROM resources WHERE account_id = ? AND type = 'ec2/vpcs'", (account,)).fetchall()
        except Exception:  # noqa: BLE001
            return {}
    return {r["resource_id"]: sharedlink._text(r["name"], r["data"]) for r in rows}


def _nlb_vpcs(account):
    """VPC ids that hold a network load balancer in the account: the centralized NLB's VPC."""
    db, _ = inventory._aws_db()
    if db is None:
        return []
    from contextlib import closing
    import json
    found = set()
    with closing(db):
        try:
            rows = db.execute("SELECT vpc_id, data FROM resources WHERE account_id = ? AND type = 'elbv2/load_balancers'", (account,)).fetchall()
        except Exception:  # noqa: BLE001
            return []
    for r in rows:
        try:
            kind = json.loads(r["data"] or "{}").get("Type", "network")
        except ValueError:
            kind = "network"
        if r["vpc_id"] and str(kind).lower() == "network":
            found.add(r["vpc_id"])
    return sorted(found)


INGRESS_VPC_NAME = "centralized-ingress-from-mastercard"


def choose_central(project, env, account, vpcs, eps):
    """The centralized VPC: the one in the centralized account that holds the centralized NLB (network load balancer) for
    ingress. If several VPCs hold one, the one named for the environment, then the one tagged with the project's own
    ids, then the one that already has a VPC endpoint to the project's endpoint service. Never a guess between several."""
    # The centralized ingress VPC is named for what it does; "omnius-centralized-ingress-from-mastercard" and the like are other VPCs.
    exact = [v for v in vpcs if str(v["name"]).strip().lower() == INGRESS_VPC_NAME]
    if len(exact) == 1:
        return exact, f"it is the VPC named {INGRESS_VPC_NAME}"
    nlb = [v for v in vpcs if v["vpc_id"] in set(_nlb_vpcs(account))]
    pool, why = (nlb, "it holds the centralized NLB") if nlb else (vpcs, "")
    if len(pool) == 1:
        return pool, why
    texts = _vpc_texts(account)
    named = [v for v in pool if env in sharedlink.env_in(texts.get(v["vpc_id"], str(v["name"]).lower()))]
    if len(named) == 1:
        return named, why + " and is named for the environment"
    pool = named or pool
    keys = {str(k).lower() for k in [project.get("product_uuid"), project.get("product_id"), *[a.get("account_id") for a in project.get("cloud_accounts", [])],
                                     *[a.get("asset_id") for a in project.get("tech_assets", [])], *[a.get("uuid") for a in project.get("tech_assets", [])],
                                     *[d.get("uuid") for d in project.get("deployable_assets", [])]] if k and len(str(k).strip()) >= 4}
    score = {v["vpc_id"]: sum(k in texts.get(v["vpc_id"], "") for k in keys) for v in pool}
    best = max(score.values(), default=0)
    top = [v for v in pool if score[v["vpc_id"]] == best] if best else []
    if len(top) == 1:
        return top, why + " and is tagged with this project's ids"
    held = {v["vpc_id"] for v in _vpc_of_endpoint(account, eps)}
    top = [v for v in pool if v["vpc_id"] in held]
    if len(top) == 1:
        return top, why + " and already has a VPC endpoint to the application's endpoint service"
    return [], ""


def pick(project, env):
    """The values for one environment, and notes about whatever could not be found."""
    notes = []
    app = next((a for a in project.get("cloud_accounts", []) if a["env"] == env and a["cloud"] == "aws"), None) or {}
    app_account, app_vpc = app.get("account_id", ""), app.get("network_id", "")
    if not app_account:
        notes.append("No AWS account is set for this environment on the project.")
    eps = []
    if app_account:
        found = sharedlink.endpoint_services(app_account, "")
        if found is None:
            notes.append("AWS Inventory has no database yet; sync it.")
        elif not found:
            notes.append(f"AWS Inventory has no VPC endpoint service in account {app_account}; sync that account.")
        else:
            eps = [e for e in found if e["vpc_id"] == app_vpc] if app_vpc else sharedlink.for_env(found, env)[0]
            if app_vpc and not eps:
                notes.append(f"No VPC endpoint service in {app_vpc}.")
            if any(e.get("record_names") for e in eps):  # the ones with a DNS name are the ones in use
                eps = [e for e in eps if e.get("record_names")]
    profile = f"{CENTRAL_BASE}-{sharedlink.ACCOUNT_OF_ENV[env]}"
    known = next((a for a in inventory.aws_accounts()["accounts"] if (a.get("profile") or "").lower() == profile), None)
    central_account, central_vpc, central_options, central_pin = "", "", [], ""
    if known is None:
        notes.append(f"{profile} is not in AWS Inventory.")
    else:
        central_account = known["account_id"]
        vpcs = inventory.aws_networks(central_account)
        central_options = vpcs
        central_pin = (sharedlink._pins().get("UC-2 central") or {}).get(env, "")
        if central_pin:  # a VPC picked in the page wins over every rule
            chosen, how = [{"vpc_id": central_pin, "name": ""}], "you picked it under Use VPC"
        else:
            chosen, how = choose_central(project, env, central_account, vpcs, eps)
        central_vpc = sharedlink._first(v["vpc_id"] for v in chosen)
        if not vpcs:
            notes.append(f"AWS Inventory has no VPC for {profile} (account {central_account}); sync that account.")
        elif not chosen:
            notes.append(f"{profile} has {len(vpcs)} VPCs and none can be tied to this project (no VPC endpoint to its service, and none "
                         f"tagged with its account, asset or deployable asset ids). Pick it under Use VPC, or tag the centralized VPC with one of them.")
        elif how:
            notes.append(f"Centralized VPC chosen because {how}.")
    first = sharedlink._first
    return {"central_options": central_options, "central_pin": central_pin, "central_account": central_account, "central_vpc": central_vpc, "app_account": app_account, "app_vpc": app_vpc,
            "dns": sharedlink._lines(n for e in eps for n in (e.get("record_names") or [e.get("dns_name")])),
            "nlb": first(e.get("lb_dns") for e in eps), "service_id": first(e.get("endpoint_service_name") for e in eps),
            "port": first(p for e in eps for p in e.get("ports", [])), "notes": notes}


def build(project, env):
    """(workbook, expected cells): sheet "From outside AWS" in the layout of the template, and a Summary sheet."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    label = catalog.ENV_LABELS.get(env, env)
    v = pick(project, env)
    wb = Workbook()
    summary = wb.active
    summary.title = "Summary"
    ws = wb.create_sheet("From outside AWS")
    wb.active = 1
    ws.column_dimensions["A"].width = 4
    ws.column_dimensions["B"].width = 44
    ws.column_dimensions["C"].width = 90
    thin, thick = Side(style="thin"), Side(style="medium")
    expected = {}
    ws.merge_cells("B1:C2")
    ws["B1"] = f"{TITLE}({label})"
    ws["B1"].font = Font(bold=True, size=20, underline="single")
    ws["B1"].alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for c in ("B1", "C1", "B2", "C2"):
        ws[c].fill = PatternFill("solid", fgColor="D4E83A")
    ws.row_dimensions[1].height = 32
    ws.row_dimensions[2].height = 32
    row = 3

    def table(title, items):
        nonlocal row
        top, last = row, row + len(items)
        ws.merge_cells(start_row=row, start_column=2, end_row=row, end_column=3)
        ws.cell(row, 2, title).font = Font(bold=True, size=14)
        ws.cell(row, 2).alignment = Alignment(horizontal="center")
        row += 1
        for lab, val in items:
            val = val if str(val or "").strip() else "-"  # not there yet (the account is new, not synced, not set): a dash, never blank
            ws.cell(row, 2, lab).font = Font(size=14)
            cell = ws.cell(row, 3, val)
            cell.number_format = "@"
            cell.font = Font(size=14)
            cell.alignment = Alignment(horizontal="left", wrap_text=True)
            expected[(ws.title, f"C{row}")] = val
            row += 1
        for r in range(top, last + 1):
            for c in (2, 3):
                ws.cell(r, c).border = Border(left=thick if c == 2 else thin, right=thick if c == 3 else thin,
                                              top=thick if r == top else thin, bottom=thick if r == last else thin)

    table("Source - Centralized VPC", [("AWS account no,", v["central_account"]), ("VPC id (env)", v["central_vpc"])])
    row += 3
    table("Application VPC", [("AWS account no,", v["app_account"]), ("VPC id (env)", v["app_vpc"]), ("DnsName - SEP URL", v["dns"]),
                              ("NLB DNS name", v["nlb"]), ("VPC endpoint service ID", v["service_id"]), ("ServiceDestinationPort", v["port"])])
    row += 1
    ws.cell(row, 2, "Outcome of this task will be:").font = Font(bold=True, size=14, underline="single")
    row += 1
    for line in OUTCOME:
        ws.cell(row, 2, line).font = Font(size=14)
        row += 1
    if v["notes"]:
        row += 1
        for n in v["notes"]:
            ws.cell(row, 2, f"Note: {n}").font = Font(italic=True, color="9C0006")
            row += 1
    summary.append(["Item", "Value"])
    for lab, val in (("Change", f"{TITLE}({label})"), ("Project", project.get("name", "")), ("Environment", label),
                     ("Centralized VPC account", v["central_account"]), ("Centralized VPC", v["central_vpc"]),
                     ("Application account", v["app_account"]), ("Application VPC", v["app_vpc"]), ("DNS name - SEP URL", v["dns"]),
                     ("NLB DNS name", v["nlb"]), ("VPC endpoint service ID", v["service_id"]), ("Port", v["port"])):
        summary.append([lab, val if str(val or "").strip() else "-"])
    for cell in summary[1]:
        cell.font = Font(bold=True)
    summary.column_dimensions["A"].width = 28
    summary.column_dimensions["B"].width = 100
    return wb, expected
