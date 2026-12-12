"""The values one environment's change is built from, and {placeholder} rendering.

The Excel cell map and the Smart IT field map both write templates such as
"{summary_env}" or "Account {account_id} in {region}"; render() fills them from context().
"""

import json
import re
from datetime import datetime

from app.bmchelix import catalog

PLACEHOLDER = re.compile(r"\{([a-z0-9_]+)\}")

# name: what it holds (shown in the UI next to the maps)
PLACEHOLDERS = {
    "project_name": "Project name", "project_code": "Project code (PRJ-0001)", "program_name": "Program name",
    "product_name": "Product name", "product_type": "Product type", "product_id": "Product ID", "product_uuid": "Product UUID",
    "use_case": "Use case code", "use_case_name": "Use case name", "reference": "Reference (Jira / request)", "jira_feature": "Jira feature number",
    "change_owner": "Change owner", "summary": "Project summary", "summary_env": "[ENV] summary",
    "description": "Project description", "description_env": "Description with this environment's accounts, zones and work items",
    "justification": "Business justification", "env": "dev / stage / mtf / prod", "env_label": "Dev / Stage / MTF / Prod",
    "env_upper": "DEV / STAGE / MTF / PROD", "account_id": "AWS account ID", "account_name": "AWS account name",
    "region": "AWS region", "vpc_id": "AWS VPC", "azure_subscription": "Azure subscription", "azure_region": "Azure region",
    "azure_vnet": "Azure VNet", "onprem_services": "Shared services' details for this environment (from On-prem services and AWS Inventory)",
    "onprem_zones": "On-prem zones (US Central EZ2, …)", "tech_assets": "Tech asset names",
    "tech_asset_ids": "Tech asset IDs", "tats": "TATs", "asset_owners": "Tech asset owners", "asset_uuids": "Tech asset UUIDs",
    "shared_services": "Names of the shared services picked (from On-prem services and AWS Inventory)", "change_class": "Planned change class", "window_start": "Window start (ISO)",
    "window_end": "Window end (ISO)", "window_start_smartit": "Window start in the Smart IT date format",
    "window_end_smartit": "Window end in the Smart IT date format", "work_items": "This environment's work items, one per line",
    "excel_path": "Path of the generated Excel (attachment)", "excel_filename": "File name of the generated Excel",
    "today": "Today's date (YYYY-MM-DD)",
}


def smartit_date(value, fmt):
    if not value:
        return ""
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).strftime(fmt)
    except ValueError:
        return value


def context(project, env, plan, use_case, settings, work_items=(), excel=None):
    label = catalog.ENV_LABELS[env]
    accounts = {a["cloud"]: a for a in project.get("cloud_accounts", []) if a["env"] == env}
    aws, azure = dict(accounts.get("aws", {})), accounts.get("azure", {})
    if aws.get("account_id"):
        # AWS Inventory is the source of truth: the account's name is read now, not the copy saved with the project.
        from app.bmchelix import inventory

        live = inventory.aws_account(aws["account_id"])
        if live:
            aws["account_name"] = live["name"] or live["profile"] or aws.get("account_name", "")
    window = (plan.get("windows") or {}).get(env, {})
    services, names = [], []
    from app.bmchelix import direction as _direction
    from app.bmchelix import inventory as _inventory

    known = {s["slug"]: s["name"] for s in _inventory.onprem_services()}
    scope = _direction.relevant(project, use_case)
    for slug in scope["services"]:
        names.append(known.get(slug, slug))
        found = _inventory.onprem_service_values(slug, env)
        if found:
            services.append(f"Shared service {slug}:\n" + "\n".join(
                f"- {path}: {', '.join(v) if isinstance(v, list) else v}" for path, v in found.items()))
    zones = ", ".join(f"{catalog.ZONES[z['site']]['label']} {z['zone']}" for z in scope["zones"] if z["site"] in catalog.ZONES)
    assets = project.get("tech_assets", [])
    items = [w["name"] for w in work_items if (w.get("envs") or {}).get(env, "needed") == "needed"]
    fmt = settings.get("smartit_date_format") or "%m/%d/%Y %I:%M %p"
    lines = [f"Environment: {label}"]
    if aws.get("account_id"):
        lines.append(f"AWS account: {aws['account_id']}{' (' + aws['account_name'] + ')' if aws.get('account_name') else ''}, "
                     f"region {aws.get('region') or '-'}, VPC {aws.get('network_id') or '-'}")
    if azure.get("account_id"):
        lines.append(f"Azure subscription: {azure['account_id']}, region {azure.get('region') or '-'}, VNet {azure.get('network_id') or '-'}")
    if zones:
        lines.append(f"On-prem zones: {zones}")
    if assets:
        lines.append("Tech assets: " + "; ".join(f"{a['name'] or a['asset_id']} (TAT {a['tat']})" for a in assets))
    lines.extend(services)
    if items:
        lines.append("Work items:\n" + "\n".join(f"- {i}" for i in items))
    description = str(project.get("description", "")).strip()
    values = {
        "project_name": project.get("name", ""), "project_code": project.get("code", ""),
        "program_name": project.get("program_name", ""), "product_name": project.get("product_name", ""),
        "product_type": project.get("product_type", ""), "product_id": project.get("product_id", ""),
        "product_uuid": project.get("product_uuid", ""), "use_case": project.get("use_case", ""),
        "use_case_name": use_case["name"] if use_case else "", "reference": project.get("reference", ""), "jira_feature": project.get("jira_feature", ""),
        "change_owner": project.get("change_owner", ""), "summary": project.get("summary", ""),
        "summary_env": f"[{label.upper()}] {project.get('summary', '')}".strip(),
        "description": description, "description_env": (description + "\n\n" if description else "") + "\n".join(lines),
        "justification": project.get("justification", ""), "env": env, "env_label": label, "env_upper": label.upper(),
        "account_id": aws.get("account_id", ""), "account_name": aws.get("account_name", ""), "region": aws.get("region", ""),
        "vpc_id": aws.get("network_id", ""), "azure_subscription": azure.get("account_id", ""),
        "azure_region": azure.get("region", ""), "azure_vnet": azure.get("network_id", ""), "onprem_zones": zones,
        "onprem_services": "\n".join(services),
        "tech_assets": ", ".join(a["name"] for a in assets if a["name"]),
        "tech_asset_ids": ", ".join(a["asset_id"] for a in assets if a["asset_id"]),
        "tats": ", ".join(a["tat"] for a in assets if a["tat"]),
        "asset_owners": ", ".join(sorted({a["owner"] for a in assets if a["owner"]})),
        "asset_uuids": ", ".join(a["uuid"] for a in assets if a["uuid"]),
        # The shared services picked (On-prem services and AWS Inventory), by name (the old fixed list is gone).
        "shared_services": ", ".join(names),
        "change_class": window.get("change_class", ""), "window_start": window.get("start", ""),
        "window_end": window.get("end", ""), "window_start_smartit": smartit_date(window.get("start", ""), fmt),
        "window_end_smartit": smartit_date(window.get("end", ""), fmt), "work_items": "\n".join(items),
        "excel_path": excel["path"] if excel else "", "excel_filename": excel["filename"] if excel else "",
        "today": datetime.now().date().isoformat(),
    }
    return {k: "" if v is None else str(v) for k, v in values.items()}


def render(template, values):
    """Fill {placeholders}; an unknown name stays as written so a typo is visible, not silently blank."""
    return PLACEHOLDER.sub(lambda m: values.get(m.group(1), m.group(0)), str(template or ""))


def unknown(template):
    return sorted({name for name in PLACEHOLDER.findall(str(template or "")) if name not in PLACEHOLDERS})


def plan_of(project):
    raw = project.get("plan") or "{}"
    return json.loads(raw) if isinstance(raw, str) else raw
