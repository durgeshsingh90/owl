"""Source and destination of a project's connection to a shared service in AWS (SPM, SAS, ...), for one environment.

Source: the project's own AWS account for that environment (account number, VPC, region), as saved with the project.
Destination: the Shared Services AWS service (its account for that environment), and what AWS Inventory holds for that
account: the VPC endpoint service the project connects to (its name), the VPC behind it, its DNS name and its port.
Everything is read; nothing is written, and nothing here calls AWS.
"""
import json
import re
import sqlite3
from contextlib import closing

from app.bmchelix import catalog

KEY = "shared_destinations"  # [{name, accounts: {env: account_id}}], saved in BMC Helix's settings


def matches(key, *names):
    """True when a destination's name is one of the names, or a word of one (spm in "Mc SPM service")."""
    pattern = re.compile(rf"(?<![a-z0-9]){re.escape(str(key).lower())}(?![a-z0-9])")
    return bool(str(key).strip()) and any(pattern.search(str(n or "").lower()) for n in names)


def destinations():
    from app.bmchelix import store

    value = store.settings().get(KEY) or []
    return value if isinstance(value, list) else []


def clean(items):
    """The destinations as saved: a name and, per environment, an AWS account number from AWS Inventory (or none)."""
    out, seen = [], set()
    for item in items or []:
        name = " ".join(str(item.get("name", "")).split())[:60]
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        out.append({"name": name, "accounts": {e: str((item.get("accounts") or {}).get(e, "")).strip()
                                               for e in catalog.ENVS if re.fullmatch(r"\d{12}", str((item.get("accounts") or {}).get(e, "")).strip())}})
    return out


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


def _endpoint_services(db, account_id, region):
    with closing(db):
        services = db.execute("SELECT region, resource_id, name, data FROM resources WHERE account_id = ? AND type = 'ec2/vpc_endpoint_services' "
                              "ORDER BY region, resource_id", (account_id,)).fetchall()
        balancers = {r["arn"]: r for r in db.execute(
            "SELECT arn, vpc_id, data FROM resources WHERE account_id = ? AND type = 'elbv2/load_balancers'", (account_id,))}
        ports = {}
        for r in db.execute("SELECT data FROM resources WHERE account_id = ? AND type = 'elbv2/listeners'", (account_id,)):
            try:
                d = json.loads(r["data"])
            except ValueError:
                continue
            if d.get("LoadBalancerArn") and d.get("Port"):
                ports.setdefault(d["LoadBalancerArn"], set()).add(int(d["Port"]))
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
        out.append({"region": r["region"], "service_id": r["resource_id"], "endpoint_service_name": d.get("ServiceName", ""),
                    "vpc_id": (lb["vpc_id"] if lb else "") or lb_data.get("VpcId", ""), "dns_name": dns,
                    "private_dns_name": d.get("PrivateDnsName", ""), "ports": found})
    return out


def destination(dest, env):
    """One destination for one environment: the AWS account picked for it, and what AWS Inventory holds for that
    account (its VPC endpoint services with VPC, DNS name, ports and service name)."""
    from app.bmchelix import inventory

    account = (dest.get("accounts") or {}).get(env, "")
    base = {"service": dest["name"], "name": dest["name"], "env": env, "account_id": account}
    if not account:
        return {**base, "note": f"No AWS account picked for {catalog.ENV_LABELS.get(env, env)}."}
    known = inventory.aws_account(account)
    if known is None:
        return {**base, "endpoints": [], "note": f"Account {account} is not in AWS Inventory."}
    found = endpoint_services(account, "")
    out = {**base, "profile": known.get("profile", ""), "account_name": known.get("name", ""), "region": (known.get("regions") or [""])[0],
           "endpoints": found or []}
    if found is None:
        out["note"] = "AWS Inventory has no database yet; sync it."
    elif not found:
        out["note"] = f"AWS Inventory has no VPC endpoint service for {account}; sync that account."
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
                    "accounts": dest.get("accounts") or {},
                    "envs": {env: {"source": source(project, env) if project else None, "destination": destination(dest, env)}
                             for env in catalog.ENVS}})
    return out
