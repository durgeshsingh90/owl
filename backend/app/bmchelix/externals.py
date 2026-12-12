"""The on-prem services a project reaches (its Egress list, e.g. API Gateway, AKMS, DCaaS attestation): for one
environment, each one's destination IPs and ports, read from its On-prem services data."""
import re

from app.bmchelix import direction, inventory

IP_KEYS = ("app_ip", "ip", "vip", "firewall_targets", "destination_ip", "destination_ips")
IPV4 = re.compile(r"^\d{1,3}(\.\d{1,3}){3}(/\d{1,2})?$")


def _leaf(path):
    return re.sub(r"\[\]$", "", str(path)).split(".")[-1].lower()


def _flat(values):
    for path, value in (values or {}).items():
        for item in (value if isinstance(value, list) else [value]):
            yield _leaf(path), str(item).strip()


def ports_of(values):
    out = []
    for leaf, item in _flat(values):
        if leaf in ("port", "ports", "listen_port", "listen_ports", "tcp_port", "tcp_ports", "destination_port", "destination_ports"):
            out += [p for p in re.findall(r"\d{1,5}", item) if 0 < int(p) < 65536]
    return list(dict.fromkeys(out))


def ips_of(values):
    out = []
    for leaf, item in _flat(values):
        if leaf in IP_KEYS and IPV4.match(item):
            out.append(item if "/" in item else f"{item}/32")
    return list(dict.fromkeys(out))


def for_env(project, env, use_case=None):
    """[{name, slug, ips, ports}] for the project's egress services in this environment, plus notes about what is missing."""
    names = {s["slug"]: s["name"] for s in inventory.onprem_services()}
    out, notes = [], []
    for slug in direction.clean((project or {}).get("egress"))["services"]:
        values = inventory.onprem_service_values(slug, env)
        name = names.get(slug, slug)
        if values is None:
            notes.append(f"Egress service {name} was not found in On-prem services or AWS Inventory.")
            continue
        ips, ports = ips_of(values), ports_of(values)
        if not ports:
            notes.append(f"{name} has no port in its {env} details; add one to its JSON.")
        if not ips:
            notes.append(f"{name} has no destination IP in its {env} details.")
        out.append({"slug": slug, "name": name, "ips": ips, "ports": ports})
    return out, notes


def line(item):
    """API Gateway: 10.139.10.170/32 TCP 18443;"""
    return f"{item['name']}: {', '.join(item['ips']) or '-'} TCP {', '.join(item['ports']) or '-'};"
