"""Source and destination of a project's connection to a shared service in AWS (SPM, SAS, ...), for one environment.

Source: the project's own AWS account for that environment (account number, VPC, region), as saved with the project.
Destination: the Shared Services AWS service (its account for that environment), and what AWS Inventory holds for that
account: the VPC endpoint service the project connects to (its name), the VPC behind it, its DNS name and its port.
Everything is read; nothing is written, and nothing here calls AWS.
"""
import json
import re
from contextlib import closing

from app import aws_config
from app.bmchelix import catalog

SERVICES = ("SPM", "SAS")


def matches(key, *names):
    """True when a service name or id holds the word key (spm, sas), not as a part of another word."""
    pattern = re.compile(rf"(?<![a-z0-9]){re.escape(key.lower())}(?![a-z0-9])")
    return any(pattern.search(str(n or "").lower()) for n in names)


def aws_services(key):
    """Shared Services AWS services that are the shared service `key`: [{slug, name, places}]."""
    from app.onprem import store as onprem

    out = []
    try:
        rows = onprem.services()
    except Exception:  # noqa: BLE001
        return out
    for s in rows:
        if s.get("platform") == "aws" and matches(key, s["slug"], s["name"]):
            full = onprem.service(s["slug"]) or {}
            out.append({"slug": s["slug"], "name": s["name"], "places": full.get("places") or []})
    return out


def env_of_place(place):
    word = place.get("env") or aws_config.split_name(place.get("profile") or "")[1]
    return aws_config.env_of(word) or (word if word in catalog.ENVS else "")


def endpoint_services(account_id, region=""):
    """The VPC endpoint services AWS Inventory holds for an account: name, VPC, DNS name, ports."""
    from app.bmchelix import inventory

    db, _ = inventory._aws_db()
    if db is None:
        return None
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


def destination(key, env):
    """One shared service's destination for one environment: the Shared Services account and its endpoint services."""
    services = aws_services(key)
    if not services:
        return {"service": key, "found": False, "note": f"No AWS service named {key} in Shared Services. Add it there first."}
    places = [(s, p) for s in services for p in s["places"] if env_of_place(p) == env]
    if not places:
        return {"service": key, "found": True, "slug": services[0]["slug"], "name": services[0]["name"],
                "note": f"{services[0]['name']} has no account for {catalog.ENV_LABELS.get(env, env)} in Shared Services."}
    service, place = places[0]
    account, region = place.get("account", ""), place.get("region", "")
    found = endpoint_services(account, "") if account else None
    out = {"service": key, "found": True, "slug": service["slug"], "name": service["name"], "env": env, "account_id": account,
           "profile": place.get("profile", ""), "region": region, "endpoints": found or []}
    if not account:
        out["note"] = "The account number is not known yet; read the AWS config again on the service."
    elif found is None:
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
    """Per shared service (SPM, SAS) and environment: the project's source and the destination; picked says whether the
    project picked that shared service (Shared services involved)."""
    picked_names = []
    try:
        from app.bmchelix import inventory

        known = {s["slug"]: s["name"] for s in inventory.onprem_services()}
        picked_names = [known.get(s, s) for s in (project or {}).get("onprem_services") or []]
        picked_names += list((project or {}).get("onprem_services") or [])
    except Exception:  # noqa: BLE001
        pass
    out = []
    for key in SERVICES:
        out.append({"key": key, "picked": bool(project) and matches(key, *picked_names),
                    "envs": {env: {"source": source(project, env) if project else None, "destination": destination(key, env)}
                             for env in catalog.ENVS}})
    return out
