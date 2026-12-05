"""Discovery: checks run from the machine OWL runs on (your laptop) and against the inventory.

Targets are hosts with a check kind: dns (resolve the name), tcp (open a connection to a port)
or route (traceroute). Nothing runs through a shell; hosts are validated and passed as single
arguments. Before a change, a failing connectivity test is often expected; it can be marked so
with a reason, which stays with the result.
"""

import ipaddress
import os
import platform
import re
import shutil
import socket
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout

from app.changepilot import inventory

KINDS = ("dns", "tcp", "route")
HOSTNAME = re.compile(r"^(?=.{1,253}$)([A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9])?)(\.[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9])?)*\.?$")
MAX_TARGETS = 25
DNS_TIMEOUT, TCP_TIMEOUT, ROUTE_TIMEOUT = 5, 5, 45


def valid_host(host):
    host = str(host or "").strip()
    if not host or host.startswith("-"):
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return bool(HOSTNAME.match(host))


def result(kind, name, ok, observed, command="", output=""):
    return {"kind": kind, "name": name, "status": "pass" if ok else "fail", "observed": observed,
            "command": command, "output": output[-6000:]}


def check_dns(host):
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(socket.getaddrinfo, host, None)
        try:
            addresses = sorted({a[4][0] for a in future.result(timeout=DNS_TIMEOUT)})
            return result("dns", f"DNS resolves {host}", True, ", ".join(addresses[:6]), f"resolve {host}", "\n".join(addresses))
        except FutureTimeout:
            return result("dns", f"DNS resolves {host}", False, f"No answer in {DNS_TIMEOUT}s", f"resolve {host}")
        except OSError as error:
            return result("dns", f"DNS resolves {host}", False, error.strerror or type(error).__name__, f"resolve {host}")


def check_tcp(host, port):
    started = time.monotonic()
    command = f"connect {host}:{port}"
    try:
        with socket.create_connection((host, int(port)), timeout=TCP_TIMEOUT) as conn:
            peer = conn.getpeername()[0]
        return result("tcp", f"Port {port} open on {host}", True, f"Connected to {peer} in {round((time.monotonic() - started) * 1000)} ms", command)
    except socket.timeout:
        return result("tcp", f"Port {port} open on {host}", False, f"Timed out after {TCP_TIMEOUT}s", command)
    except OSError as error:
        return result("tcp", f"Port {port} open on {host}", False, error.strerror or type(error).__name__, command)


def route_command(host):
    if platform.system() == "Windows":
        return ["tracert", "-d", "-h", "15", "-w", "1000", host]
    tool = shutil.which("traceroute") or "/usr/sbin/traceroute"
    return [tool, "-n", "-m", "15", "-w", "1", "-q", "1", host]


def check_route(host):
    args = route_command(host)
    command = " ".join(args)
    if platform.system() != "Windows" and not (shutil.which(args[0]) or os.path.exists(args[0])):
        return result("route", f"Route to {host}", False, "traceroute is not installed", command)
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=ROUTE_TIMEOUT)
    except subprocess.TimeoutExpired as error:
        out = (error.stdout or b"").decode(errors="replace") if isinstance(error.stdout, bytes) else (error.stdout or "")
        return result("route", f"Route to {host}", False, f"Stopped after {ROUTE_TIMEOUT}s", command, out)
    except OSError as error:
        return result("route", f"Route to {host}", False, error.strerror or type(error).__name__, command)
    hops = [line for line in done.stdout.splitlines() if re.match(r"^\s*\d+\s", line)]
    last = hops[-1].strip() if hops else ""
    reached = done.returncode == 0 and bool(hops) and "*" not in last.split()[1:2]
    observed = f"{len(hops)} hops" + (f", last: {last[:80]}" if last else "")
    return result("route", f"Route to {host}", reached, observed, command, done.stdout + done.stderr)


def run_target(target):
    host = target["host"].strip()
    if not valid_host(host):
        return result(target["kind"], f"{target['kind']} {host}", False, "Not a valid host name or IP address")
    if target["kind"] == "dns":
        return check_dns(host)
    if target["kind"] == "tcp":
        return check_tcp(host, target["port"])
    return check_route(host)


def inventory_checks(project, env):
    """What the AWS Inventory says about this environment's account and VPC."""
    out = []
    for account in project.get("cloud_accounts", []):
        if account["env"] != env or account["cloud"] != "aws" or not account["account_id"]:
            continue
        found = inventory.aws_account(account["account_id"])
        out.append(result("inventory", f"Account {account['account_id']} in AWS Inventory", found is not None,
                          (found["name"] or found["profile"]) if found else "Not in the inventory database"))
        if found and account["region"]:
            out.append(result("inventory", f"Region {account['region']} synced for the account", account["region"] in found["regions"],
                              ", ".join(found["regions"]) or "No regions"))
        if found and account["network_id"]:
            vpcs = {n["vpc_id"]: n for n in inventory.aws_networks(account["account_id"])}
            vpc = vpcs.get(account["network_id"])
            ok = vpc is not None and (not account["region"] or vpc["region"] == account["region"])
            out.append(result("inventory", f"VPC {account['network_id']} exists", ok,
                              f"{vpc['name'] or vpc['vpc_id']} in {vpc['region']}" if vpc else "Not found for this account"))
    return out


def run(project, env, targets):
    results = inventory_checks(project, env)
    with ThreadPoolExecutor(max_workers=6) as pool:
        results += list(pool.map(run_target, targets[:MAX_TARGETS]))
    return results
