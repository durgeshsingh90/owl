"""What must be true before a change is raised for one project and environment.

Automatic checks cover the mistakes this app exists to stop: missing details, the wrong
account in the wrong environment, stale inventory, raising out of order, raising twice.
Rule-set rules that cannot be checked automatically yet are returned as a list to confirm.
"""

import json
import re

from app.bmchelix import catalog, direction, inventory, store

UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def words(text):
    return len(str(text or "").split())


def check(cid, name, ok, detail="", severity="block"):
    return {"id": cid, "name": name, "status": "pass" if ok else ("warn" if severity == "warn" else "fail"),
            "severity": severity, "detail": detail}


def project_checks(project, settings, use_case):
    out = []
    product = ("program_name", "product_name", "product_type", "product_id", "product_uuid")
    missing = [f.replace("_", " ") for f in product if not str(project.get(f, "")).strip()]
    out.append(check("P-01", "Program and product details complete", not missing,
                     "Missing: " + ", ".join(missing) if missing else ""))
    uuid = str(project.get("product_uuid", "")).strip()
    out.append(check("P-02", "Product UUID is a UUID", not uuid or bool(UUID.match(uuid)),
                     "" if not uuid or UUID.match(uuid) else f"'{uuid}' is not in UUID form", "warn"))
    assets = project.get("tech_assets") or []
    incomplete = [str(i + 1) for i, a in enumerate(assets)
                  if not all(str(a.get(k, "")).strip() for k in ("asset_id", "name", "owner", "uuid", "tat"))]
    out.append(check("P-03", "Tech assets listed with ID, name, owner, UUID and TAT",
                     bool(assets) and not incomplete,
                     "No tech assets" if not assets else ("Incomplete rows: " + ", ".join(incomplete) if incomplete else "")))
    limit = int(settings.get("summary_words", 80))
    n = words(project.get("summary"))
    out.append(check("P-04", f"Summary written, at most {limit} words", 0 < n <= limit,
                     f"{n} words" if n else "Empty"))
    out.append(check("P-05", "Description written", bool(str(project.get("description", "")).strip())))
    if not use_case:
        out.append(check("P-06", "Approved use case chosen", False, "No use case"))
    else:
        out.append(check("P-06", "Approved use case chosen", True, f"{use_case['code']} · {use_case['name']}"))
        if use_case["status"] != "approved":
            out.append(check("P-07", "Use case is approved", False, f"{use_case['code']} is {use_case['status']}", "warn"))
        if use_case["reaches_onprem"]:
            way = direction.of(use_case)
            out.append(check("P-08", f"On-prem {'zones' if way == 'both' else way + ' zones'} chosen", bool(direction.relevant(project, use_case)["zones"]),
                             f"This use case reaches on-prem; pick the {'' if way == 'both' else way + ' '}zones involved"))
    return out


def env_checks(project, env, settings, changes, use_case, extras=None):
    extras = extras or {}
    out = []
    results = (extras.get("discovery") or {}).get(env, [])
    if results:
        open_fails = [r for r in results if r["status"] == "fail" and not r["expected_reason"]]
        out.append(check("E-DISC", "Discovery checks pass or are marked expected", not open_fails,
                         "; ".join(r["name"] for r in open_fails[:4]) + (" …" if len(open_fails) > 4 else "")))
    else:
        out.append(check("E-DISC", "Discovery run for this environment", False, "Not run yet", "warn"))
    window = ((extras.get("plan") or {}).get("windows") or {}).get(env, {})
    out.append(check("E-WINDOW", "Change window planned", bool(window.get("start") and window.get("end")),
                     f"{window.get('start', '')} → {window.get('end', '')}" if window.get("start") else "Set it on the Plan tab", "warn"))
    prereqs = extras.get("prerequisites") or []
    pending = [p["text"] for p in prereqs if not p["done"]]
    if prereqs:
        out.append(check("E-PREREQ", "Prerequisites outside the change done", not pending, "; ".join(pending[:3]), "warn"))
    envs = project.get("envs") or []
    accounts = [a for a in project.get("cloud_accounts") or [] if a["env"] == env]
    for cloud in [c for c in project.get("clouds") or [] if c in ("aws", "azure")]:
        row = next((a for a in accounts if a["cloud"] == cloud), None)
        label = catalog.CLOUD_LABELS[cloud]
        ok = bool(row and row["account_id"].strip() and row["region"].strip())
        if ok:
            detail = f"{row['account_id']} · {row['region']}"
        elif row and row["account_id"].strip():
            detail = "Choose the region"
        else:
            # Accounts are created as the project moves on (often dev and stage first); this is expected.
            detail = (f"Not created yet. When the {catalog.ENV_LABELS[env]} account exists, add it to AWS Inventory and "
                      "choose it in Edit project." if cloud == "aws" else
                      f"Not created yet. Add the subscription in Edit project when it exists.")
        out.append(check(f"E-{cloud.upper()}", f"{label} account and region for {catalog.ENV_LABELS[env]}", ok, detail))
        if cloud == "aws" and ok:
            found = inventory.aws_account(row["account_id"].strip())
            if found is None:
                out.append(check("E-INV", "AWS account found in AWS Inventory", False,
                                 f"{row['account_id']} is not in the inventory"))
            else:
                age = found["age_days"]
                warn, block = int(settings.get("warn_days", 7)), int(settings.get("block_days", 30))
                if age is None:
                    out.append(check("E-FRESH", "AWS Inventory is recent", False, "Never synced"))
                elif age > block:
                    out.append(check("E-FRESH", "AWS Inventory is recent", False, f"Last sync {age} days ago (limit {block})"))
                else:
                    out.append(check("E-FRESH", "AWS Inventory is recent", age <= warn,
                                     f"Last sync {age} days ago", "warn"))
    # The same account used for two environments is the classic copy-paste mistake.
    others = {(a["cloud"], a["account_id"].strip()): a["env"] for a in project.get("cloud_accounts") or []
              if a["env"] != env and a["account_id"].strip()}
    clashes = [f"{a['account_id']} is also set for {catalog.ENV_LABELS.get(others[(a['cloud'], a['account_id'].strip())], '?')}"
               for a in accounts if (a["cloud"], a["account_id"].strip()) in others]
    out.append(check("E-LEAK", "Account not reused from another environment", not clashes, "; ".join(clashes)))
    located = {s["slug"]: s for s in inventory.onprem_services()}
    scope = direction.relevant(project, use_case)
    chosen = {(z["site"], z["zone"]) for z in scope["zones"]}
    for slug in scope["services"]:
        svc = located.get(slug)
        svc_zones = [(svc["site"], z) for z in svc.get("zones") or []] if svc else []
        if svc_zones:
            # A service in several zones (API Gateway: EZ1-EZ3) needs at least one of them in scope.
            hit = [z for _, z in svc_zones if (svc["site"], z) in chosen]
            out.append(check("E-SVC-ZONE", f"{slug} zone ({svc['location']}) is in the project's on-prem zones", bool(hit),
                             ", ".join(hit) if hit else f"Tick it under Scope › On-prem {direction.of(use_case)} zones" if direction.of(use_case) != "both" else "Tick it under Scope › On-prem zones"))
        values = inventory.onprem_service_values(slug, env)
        if values is None:
            out.append(check("E-SVC", f"Shared service {slug} in On-prem services or AWS Inventory", False, "Not found; upload its JSON, or mark its AWS accounts as shared"))
        else:
            out.append(check("E-SVC", f"Shared service {slug} has {catalog.ENV_LABELS[env]} details", bool(values),
                             f"{len(values)} values" if values else f"No {catalog.ENV_LABELS[env]} section in its latest JSON", "warn"))
    if use_case and use_case["reaches_onprem"]:
        files = {f["kind"] for f in inventory.onprem_files()}
        out.append(check("E-ONPREM", "On-prem data centre CIDRs uploaded", "dc_cidrs" in files,
                         "" if "dc_cidrs" in files else "Upload dc_cidrs JSON on Connections", "warn"))
    # Order: the previous environment in scope must be closed first.
    ordered = [e for e in catalog.ENVS if e in envs]
    index = ordered.index(env) if env in ordered else -1
    if index > 0:
        previous = ordered[index - 1]
        closed = any(c["env"] == previous and c["status"] == "closed" for c in changes)
        out.append(check("E-GATE", f"{catalog.ENV_LABELS[previous]} change closed first", closed,
                         "" if closed else f"Close the {catalog.ENV_LABELS[previous]} change before raising {catalog.ENV_LABELS[env]}"))
    open_ = [c for c in changes if c["env"] == env and c["status"] in catalog.OPEN_STATUSES]
    out.append(check("E-DUP", "No open change already raised for this environment", not open_,
                     ", ".join(c["crq"] for c in open_)))
    return out


def to_confirm(use_case):
    """Rule-set rules for this use case that are confirmed by the engineer, not checked automatically."""
    if not use_case:
        return []
    sets = json.loads(use_case["rule_sets"]) if isinstance(use_case["rule_sets"], str) else use_case["rule_sets"]
    if not sets:
        return []
    with store.connection() as db:
        marks = ",".join("?" * len(sets))
        rows = db.execute(
            f"SELECT r.*, s.name AS set_name FROM rules r JOIN rule_sets s ON s.id = r.set_id "
            f"WHERE r.set_id IN ({marks}) AND r.checked_at IN ('discovery','before_raise') ORDER BY s.position, r.position",
            sets,
        ).fetchall()
    return [dict(r) for r in rows]


def env_state(project, env, checks, changes):
    if env not in (project.get("envs") or []):
        return "out_of_scope"
    mine = [c for c in changes if c["env"] == env]
    if any(c["status"] == "closed" for c in mine):
        return "done"
    if any(c["status"] in catalog.OPEN_STATUSES for c in mine):
        return "raised"
    if any(c["id"] in ("E-AWS", "E-AZURE") and c["status"] == "fail" and c["detail"].startswith("Not created yet")
           for c in checks):
        return "waiting"  # the account for this environment does not exist yet; earlier ones can go ahead
    return "blocked" if any(c["status"] == "fail" for c in checks) else "ready"
