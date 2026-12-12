"""Ingress and egress on-prem scope. A project lists, per direction, the on-prem services and zones it needs; a use case
named "Ingress: ..." reads the ingress list, "Egress: ..." the egress list, any other one that reaches on-prem both."""


def of(use_case):
    name = str((use_case or {}).get("name") or "").strip().lower()
    return "ingress" if name.startswith("ingress") else "egress" if name.startswith("egress") else "both"


def clean(value):
    value = value if isinstance(value, dict) else {}
    services = [str(s) for s in value.get("services") or [] if s]
    zones = [{"site": z["site"], "zone": z["zone"]} for z in value.get("zones") or [] if isinstance(z, dict) and z.get("site") and z.get("zone")]
    return {"services": list(dict.fromkeys(services)), "zones": [dict(t) for t in dict.fromkeys(tuple(z.items()) for z in zones)]}


def union(*lists):
    out = {"services": [], "zones": []}
    for item in lists:
        item = clean(item)
        out["services"] += [s for s in item["services"] if s not in out["services"]]
        out["zones"] += [z for z in item["zones"] if z not in out["zones"]]
    return out


def relevant(project, use_case):
    """The on-prem services and zones this use case reads: the matching direction's list (both for a use case with no direction).
    A project saved before the two lists existed falls back to its single list."""
    if "ingress" not in project and "egress" not in project:
        return {"services": list(project.get("onprem_services") or []), "zones": list(project.get("zones") or [])}
    way = of(use_case)
    return union(*[project.get(k) for k in ("ingress", "egress") if way in (k, "both")])
