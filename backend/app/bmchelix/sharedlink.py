"""Source and destination of a project's connection to a shared service in AWS (SPM, SAS, ...), for one environment.

Source: the project's own AWS account for that environment (account number, VPC, region), as saved with the project.
Destination: the shared service's nonp (dev, stage) or prod (MTF, prod) account in AWS Inventory, and what it holds for that
account: the VPC endpoint service the project connects to (its name), the VPC behind it, its DNS name and its port.
Everything is read; nothing is written, and nothing here calls AWS.
"""
import json
import re
import sqlite3
from contextlib import closing

from app.bmchelix import catalog

# Development and stage run in the "nonp" account of a shared service, MTF and production in its "prod" account.
ACCOUNT_OF_ENV = {"dev": "nonp", "stage": "nonp", "mtf": "prod", "prod": "prod"}
DEFAULTS = [{"name": "SPM", "base": "mc-spm-edge-site", "vpcs": {"dev": "vpc-09cd445520c1f9671"}},
            {"name": "SAS", "base": "mc-secureaccess", "vpcs": {"dev": "vpc-04116607e476a70d0", "stage": "vpc-03d0c7a172536b237"}}]


def matches(key, *names):
    """True when a destination's name is one of the names, or a word of one (spm in "Mc SPM service")."""
    pattern = re.compile(rf"(?<![a-z0-9]){re.escape(str(key).lower())}(?![a-z0-9])")
    return bool(str(key).strip()) and any(pattern.search(str(n or "").lower()) for n in names)


def destinations():
    """The shared services shown: SPM and SAS, fixed (ask for a change)."""
    pins = _pins()
    return [{**d, "vpcs": {**(d.get("vpcs") or {}), **pins.get(d["name"], {})}} for d in DEFAULTS]


def _pins():
    """VPCs the user picked in the page for a shared service and environment: {"SPM": {"stage": "vpc-..."}}."""
    from app.bmchelix import store

    try:
        value = store.settings().get("shared_vpc_pins")
    except Exception:  # noqa: BLE001
        return {}
    return value if isinstance(value, dict) else {}


def pin(service, env, vpc_id):
    """Remember the VPC to use for a shared service in one environment; an empty id goes back to guessing from names."""
    from app.bmchelix import store

    pins = {k: dict(v) for k, v in _pins().items() if isinstance(v, dict)}
    if vpc_id:
        pins.setdefault(service, {})[env] = vpc_id
    else:
        pins.get(service, {}).pop(env, None)
    store.save_settings({"shared_vpc_pins": pins})


def profile_of(dest, env):
    return f"{dest.get('base', '')}-{ACCOUNT_OF_ENV[env]}" if dest.get("base") else ""


def endpoint_services(account_id, region=""):
    """The VPC endpoint services AWS Inventory holds for an account: name, VPC, DNS name, ports."""
    from app.bmchelix import inventory

    db, _ = inventory._aws_db()
    if db is None:
        return None
    try:
        return _endpoint_services(db, account_id, region)
    except sqlite3.Error:  # an inventory written by an older version has no such table or column: nothing to show
        return []


def _clean_dns(value):
    value = str(value or "").lower().rstrip(".")
    return value[len("dualstack."):] if value.startswith("dualstack.") else value


def _records(db, account_id):
    """The account's Route 53 records (name, what they point at), from the hosted zones in AWS Inventory."""
    try:
        rows = db.execute("SELECT d.name, d.record_values, d.alias_target FROM dns_records d JOIN resources r ON r.id = d.resource "
                          "WHERE r.account_id = ? AND d.type IN ('A', 'AAAA', 'CNAME')", (account_id,)).fetchall()
    except sqlite3.Error:
        return []
    out = []
    for r in rows:
        try:
            values = json.loads(r["record_values"] or "[]")
        except ValueError:
            values = []
        out.append((str(r["name"] or "").rstrip(".").replace("\\052", "*"), [_clean_dns(v) for v in values + [r["alias_target"]] if v]))
    return out


def _names_for(records, service_name, service_id, lb_dns):
    """The DNS names that lead to an endpoint service: records pointing at its network load balancer, or at the
    service itself (a record to the VPC endpoint of its service id)."""
    lb = _clean_dns(lb_dns)
    ids = [x for x in {str(service_id or "").lower(), str(service_name or "").lower().rsplit(".", 1)[-1]} if x.startswith("vpce-svc-")]
    names = []
    for name, targets in records:
        if any((lb and t == lb) or any(i in t for i in ids) for t in targets) and name not in names:
            names.append(name)
    return sorted(names)


def _text(name, data):
    """The words a resource is named and tagged with (its Name, the tag keys and values), lower case."""
    words = [str(name or "")]
    try:
        d = json.loads(data) if isinstance(data, str) else dict(data or {})
    except ValueError:
        d = {}
    for t in d.get("Tags") or d.get("TagList") or []:
        if isinstance(t, dict):
            words += [str(t.get("Key", "")), str(t.get("Value", ""))]
    words += [str(d.get("LoadBalancerName", ""))]
    return " ".join(words).lower()


# What each environment is called in names and tags. Whole words only, so "nonprod" is not prod.
ENV_WORDS = {"dev": ("dev", "development", "work"), "stage": ("stage", "stg", "staging", "uat"), "mtf": ("mtf",), "prod": ("prod", "production", "prd")}


def env_in(text):
    """The environments a text names."""
    return {e for e, words in ENV_WORDS.items() if any(re.search(rf"(?<![a-z0-9]){w}(?![a-z0-9])", text) for w in words)}


def for_env(endpoints, env):
    """The endpoint services of an account that belong to one environment: those whose VPC, load balancer or service
    names and tags name it; else those that name no environment at all. Returns (endpoints, note).

    MTF and production share the prod account, so they are kept apart: a service that names mtf is MTF's, never
    production's (a name with both words is MTF's, the more specific), and services that name no environment are
    production's only, never MTF's."""
    def names(e):
        found = env_in(e.get("hints", ""))
        return {"mtf"} if "mtf" in found else found  # one that says mtf belongs to mtf, whatever else it says
    named = [e for e in endpoints if env in names(e)]
    if named:
        return named, ""
    if env == "mtf":
        return [], "No VPC in this account is named or tagged for mtf."
    plain = [e for e in endpoints if not names(e)]
    if plain:
        return plain, ("" if len(plain) == 1 else f"{len(plain)} VPCs here name no environment; tag or name them with the environment (dev, stage, mtf, prod).")
    seen = "; ".join(f"{e.get('vpc_id') or 'no VPC'} ({e.get('endpoint_service_name')}) named for {', '.join(sorted(names(e))) or 'no environment'}" for e in endpoints)
    return [], f"No VPC in this account is named or tagged for {ENV_WORDS[env][0]}. In this account: {seen}."


def _endpoint_services(db, account_id, region):
    with closing(db):
        services = db.execute("SELECT region, resource_id, name, data FROM resources WHERE account_id = ? AND type = 'ec2/vpc_endpoint_services' "
                              "ORDER BY region, resource_id", (account_id,)).fetchall()
        balancers = {r["arn"]: r for r in db.execute(
            "SELECT arn, vpc_id, name, data FROM resources WHERE account_id = ? AND type = 'elbv2/load_balancers'", (account_id,))}
        vpc_text = {r["resource_id"]: _text(r["name"], r["data"]) for r in db.execute(
            "SELECT resource_id, name, data FROM resources WHERE account_id = ? AND type = 'ec2/vpcs'", (account_id,))}
        ports = {}
        for r in db.execute("SELECT data FROM resources WHERE account_id = ? AND type = 'elbv2/listeners'", (account_id,)):
            try:
                d = json.loads(r["data"])
            except ValueError:
                continue
            if d.get("LoadBalancerArn") and d.get("Port"):
                ports.setdefault(d["LoadBalancerArn"], set()).add(int(d["Port"]))
        records = _records(db, account_id)
    out = []
    for r in services:
        if region and r["region"] != region:
            continue
        try:
            d = json.loads(r["data"])
        except ValueError:
            continue
        arns = d.get("NetworkLoadBalancerArns") or d.get("GatewayLoadBalancerArns") or []
        lb = next((balancers[a] for a in arns if a in balancers), None)
        lb_data = json.loads(lb["data"]) if lb else {}
        dns = d.get("PrivateDnsName") or lb_data.get("DNSName") or next(iter(d.get("BaseEndpointDnsNames") or []), "")
        found = sorted({p for a in arns for p in ports.get(a, ())})
        vpc = (lb["vpc_id"] if lb else "") or lb_data.get("VpcId", "")
        hints = " ".join([_text(r["name"], r["data"]), _text(lb["name"], lb["data"]) if lb else "", vpc_text.get(vpc, "")])
        names = _names_for(records, d.get("ServiceName", ""), r["resource_id"], lb_data.get("DNSName", ""))
        out.append({"hints": hints, "record_names": names, "lb_dns": lb_data.get("DNSName", ""), "region": r["region"], "service_id": r["resource_id"], "endpoint_service_name": d.get("ServiceId") or r["resource_id"] or d.get("ServiceName", "").rsplit(".", 1)[-1],
                    "service_full_name": d.get("ServiceName", ""),
                    "vpc_id": (lb["vpc_id"] if lb else "") or lb_data.get("VpcId", ""), "dns_name": ", ".join(names) or dns,
                    "private_dns_name": d.get("PrivateDnsName", ""), "ports": found})
    return out


def destination(dest, env):
    """One shared service for one environment: its nonp or prod account in AWS Inventory (dev and stage: nonp, MTF and
    prod: prod), and what the inventory holds for that account (VPC endpoint services with VPC, DNS name, ports, name)."""
    from app.bmchelix import inventory

    profile = profile_of(dest, env)
    base = {"service": dest["name"], "name": dest["name"], "env": env, "profile": profile, "account_id": ""}
    if not profile:
        return {**base, "note": f"No profile base set for {dest['name']}."}
    known = next((a for a in inventory.aws_accounts()["accounts"] if (a.get("profile") or "").lower() == profile.lower()), None)
    if known is None:
        return {**base, "endpoints": [], "note": f"{profile} is not in AWS Inventory."}
    account = known["account_id"]
    found = endpoint_services(account, "")
    found_all = found
    pinned = (dest.get("vpcs") or {}).get(env, "")
    why = ""
    if found and pinned:  # a VPC set for this environment wins over guessing from names
        found = [e for e in found if e["vpc_id"] == pinned]
        why = "" if found else f"{pinned} is set for {env} but has no VPC endpoint service in {profile}."
    elif found:
        found, why = for_env(found, env)
    if found and any(e.get("record_names") for e in found):  # the services with a DNS name are the ones in use
        found = [e for e in found if e.get("record_names")]
    with_service = {e["vpc_id"] for e in found_all or []}
    out = {**base, "account_id": account, "account_name": known.get("name") or profile, "region": (known.get("regions") or [""])[0],
           "endpoints": found or [], "pinned": pinned,
           "vpc_options": [{"vpc_id": v["vpc_id"], "name": v["name"], "region": v["region"], "has_service": v["vpc_id"] in with_service}
                           for v in inventory.aws_networks(account)]}
    if found is None:
        out["note"] = "AWS Inventory has no database yet; sync it."
    elif not found_all:
        out["note"] = f"AWS Inventory has no VPC endpoint service for {profile}; sync that account."
    elif why:
        out["note"] = why
    return out


def source(project, env):
    aws = next((a for a in project.get("cloud_accounts", []) if a["env"] == env and a["cloud"] == "aws"), None)
    if not aws or not aws.get("account_id"):
        return {"env": env, "account_id": "", "vpc_id": "", "region": "", "note": "No AWS account set for this environment on the project."}
    return {"env": env, "account_id": aws["account_id"], "account_name": aws.get("account_name", ""), "vpc_id": aws.get("network_id", ""),
            "region": aws.get("region", "")}


def build(project):
    """Per destination and environment: the project's source and the destination; picked says whether the project
    picked a shared service of that name (Shared services involved)."""
    picked_names = []
    try:
        from app.bmchelix import inventory

        known = {s["slug"]: s["name"] for s in inventory.onprem_services()}
        picked_names = [known.get(s, s) for s in (project or {}).get("onprem_services") or []]
        picked_names += list((project or {}).get("onprem_services") or [])
    except Exception:  # noqa: BLE001
        pass
    out = []
    for dest in destinations():
        out.append({"key": dest["name"], "picked": bool(project) and matches(dest["name"], *picked_names),
                    "base": dest.get("base", ""), "vpcs": dest.get("vpcs") or {},
                    "envs": {env: {"source": source(project, env) if project else None, "destination": destination(dest, env)}
                             for env in catalog.ENVS}})
    return out


def _first(values):
    return ", ".join(dict.fromkeys(str(v) for v in values if v not in (None, "", [])))


def _lines(values):
    """Distinct values, one per line (a cell in the sheet holds one URL on each line)."""
    out = []
    for v in values:
        out += [x.strip() for x in str(v or "").replace("\n", ",").split(",") if x.strip()]
    return "\n".join(dict.fromkeys(out))


def workbook(project, env, services):
    """The connectivity workbook for one environment as .xlsx bytes. Sheet "Summary" lists every connectivity in one
    table; sheet "AWS account to account connecti…" has, for each shared service, a Connectivity heading, a Source table
    (account, VPC, region) and a Destination table (account, VPC, DNS name, ports, VPC endpoint service name)."""
    import io

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    label = catalog.ENV_LABELS.get(env, env)
    names = " & ".join(s["key"] for s in services)
    wb = Workbook()
    summary = wb.active
    summary.title = "Summary"
    ws = wb.create_sheet("AWS account to account connectivity"[:31])
    wb.active = 1
    ws.column_dimensions["A"].width = 4
    ws.column_dimensions["B"].width = 58
    ws.column_dimensions["C"].width = 52
    thin, thick = Side(style="thin"), Side(style="medium")
    ws.merge_cells("B1:C2")
    ws["B1"] = f"AWS VPC to VPC connectivity (From {project['name']} VPC To {names} - {label})"
    ws["B1"].font = Font(bold=True, size=20, underline="single")
    ws["B1"].alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[1].height = 30
    ws.row_dimensions[2].height = 30
    row = 5
    rows_out = []

    def table(title, items):
        """A boxed table in columns B:C: a centred header over label/value rows, thin lines inside, a medium outline."""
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
            cell.number_format = "@"  # account numbers and ports stay text
            cell.font = Font(size=14)
            cell.alignment = Alignment(horizontal="left", wrap_text=True)
            row += 1
        for r in range(top, last + 1):
            for c in (2, 3):
                ws.cell(r, c).border = Border(left=thick if c == 2 else thin, right=thick if c == 3 else thin,
                                              top=thick if r == top else thin, bottom=thick if r == last else thin)

    for n, svc in enumerate(services, 1):
        e = svc["envs"][env]
        src, dst = e["source"] or {}, e["destination"]
        eps = dst.get("endpoints") or []
        heading = f"Connectivity #{n} - {project['name']} {label} to {svc['key']} {'Prod' if ACCOUNT_OF_ENV[env] == 'prod' else 'Non P'}"
        ws.cell(row, 2, heading).fill = PatternFill("solid", fgColor="FFFF00")
        ws.cell(row, 2).font = Font(size=14)
        row += 1
        source_items = [("AWS account no,", src.get("account_id", "")), ("VPC id (env)", src.get("vpc_id", "")),
                        ("Region", str(src.get("region", "")).upper())]
        dest_items = [("AWS account no", dst.get("account_id", "")), ("VPC id (env)", _first(x["vpc_id"] for x in eps)),
                      ("DNS name/URL", _lines(x["dns_name"] for x in eps)),
                      ("Destination Ports", _first(p for x in eps for p in x["ports"])),
                      ("VPC endpoint service name", _first(x["endpoint_service_name"] for x in eps))]
        table("Source", source_items)
        row += 3  # the template leaves three empty rows between Source and Destination
        table("Destination", dest_items)
        row += 1
        rows_out.append([n, heading, *[v for _, v in source_items], *[v for _, v in dest_items]])

    head = ["#", "Connectivity", "Source account", "Source VPC", "Source region", "Destination account", "Destination VPC",
            "DNS name/URL", "Destination ports", "VPC endpoint service name"]
    summary.append(head)
    for r in rows_out:
        summary.append([str(v) if i else v for i, v in enumerate(r)])
    for cell in summary[1]:
        cell.font = Font(bold=True)
    for i, w in enumerate((5, 60, 18, 24, 14, 18, 24, 44, 16, 32), 1):
        summary.column_dimensions[chr(64 + i)].width = w
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
