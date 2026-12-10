#!/usr/bin/env python3
"""Download every AWS resource of many accounts as JSON, using only the AWS CLI.

The commands it runs live in aws_commands.json; this file only runs them.
The accounts to scan are remembered in aws_accounts.json.

    python3 aws_inventory.py                                    # asks for account numbers; Enter = all saved
    python3 aws_inventory.py add prod-profile dev-profile      # remember accounts
    python3 aws_inventory.py add --all-profiles --match '^acme-' # every profile in ~/.aws/config that matches
    python3 aws_inventory.py config regions=us-east-1,eu-west-1  # or regions=all
    python3 aws_inventory.py sync                               # download / refresh everything
    python3 aws_inventory.py sync --profiles prod-profile --services ec2 elbv2 route53
    python3 aws_inventory.py changes --diff                     # what changed in the last sync
    python3 aws_inventory.py permissions                        # what each account had no permission for
    python3 aws_inventory.py permissions --retry prod-profile   # got the permission: try it on the next run

First every account is checked with `sts get-caller-identity`, all at once; the result is
printed and you confirm before anything else runs (sync --yes skips the question). An
account that cannot sign in is skipped. Inside an account every region runs in parallel,
and inside a region every resource type runs in its own worker (list, then the
per-resource detail calls), which appends each finished resource to a temporary
JSON-lines file; the files are then read back one resource at a time and saved, so a
region is never held in memory. Each resource gets its own file, then the account is
merged, again written piece by piece:

    inventory/<profile>-<account_id>.json                      the account merged: global + regions -> vpcs -> resources
    inventory/<account_id>/us-east-1/ec2/instances/<InstanceId>.json
    inventory/<account_id>/global/route53/hosted_zones/<zone>.json   records with nslookup answers
    inventory/<account_id>/_changelog.jsonl                    every change ever seen
    inventory/_runs/<run>/summary.json, changes.json, run.log
    inventory/_runs/live.json          the running (or last) sync's progress, for the OWL app
    inventory/_history/<run>/<account_id>/...                  previous versions of changed files

After each account, AWS's own lists (the Tagging API's tagged resources, and AWS
Config's resource counts where Config is on) are compared with what was downloaded;
anything the inventory lacks is in <account_id>/_coverage.json, in the merged file, and
summed up at the end of the run. Types that nothing in aws_commands.json covers are then
offered for adding (config add_commands=ask|yes|no) as Cloud Control commands
(cloudcontrol list-resources), after a backup to aws_commands.json.bak, and downloaded
right away for the accounts that have them.

A call that times out is tried once more; if it times out again it is saved as a
timeout (the type keeps its previous files, a detail becomes {"_error": "Timeout"}).
A daily sync lists only the types that had resources before, were never listed, failed
last time, or that AWS Config / the coverage check point to, plus a core of network, DNS
and IAM types ("daily" in aws_commands.json); types that were empty or had no permission
wait for the full sweep every full_sweep_days (or sync --sweep). Types and detail calls
that had no permission are remembered per account and skipped on every run, sweeps
included, until flagged with `permissions --retry` (or asked for with --services/--types). Detail calls are repeated
only for resources whose list entry changed, or once detail_refresh_hours have passed.

While it runs, one line is rewritten in place: a bar of list commands done out of the
total (the commands in aws_commands.json times regions times accounts, known up front),
accounts done, aws calls running, the rate, elapsed time (hh:mm:ss) and an ETA from the
rate of the last eta_window commands. No logs unless asked: `sync --logs` (or
`config logs=true`) shows log lines above the bar and writes _runs/<run>/run.log.
The last step writes what changed into one SQLite database, inventory/inventory.db
(aws_db.py; write_db=false turns it off), for SQL and for `aws_db.py search <text>`.
Each account's sync time is saved in aws_accounts.json with its average (last 10 runs).
Ctrl+C stops cleanly: finished accounts and regions are saved, nothing half done is
written; a second Ctrl+C quits at once. The OWL app's Stop writes inventory/_runs/stop, read as a Ctrl+C.
"""

import _thread
import argparse
import collections
import concurrent.futures as cf
import configparser
import datetime as dt
import hashlib
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path


HERE = Path(__file__).resolve().parent
COMMANDS_FILE = HERE / "aws_commands.json"
ACCOUNTS_FILE = HERE / "aws_accounts.json"

DEFAULT_SETTINGS = {
    "output_dir": "inventory",
    "regions": ["us-east-1"],
    "global_region": "us-east-1",
    "verify_ssl": False,
    "aws_cli": "aws",
    # Accounts synced at once. "auto": at least 4, and one more whenever the aws workers
    # have room; a number keeps it fixed.
    "account_workers": "auto",
    "region_workers": 4,
    "type_workers": 6,
    "detail_workers": 4,
    # aws processes running at once, across all accounts and regions. "auto" starts at 2 per
    # CPU core and adds or removes workers every few seconds by how busy this computer is;
    # a number keeps it fixed.
    "max_parallel_calls": "auto",
    "connect_timeout": 15,
    "read_timeout": 60,
    "call_timeout": 300,
    # A timed out call is tried this many more times before it is saved as a timeout.
    "timeout_retries": 1,
    "detail_refresh_hours": 24,
    "keep_history": True,
    "dns_lookup": True,
    # Only look up record names matching this regex, e.g. "\\.sep\\.?$". Empty: all names.
    "dns_match": "",
    "dns_workers": 8,
    "dns_timeout": 20,
    # How often the progress line is printed when the output is not a terminal.
    "status_seconds": 30,
    # The ETA uses the rate of the last this many list commands to finish.
    "eta_window": 10,
    # Show log lines and write _runs/<run>/run.log; off: only the progress line and a summary.
    "logs": False,
    # Resource types AWS lists that aws_commands.json does not cover: "ask" at the end of a
    # sync whether to add them (as Cloud Control commands) and download them, "yes", or "no".
    "add_commands": "ask",
    # Daily runs skip the types that were empty or had no permission before (see "daily" in
    # aws_commands.json); every full_sweep_days an account lists everything again.
    "smart_skip": True,
    # Last step of a sync: write what changed into one SQLite database (aws_db.py), in output_dir.
    "write_db": True,
    "db_file": "inventory.db",
    "full_sweep_days": 7,
}

# The profile may not read everything: these are skipped and saved as "no_permission".
PERMISSION_ERRORS = {
    "AccessDenied", "AccessDeniedException", "UnauthorizedOperation", "NotAuthorized",
    "AuthorizationError", "UnauthorizedException", "Forbidden", "ForbiddenException",
}
# The service or region is not available to this account: saved as "not_available".
UNAVAILABLE_ERRORS = {
    "AuthFailure", "OptInRequired", "SubscriptionRequiredException", "UnrecognizedClientException",
    "InvalidClientTokenId", "EndpointConnectionError", "UnsupportedOperation", "InvalidAction",
    "AWSOrganizationsNotInUseException", "InvalidAccessException", "NoSuchEntity",
}
NOT_FOUND_ERRORS = {"NoSuchEntity", "ResourceNotFoundException", "NotFoundException"}


def error_status(code):
    if code == "Timeout":
        return "timeout"
    if code in PERMISSION_ERRORS:
        return "no_permission"
    if code in UNAVAILABLE_ERRORS:
        return "not_available"
    return "error"

SG_ID = re.compile(r"\bsg-[0-9a-f]{8,17}\b")
SUBNET_ID = re.compile(r"\bsubnet-[0-9a-f]{8,17}\b")
VPC_KEYS = ("VpcId", "vpcId", "VPCId")

log = logging.getLogger("aws_inventory")


# ---------------------------------------------------------------------------- files

def utc_now():
    return dt.datetime.now(dt.timezone.utc)


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, sort_keys=True, default=str)
        f.write("\n")
    os.replace(tmp, path)


# The OWL app's Stop: it writes inventory/_runs/stop, read here as a Ctrl+C (Ctrl+Break cannot
# reach a sync started from a backend without its own console on Windows).
STOP_REQUESTED = threading.Event()
CALLS = set()  # the aws processes running now, ended at once on a stop request
CALLS_LOCK = threading.Lock()


def watch_stop_file(path):
    """Every second: when the stop file appears, end the aws calls in flight and raise Ctrl+C in
    the main thread; a second request is a second Ctrl+C (quit at once)."""
    while True:
        time.sleep(1)
        try:
            path.unlink()
        except OSError:
            continue
        STOP_REQUESTED.set()
        with CALLS_LOCK:
            calls = list(CALLS)
        for call in calls:
            try:
                call.kill()
            except OSError:
                pass
        _thread.interrupt_main()


def live_status(out, reset=False, **fields):
    """inventory/_runs/live.json: what the running sync is doing, for the OWL app to follow.
    reset: start a new one; else these fields are merged into it."""
    path = out / "_runs" / "live.json"
    status = {} if reset else (read_json(path, {}) or {})
    status.update(fields, updated=iso(utc_now()))
    try:
        write_json(path, status)
    except OSError:
        pass  # never stop a sync over its status file


def safe_name(value):
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value)).strip("_.") or "_"
    if name != value or len(name) > 150:
        name = name[:120] + "__" + hashlib.sha1(str(value).encode()).hexdigest()[:10]
    return name


def fill(args, values):
    """Replace {Field} placeholders in command arguments."""
    return [a.format_map(values) if "{" in a else a for a in args]


def load_accounts():
    data = read_json(ACCOUNTS_FILE, {}) or {}
    data["settings"] = {**DEFAULT_SETTINGS, **data.get("settings", {})}
    data.setdefault("accounts", {})
    return data


def load_commands():
    data = read_json(COMMANDS_FILE)
    if data is None:
        sys.exit(f"Missing {COMMANDS_FILE}")
    for r in data["resources"]:
        r.setdefault("scope", "regional")
        r.setdefault("details", [])
        r.setdefault("id", [])
        r["key"] = f"{r['service']}/{r['type']}"
        if isinstance(r["id"], str):
            r["id"] = [r["id"]]
    keys = {r["key"] for r in data["resources"]}
    for r in data["resources"]:
        if r.get("parent") and r["parent"] not in keys:
            sys.exit(f"{r['key']}: parent {r['parent']} is not in {COMMANDS_FILE.name}")
    return data


# ---------------------------------------------------------------------------- aws cli

class Stopped(Exception):
    """Ctrl+C was pressed: stop starting new work and save nothing half done."""


class AwsError(Exception):
    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message

    @classmethod
    def from_stderr(cls, stderr):
        lines = [l for l in stderr.strip().splitlines() if l.strip() and "Warning" not in l and "warnings.warn" not in l]
        text = lines[-1] if lines else stderr.strip()
        m = re.search(r"An error occurred \(([^)]+)\)", text)
        if m:
            return cls(m.group(1), text)
        if "Connect timeout" in text or "Read timeout" in text or "timed out" in text:
            return cls("Timeout", text)
        if "Could not connect to the endpoint" in text:
            return cls("EndpointConnectionError", text)
        if "could not be found" in text and "profile" in text:
            return cls("ProfileNotFound", text)
        if "Token" in text and ("expired" in text or "SSO" in text):
            return cls("TokenExpired", text)
        return cls("CliError", text)


class Aws:
    """Runs `aws <args>` for one profile and returns the parsed JSON output."""

    def __init__(self, profile, settings, gate, stop=None):
        self.profile = profile
        self.settings = settings
        self.gate = gate
        self.stop = stop
        # As in the login script that works in a terminal: old credentials or a CA bundle left in the environment must not
        # interfere with the profile's own SSO session.
        self.env = {k: v for k, v in os.environ.items()
                    if k not in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_CA_BUNDLE")}
        self.env.update({"AWS_PAGER": "", "PYTHONWARNINGS": "ignore"})
        self.env.setdefault("AWS_RETRY_MODE", "adaptive")
        self.env.setdefault("AWS_MAX_ATTEMPTS", "10")

    def __call__(self, args, region=None, query=None):
        s = self.settings
        # aws <service> <operation> ... --profile <profile> --no-verify-ssl, then the options the script needs.
        cmd = [s["aws_cli"], *args, "--profile", self.profile]
        if not s["verify_ssl"]:
            cmd.append("--no-verify-ssl")
        cmd += ["--output", "json", "--no-cli-pager",
                "--cli-connect-timeout", str(s["connect_timeout"]), "--cli-read-timeout", str(s["read_timeout"])]
        if region:
            cmd += ["--region", region]
        if query:
            cmd += ["--query", query]
        for attempt in range(s["timeout_retries"] + 1):
            try:
                return self.run(cmd)
            except AwsError as e:
                if e.code != "Timeout" or attempt == s["timeout_retries"]:
                    raise
                log.info("%s %s: timed out, trying again: %s", self.profile, region, " ".join(args))

    def run(self, cmd):
        log.debug("run %s", " ".join(cmd))
        with self.gate:
            if self.stop and self.stop.is_set():
                raise Stopped()
            p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env)
            with CALLS_LOCK:
                CALLS.add(p)
            try:
                stdout, stderr = p.communicate(timeout=self.settings["call_timeout"])
            except subprocess.TimeoutExpired:
                p.kill()
                p.communicate()
                raise AwsError("Timeout", f"no answer in {self.settings['call_timeout']}s")
            finally:
                with CALLS_LOCK:
                    CALLS.discard(p)
        if p.returncode != 0:
            # Ctrl+C reaches the aws processes too, often before the script sees it: their
            # failure is the stop, not an AWS error.
            interrupted = p.returncode in (130, -signal.SIGINT) or "KeyboardInterrupt" in stderr
            if interrupted or STOP_REQUESTED.is_set() or (self.stop and self.stop.is_set()):
                raise Stopped()
            raise AwsError.from_stderr(stderr)
        out = stdout.strip()
        return json.loads(out) if out else None


class Gate:
    """How many aws processes may run at once; the limit can change during the run."""

    def __init__(self, limit):
        self.cond = threading.Condition()
        self.limit = limit
        self.active = 0

    def __enter__(self):
        with self.cond:
            while self.active >= self.limit:
                self.cond.wait()
            self.active += 1

    def __exit__(self, *exc):
        with self.cond:
            self.active -= 1
            self.cond.notify()

    def set_limit(self, limit):
        with self.cond:
            self.limit = limit
            self.cond.notify_all()


def worker_limits(settings):
    """(start, lowest, highest) number of aws processes at once, and whether it adapts."""
    value = settings["max_parallel_calls"]
    if str(value).isdigit():
        return int(value), int(value), int(value), False
    cores = os.cpu_count() or 4
    try:
        memory = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, ValueError, OSError):
        memory = None
    highest = cores * 8
    if memory:
        highest = min(highest, memory // (150 * 2 ** 20))  # about 150 MB per aws process
    highest = max(4, min(highest, 160))
    return min(cores * 2, highest), 4, highest, True


class Tuner:
    """Every few seconds: more workers while the computer has room and all are busy, fewer
    when it is busy (with this script or anything else)."""

    def __init__(self, gate, lowest, highest):
        self.gate, self.lowest, self.highest = gate, lowest, highest
        self.cores = os.cpu_count() or 4
        self.cpu = None  # 0..1 of all cores, for the progress line
        self.halt = threading.Event()
        try:
            import psutil  # optional: an instant reading instead of the 1-minute load average
            psutil.cpu_percent()
            self.psutil = psutil
        except ImportError:
            self.psutil = None
        self.thread = threading.Thread(target=self.loop, name="tuner", daemon=True)

    def reading(self):
        """(cpu busy 0..1, memory used 0..1 or None); None when this computer cannot tell."""
        if self.psutil:
            return self.psutil.cpu_percent() / 100, self.psutil.virtual_memory().percent / 100
        try:
            return os.getloadavg()[0] / self.cores, None
        except (AttributeError, OSError):
            return None, None

    def loop(self):
        while not self.halt.wait(5):
            cpu, memory = self.reading()
            self.cpu = cpu
            if cpu is None:
                continue
            limit = self.gate.limit
            if cpu > 0.9 or (memory or 0) > 0.9:
                limit = max(self.lowest, int(limit * 0.8))
            elif cpu < 0.7 and (memory or 0) < 0.8 and self.gate.active >= limit - 1:
                limit = min(self.highest, limit + max(2, self.cores // 2))
            if limit != self.gate.limit:
                log.debug("workers: %d -> %d (cpu %.0f%%)", self.gate.limit, limit, cpu * 100)
                self.gate.set_limit(limit)

    def start(self):
        if not self.psutil:  # psutil's first reading has nothing to compare with yet
            self.cpu = self.reading()[0]
        self.thread.start()

    def stop(self):
        self.halt.set()


def run_named(aws, commands, name, region=None):
    c = commands["account"][name]
    return aws(c["command"], region, c.get("query"))


# ---------------------------------------------------------------------------- change detection

def canonical(obj, volatile):
    """The resource as compared between syncs: volatile fields dropped, list order ignored."""
    if isinstance(obj, dict):
        return {k: canonical(v, volatile) for k, v in obj.items() if k not in volatile}
    if isinstance(obj, list):
        items = [canonical(v, volatile) for v in obj]
        return sorted(items, key=lambda v: json.dumps(v, sort_keys=True, default=str))
    return obj


def digest(obj, volatile=()):
    text = json.dumps(canonical(obj, volatile), sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()


def json_diff(old, new, path="", out=None, limit=200):
    out = [] if out is None else out
    if len(out) >= limit:
        return out
    if isinstance(old, dict) and isinstance(new, dict):
        for k in sorted(set(old) | set(new), key=str):
            p = f"{path}.{k}" if path else str(k)
            if k not in old:
                out.append({"path": p, "op": "added", "new": new[k]})
            elif k not in new:
                out.append({"path": p, "op": "removed", "old": old[k]})
            else:
                json_diff(old[k], new[k], p, out, limit)
    elif isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
        for i, (a, b) in enumerate(zip(old, new)):
            json_diff(a, b, f"{path}[{i}]", out, limit)
    elif old != new:
        out.append({"path": path, "op": "changed", "old": old, "new": new})
    return out


def parse_embedded_json(obj):
    """Policies come back as JSON strings; store them as JSON."""
    if isinstance(obj, str) and obj[:1] in "{[" and obj[-1:] in "}]":
        try:
            return parse_embedded_json(json.loads(obj))
        except ValueError:
            return obj
    if isinstance(obj, dict):
        return {k: parse_embedded_json(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [parse_embedded_json(v) for v in obj]
    return obj


# ---------------------------------------------------------------------------- inbound / outbound

def sg_rules(permissions):
    rules = []
    for p in permissions or []:
        proto = "all" if p.get("IpProtocol") == "-1" else p.get("IpProtocol")
        lo, hi = p.get("FromPort"), p.get("ToPort")
        ports = "all" if proto == "all" or lo is None or lo == -1 else (str(lo) if lo == hi else f"{lo}-{hi}")
        peers = (
            [("cidr", r.get("CidrIp"), r) for r in p.get("IpRanges", [])]
            + [("cidr6", r.get("CidrIpv6"), r) for r in p.get("Ipv6Ranges", [])]
            + [("prefix_list", r.get("PrefixListId"), r) for r in p.get("PrefixListIds", [])]
            + [("security_group", "/".join(filter(None, [r.get("UserId"), r.get("GroupId")])), r) for r in p.get("UserIdGroupPairs", [])]
        )
        for kind, peer, r in peers:
            rules.append({"protocol": proto, "ports": ports, "peer_type": kind, "peer": peer, "description": r.get("Description")})
    return rules


def nacl_rules(entries, egress):
    rules = []
    for e in sorted(entries or [], key=lambda e: e.get("RuleNumber", 0)):
        if e.get("Egress") != egress:
            continue
        pr = e.get("PortRange") or {}
        ports = "all" if not pr else (str(pr.get("From")) if pr.get("From") == pr.get("To") else f"{pr.get('From')}-{pr.get('To')}")
        rules.append({
            "rule": e.get("RuleNumber"), "action": e.get("RuleAction"),
            "protocol": "all" if e.get("Protocol") == "-1" else e.get("Protocol"),
            "ports": ports, "cidr": e.get("CidrBlock") or e.get("Ipv6CidrBlock"),
        })
    return rules


def find_ids(obj, pattern, found):
    if isinstance(obj, str):
        found.update(pattern.findall(obj))
    elif isinstance(obj, dict):
        for v in obj.values():
            find_ids(v, pattern, found)
    elif isinstance(obj, list):
        for v in obj:
            find_ids(v, pattern, found)
    return found


def sg_rule_set(sg):
    return {"inbound": sg_rules(sg.get("IpPermissions")), "outbound": sg_rules(sg.get("IpPermissionsEgress"))}


def nacl_rule_set(acl):
    return {"inbound": nacl_rules(acl.get("Entries"), False), "outbound": nacl_rules(acl.get("Entries"), True)}


class NetworkIndex:
    """One region's security group, network ACL and route rules, to attach to the resources that use them.

    load(key) yields (id, resource) for that type, from this sync or else from disk. Only
    the rules are kept, not the resources.
    """

    def __init__(self, load):
        self.sgs = {rid: {"name": sg.get("GroupName"), **sg_rule_set(sg)} for rid, sg in load("ec2/security_groups")}
        self.subnets = {rid: {"vpc": s.get("VpcId"), "cidr": s.get("CidrBlock")} for rid, s in load("ec2/subnets")}
        self.subnet_nacl = {}
        for rid, acl in load("ec2/network_acls"):
            rules = {"id": acl.get("NetworkAclId", rid), **nacl_rule_set(acl)}
            for a in acl.get("Associations", []):
                self.subnet_nacl[a.get("SubnetId")] = rules
        self.subnet_rtb, self.main_rtb = {}, {}
        for rid, rtb in load("ec2/route_tables"):
            table = {"id": rtb.get("RouteTableId", rid), "routes": rtb.get("Routes", [])}
            for a in rtb.get("Associations", []):
                if a.get("Main"):
                    self.main_rtb[rtb.get("VpcId")] = table
                elif a.get("SubnetId"):
                    self.subnet_rtb[a["SubnetId"]] = table

    def attach(self, item):
        item.pop("_network", None)
        network = {}
        sg_ids = sorted(find_ids(item, SG_ID, set()) & set(self.sgs))
        if sg_ids:
            network["security_groups"] = [{"id": i, **self.sgs[i]} for i in sg_ids]
            network["inbound"] = [{"security_group": i, **r} for i in sg_ids for r in self.sgs[i]["inbound"]]
            network["outbound"] = [{"security_group": i, **r} for i in sg_ids for r in self.sgs[i]["outbound"]]
        subnet_ids = sorted(find_ids(item, SUBNET_ID, set()) & set(self.subnets))
        if subnet_ids:
            network["subnets"] = [{
                "id": s,
                "cidr": self.subnets[s]["cidr"],
                "network_acl": self.subnet_nacl.get(s),
                "route_table": self.subnet_rtb.get(s) or self.main_rtb.get(self.subnets[s]["vpc"]),
            } for s in subnet_ids]
        if network:
            item["_network"] = network


# ---------------------------------------------------------------------------- dns

def parse_nslookup(text):
    low = text.lower()
    if "timed out" in low or "no servers could be reached" in low:
        return {"status": "timeout"}
    if "nxdomain" in low or "non-existent domain" in low:
        return {"status": "nxdomain"}
    if "servfail" in low:
        return {"status": "servfail"}
    addresses, cnames, answer = [], [], False
    for line in text.splitlines():
        s = line.strip()
        if "canonical name =" in s:
            cnames.append(s.split("=", 1)[1].strip().rstrip("."))
        elif "has AAAA address" in s:
            addresses.append(s.rsplit(" ", 1)[1])
        elif s.startswith("Name:"):
            answer = True
        elif answer and s.startswith(("Address:", "Addresses:")):
            value = s.split(":", 1)[1].strip()
            if value:
                addresses.append(value)
        elif answer and line[:1].isspace() and re.fullmatch(r"[0-9A-Fa-f:.]+", s):
            addresses.append(s)  # Windows lists further addresses on their own lines
    if addresses or cnames:
        return {"status": "ok", "addresses": addresses, "cnames": cnames}
    return {"status": "no_answer"}


def lookup(run, name):
    cmd = fill(run.commands["dns_lookup"]["command"], {"name": name})
    result = {"status": "timeout"}
    for _ in range(run.settings["timeout_retries"] + 1):
        if run.stop.is_set():
            raise Stopped()
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=run.settings["dns_timeout"])
        except subprocess.TimeoutExpired:
            continue
        except FileNotFoundError:
            return {"status": "error", "error": f"{cmd[0]} not found"}
        result = parse_nslookup(p.stdout + p.stderr)
        if result["status"] != "timeout":
            return result
    return result


def add_dns_lookups(run, zones):
    """nslookup every A/AAAA/CNAME record name and save the answer next to the record."""
    cfg = run.commands["dns_lookup"]
    match = re.compile(run.settings["dns_match"]) if run.settings["dns_match"] else None
    wanted = []
    for zone in zones.values():
        for rec in (zone.get("_details") or {}).get(cfg["records_detail"]) or []:
            if not isinstance(rec, dict):
                continue
            rec.pop("_lookup", None)
            name = rec.get("Name", "").replace("\\052", "*").rstrip(".")
            if rec.get("Type") in cfg["record_types"] and name and "*" not in name and (not match or match.search(name + ".")):
                wanted.append((rec, name))
    names = sorted({n for _, n in wanted})
    with cf.ThreadPoolExecutor(run.settings["dns_workers"]) as pool:
        answers = dict(zip(names, pool.map(lambda n: lookup(run, n), names)))
    for rec, name in wanted:
        rec["_lookup"] = answers[name]
    if names:
        timeouts = sum(1 for a in answers.values() if a["status"] == "timeout")
        log.debug("dns: looked up %d name(s), %d timed out", len(names), timeouts)


# ---------------------------------------------------------------------------- sync

def hms(seconds):
    seconds = max(0, int(round(seconds)))
    return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


class Progress:
    """Two console lines, rewritten in place.

    List: list commands done out of the total (the commands in aws_commands.json times
    regions times accounts, known up front), accounts, aws workers and an ETA from the rate
    of the last eta_window commands.
    Save: the work after listing, one unit per resource saved (with its network rules and
    DNS answers) and per file read for the coverage check and the merged account file. Its
    total grows while listing goes on, so it is estimated (~) from the work per command so
    far; total ETA covers both. When the output is not a terminal (piped, cron), both lines
    are printed every status_seconds instead.
    """

    def __init__(self, settings, accounts_total, gate, tuner=None):
        self.lock = threading.RLock()
        self.total = 0
        self.done = 0
        self.window = collections.deque(maxlen=settings["eta_window"] + 1)
        self.work_total = 0
        self.work_done = 0
        self.samples = collections.deque()  # (time, work_done) over the last 5 minutes, for the save rate
        # Per account, for the OWL app's "Running now": list commands done/total, resources found and saved.
        self.per_account = collections.defaultdict(lambda: {"done": 0, "total": 0, "found": 0, "saved": 0})
        self.started = time.monotonic()
        self.accounts_total = accounts_total
        self.accounts_done = 0
        self.accounts_running = 0
        self.gate = gate
        self.tuner = tuner
        self.stopping = False
        self.tty = sys.stderr.isatty()
        if self.tty and os.name == "nt":
            os.system("")  # lets the Windows console move the cursor up (ANSI codes)
        self.every = 1 if self.tty else settings["status_seconds"]
        self.drawn = False
        self.status = None  # called with numbers() every 2s: the OWL app's live.json
        self.halt = threading.Event()
        self.thread = threading.Thread(target=self.loop, name="progress", daemon=True)

    def add_total(self, n, profile=None):
        with self.lock:
            self.total += n
            if profile:
                self.per_account[profile]["total"] += n

    def tick(self, profile=None):
        with self.lock:
            self.done += 1
            self.window.append(time.monotonic())
            if profile:
                self.per_account[profile]["done"] += 1

    def add_work(self, n, profile=None):
        with self.lock:
            self.work_total += n
            if profile:
                self.per_account[profile]["found"] += n

    def tick_work(self, n=1, profile=None):
        with self.lock:
            self.work_done += n
            if profile:
                self.per_account[profile]["saved"] += n

    def account_done(self):
        with self.lock:
            self.accounts_done += 1

    def numbers(self):
        """Where the run is: list and save done/total, ETAs (seconds, None while estimating)."""
        now = time.monotonic()
        total = max(self.total, self.done)
        listed = total and self.done >= total
        rate = None
        if len(self.window) >= 2 and self.window[-1] > self.window[0]:
            rate = (len(self.window) - 1) / (self.window[-1] - self.window[0])
        list_eta = 0 if listed else ((total - self.done) / rate if rate else None)

        self.samples.append((now, self.work_done))
        while len(self.samples) > 2 and self.samples[0][0] < now - 300:
            self.samples.popleft()
        (t0, w0), (t1, w1) = self.samples[0], self.samples[-1]
        work_rate = (w1 - w0) / (t1 - t0) if t1 > t0 and w1 > w0 else None
        # Work still to come from the commands not listed yet, at the work per command so far.
        future = 0 if listed or not self.done else round(self.work_total / self.done * (total - self.done))
        work_total = max(self.work_total + future, self.work_done)
        left = work_total - self.work_done
        save_eta = 0 if not left else (left / work_rate if work_rate else None)
        etas = [e for e in (list_eta, save_eta) if e is not None]
        return {"list": {"done": self.done, "total": total, "eta": list_eta},
                "save": {"done": self.work_done, "total": work_total, "estimated": not listed, "eta": save_eta},
                "eta": max(etas) if len(etas) == 2 or (etas and listed) else None, "elapsed": now - self.started,
                "accounts": {"done": self.accounts_done, "total": self.accounts_total, "running": self.accounts_running},
                "workers": {"active": self.gate.active, "limit": self.gate.limit}, "stopping": self.stopping}

    def lines(self):
        n = self.numbers()
        total, listed, list_eta = n["list"]["total"], not n["save"]["estimated"], n["list"]["eta"]
        work_total = n["save"]["total"]
        total_eta = hms(n["eta"]) if n["eta"] is not None else "estimating"

        list_text = (f"{self.done:,}/{total:,} {self.done / total if total else 0:5.0%}"
                     f"  accounts {self.accounts_done}/{self.accounts_total}"
                     f"  workers {self.gate.active}/{self.gate.limit}"
                     f"  ETA {hms(list_eta) if list_eta is not None else 'estimating'}")
        save_text = (f"{self.work_done:,}/{'' if listed else '~'}{work_total:,}"
                     f" {self.work_done / work_total if work_total else 0:5.0%}"
                     f"  elapsed {hms(n['elapsed'])}  total ETA {total_eta}"
                     + ("  stopping" if self.stopping else ""))
        columns = shutil.get_terminal_size((120, 20)).columns - 1
        size = max(10, min(32, columns - max(len(list_text), len(save_text)) - 9))

        def bar(share):
            filled = int(size * min(share, 1))
            return "[" + "#" * filled + "-" * (size - filled) + "]"

        return [(f"List  {bar(self.done / total if total else 0)}  {list_text}")[:columns],
                (f"Save  {bar(self.work_done / work_total if work_total else 0)}  {save_text}")[:columns]]

    def show(self):
        with self.lock:
            first, second = self.lines()
            if self.tty:
                up = "\x1b[1A" if self.drawn else ""  # back to the first of the two lines
                sys.stderr.write(f"{up}\r\x1b[2K{first}\n\r\x1b[2K{second}")
                self.drawn = True
            else:
                sys.stderr.write(f"{first}\n{second}\n")
            sys.stderr.flush()

    def print(self, text):
        """A message above the two lines (Ctrl+C, errors, logs when on)."""
        with self.lock:
            if self.tty and self.drawn:
                sys.stderr.write("\r\x1b[2K\x1b[1A\r\x1b[2K")
                self.drawn = False
            sys.stderr.write(text + "\n")
            if self.tty and self.thread.is_alive():
                self.show()
            sys.stderr.flush()

    def write_status(self):
        if self.status:
            with self.lock:
                numbers = self.numbers()
            self.status(numbers)

    def loop(self):
        ticks = 0
        while not self.halt.wait(1):
            ticks += 1
            if ticks % max(1, int(self.every)) == 0:
                self.show()
            if ticks % 2 == 0:
                self.write_status()

    def start(self):
        self.show()
        self.write_status()
        self.thread.start()

    def finish(self):
        self.halt.set()
        if self.thread.is_alive():
            self.thread.join()
        with self.lock:
            self.show()
            if self.tty:
                sys.stderr.write("\n")
                self.drawn = False
        self.write_status()


class ProgressHandler(logging.Handler):
    """Log lines go above the progress bar instead of through it."""

    def __init__(self, progress):
        super().__init__()
        self.progress = progress

    def emit(self, record):
        self.progress.print(self.format(record))


def sweep_due(run, account_id):
    """True when this account lists every type today: forced, filtered by --services/--types,
    skipping is off, or its last full sweep is full_sweep_days old."""
    if run.sweep or run.filtered or not run.settings["smart_skip"]:
        return True
    last = (read_json(run.out / account_id / "_account.json", {}) or {}).get("last_full_sweep")
    if not last:
        return True
    when = dt.datetime.strptime(last, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    return utc_now() - when >= dt.timedelta(days=run.settings["full_sweep_days"])


def coverage_hints(run, acct_dir):
    """{region: types} the last coverage check points to: AWS Config counted some, or a tagged
    resource of that type was missing from the inventory."""
    report = read_json(acct_dir / "_coverage.json") or {}
    cfg = run.commands.get("coverage", {})
    hints = {}

    def add(names, type_, region):
        for r in run.resources:
            if r["service"] in names and type_matches(r["type"], type_):
                hints.setdefault("global" if r["scope"] == "global" else region, set()).add(r["key"])

    for region, counts in (report.get("config_counts") or {}).items():
        for name, count in counts.items():
            if count and name.count("::") == 2:
                service, type_ = name.split("::")[1:]
                add(cfg.get("config_services", {}).get(service.lower(), [service.lower()]), type_, region)
    for kind, missed in (report.get("missed_types") or {}).items():
        service, type_ = kind.split(":", 1)
        for arn in missed.get("examples", []):
            add(cfg.get("arn_services", {}).get(service, [service]), type_, arn.split(":")[3] or "global")
    return hints


def account_plan(run, account_id, regions, retry=()):
    """What one account lists today: [(label, region, types)], the types skipped as empty, the
    types skipped for no permission, and whether it is a full sweep.

    A type that had no permission before is skipped, in sweeps too, until it is flagged with
    `permissions --retry` (retry: its keys, or "*") or asked for with --services/--types.
    Outside a sweep a type is listed when it is in daily.always_run, had resources before, was
    never listed, failed last time (timeout, error), or the last coverage check points to it;
    a child type brings its parent. The other (empty) types wait for the sweep.
    """
    g = run.settings["global_region"]
    scopes = []
    global_types = [r for r in run.resources if r["scope"] == "global"]
    regional_types = [r for r in run.resources if r["scope"] == "regional"]
    if global_types:
        scopes.append(("global", g, global_types))
    if regional_types:
        scopes += [(r, r, regional_types) for r in regions]
    sweep = sweep_due(run, account_id)
    acct_dir = run.out / account_id
    hints = {} if sweep else coverage_hints(run, acct_dir)
    always = set(run.commands.get("daily", {}).get("always_run", []))
    plan, empty, denied = [], 0, 0
    for label, region, rtypes in scopes:
        manifest = read_json(acct_dir / label / "_manifest.json", {}) or {}

        def blocked(key):
            """It, or a parent it needs, had no permission and is not flagged for retry."""
            while key:
                if ((manifest.get(key) or {}).get("status") == "no_permission" and not run.filtered
                        and "*" not in retry and key not in retry):
                    return True
                key = run.by_key[key].get("parent")
            return False

        def needed(key):
            entry = manifest.get(key)
            if sweep or key in always or key in hints.get(label, ()) or entry is None:
                return True
            # no_permission here means it is flagged for retry (blocked() let it through).
            return entry.get("count", 0) > 0 or entry.get("status") in ("timeout", "error", "no_permission")

        wanted = {rt["key"] for rt in rtypes if not blocked(rt["key"]) and needed(rt["key"])}
        for key in list(wanted):
            while run.by_key[key].get("parent"):
                key = run.by_key[key]["parent"]
                wanted.add(key)
        chosen = [rt for rt in rtypes if rt["key"] in wanted]
        no_permission = sum(1 for rt in rtypes if blocked(rt["key"]))
        denied += no_permission
        empty += len(rtypes) - len(chosen) - no_permission
        if chosen:
            plan.append((label, region, chosen))
    return plan, empty, denied, sweep


class Run:
    def __init__(self, data, commands, args):
        self.settings = data["settings"]
        self.commands = commands
        self.full = args.full
        self.started = utc_now()
        self.id = self.started.strftime("%Y%m%dT%H%M%SZ")
        self.out = (HERE / self.settings["output_dir"]).resolve()
        self.run_dir = self.out / "_runs" / self.id
        # Workers write what they fetch here, one resource per line, before it is saved.
        self.tmp = self.out / "_tmp" / self.id
        start, lowest, highest, auto = worker_limits(self.settings)
        self.gate = Gate(start)
        self.tuner = Tuner(self.gate, lowest, highest) if auto else None
        self.stop = threading.Event()
        self.volatile = set(commands.get("volatile_keys", []))
        self.lock = threading.Lock()
        self.changes = []
        self.seen_accounts = {}
        self.running = {}  # profile -> time.monotonic() when its sync started
        self.planned = {}  # profile -> list commands counted in the progress total
        self.cfn_types = None  # CloudFormation types Cloud Control can list, read once per run
        self.sweep = getattr(args, "sweep", False)
        self.filtered = bool(args.services or args.types)
        self.progress = None
        self.by_key = {r["key"]: r for r in commands["resources"]}

        keys = [r["key"] for r in commands["resources"]
                if (not args.services or r["service"] in args.services) and (not args.types or r["key"] in args.types)]
        # A child type needs its parent's resources, so the parent runs too.
        for k in list(keys):
            while self.by_key[k].get("parent") and self.by_key[k]["parent"] not in keys:
                k = self.by_key[k]["parent"]
                keys.append(k)
        self.resources = [r for r in commands["resources"] if r["key"] in keys]


def resource_id(item, rt):
    if rt.get("singleton"):
        return rt["type"]
    for f in rt["id"]:
        if item.get(f) not in (None, ""):
            return str(item[f])
    return hashlib.sha1(json.dumps(item, sort_keys=True, default=str).encode()).hexdigest()[:16]


def resource_arn(item):
    for k, v in item.items():
        if k.lower().endswith("arn") and isinstance(v, str) and v.startswith("arn:"):
            return v
    return None


def find_vpc_id(obj):
    """The first VpcId in the resource, nearest to the top."""
    queue = [obj]
    while queue:
        node = queue.pop(0)
        if isinstance(node, dict):
            for k in VPC_KEYS:
                if isinstance(node.get(k), str) and node[k].startswith("vpc-"):
                    return node[k]
            queue += [v for v in node.values() if isinstance(v, (dict, list))]
        elif isinstance(node, list):
            queue += [v for v in node if isinstance(v, (dict, list))]
    return None


def fetch_details(aws, rt, item, region, context, denied=None, note=None):
    """The resource's detail calls. denied: {detail: error code} this account had no permission
    for before, skipped and saved as before. note(detail, code or None): what each call did."""
    details = {}
    for d in rt["details"]:
        key = d["key"]
        if denied and key in denied:
            details[key] = {"_status": "no_permission", "_error": denied[key]}
            continue
        try:
            args = fill(d["command"], {**context, **item})
        except KeyError as e:
            details[key] = {"_error": f"missing field {e}"}
            continue
        try:
            details[key] = parse_embedded_json(aws(args, region, d.get("query")))
            outcome = None
        except AwsError as e:
            if e.code in d.get("ignore_errors", []) or e.code in NOT_FOUND_ERRORS:
                details[key] = None
                outcome = None
            else:
                (log.info if e.code == "Timeout" else log.debug)("%s %s %s detail %s: %s", aws.profile, region, rt["key"], key, e)
                details[key] = {"_status": error_status(e.code), "_error": e.code}
                outcome = e.code if error_status(e.code) == "no_permission" else "other"
        if note and outcome != "other":
            note(key, outcome)
    return details


def write_line(f, value):
    f.write(json.dumps(value, default=str) + "\n")


def read_lines(path):
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                yield json.loads(line)


def fetch_type(run, aws, account, region, rt, prev, parent_path, out_path, denied=None):
    """One worker: list one resource type (per parent for child types), fetch each resource's
    details, and append every finished resource to out_path (one JSON per line) at once.

    Only the resources still waiting for details are in memory. Returns the count and the
    detail calls this account has no permission for ({detail: error code}: denied before and
    not tried, or denied for every resource now). Raises AwsError when the list fails, so the
    previous files are kept.
    """
    acct_dir = run.out / account["account_id"]
    context = {"account_id": account["account_id"], "region": region}
    refresh = dt.timedelta(hours=run.settings["detail_refresh_hours"])
    now = iso(utc_now())

    def listed():
        if not rt.get("parent"):
            found = aws(fill(rt["command"], context), region, rt.get("query")) or []
            for r in found if isinstance(found, list) else [found]:
                yield None, r
            return
        for parent in read_lines(parent_path):
            try:
                found = aws(fill(rt["command"], {**context, **parent["item"]}), region, rt.get("query")) or []
            except AwsError as e:
                if e.code in NOT_FOUND_ERRORS:
                    continue
                raise
            for r in found if isinstance(found, list) else [found]:
                yield parent["id"], r

    def with_details(rid, item):
        old = prev.get(rid)
        if old and not run.full and old.get("list_hash") == digest(item, run.volatile) and old.get("detail_ts"):
            fetched = dt.datetime.strptime(old["detail_ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
            doc = read_json(acct_dir / old["file"]) if utc_now() - fetched < refresh else None
            if doc and "_details" in doc.get("resource", {}):
                item["_details"] = doc["resource"]["_details"]
                return {"id": rid, "detail_ts": old["detail_ts"], "item": item}
        item["_details"] = fetch_details(aws, rt, item, region, context, denied, note)
        return {"id": rid, "detail_ts": now, "item": item}

    calls, calls_lock = {}, threading.Lock()  # detail -> [allowed, denied, code]

    def note(key, code):
        with calls_lock:
            c = calls.setdefault(key, [0, 0, None])
            if code:
                c[1], c[2] = c[1] + 1, code
            else:
                c[0] += 1

    seen = set()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as out, cf.ThreadPoolExecutor(run.settings["detail_workers"]) as pool:
        waiting = set()

        def drain(until):
            nonlocal waiting
            while len(waiting) > until:
                done, waiting = cf.wait(waiting, return_when=cf.FIRST_COMPLETED)
                for f in done:
                    write_line(out, f.result())

        for pid, r in listed():
            item = parse_embedded_json(r) if isinstance(r, dict) else {"Id": r}
            if pid is not None:
                item["_parent_id"] = pid
            rid = resource_id(item, rt)
            if pid is not None:
                rid = f"{pid}/{rid}"
            while rid in seen:
                rid += "#"
            seen.add(rid)
            if rt["details"]:
                waiting.add(pool.submit(with_details, rid, item))
                drain(run.settings["detail_workers"] * 2)
            else:
                write_line(out, {"id": rid, "detail_ts": None, "item": item})
        drain(0)
    still_denied = dict(denied or {})
    for key, (allowed, refused, code) in calls.items():
        if allowed:
            still_denied.pop(key, None)
        elif refused:
            still_denied[key] = code
    return len(seen), still_denied


def save_resource(run, account, label, rt, rid, item, detail_ts, old, now, changes):
    """Write one resource's file if it changed; returns its manifest entry."""
    acct_dir = run.out / account["account_id"]
    key = rt["key"]
    base = {k: v for k, v in item.items() if k not in ("_details", "_network", "_rules")}
    h = digest(item, run.volatile)
    raw_hash = digest(item)
    rel = f"{label}/{rt['service']}/{rt['type']}/{safe_name(rid)}.json"
    path = acct_dir / rel
    entry = {"file": rel, "hash": h, "raw_hash": raw_hash, "list_hash": digest(base, run.volatile),
             "detail_ts": detail_ts, "last_seen": now,
             "last_changed": old.get("last_changed") if old else now}
    if old and old["hash"] == h and old.get("raw_hash") == raw_hash and path.exists():
        return entry
    change = None
    if not old:
        change = {"action": "added"}
    elif old["hash"] != h:
        old_doc = read_json(acct_dir / old["file"])
        change = {"action": "modified"}
        if old_doc:
            change["diff"] = json_diff(canonical(old_doc["resource"], run.volatile), canonical(item, run.volatile))
            archive(run, account, old["file"])
    # Same hash: only volatile fields (or a file deleted by hand) changed; save without reporting.
    if old and old["file"] != rel:
        (acct_dir / old["file"]).unlink(missing_ok=True)
    if change:
        entry["last_changed"] = now
        changes.append({"account_id": account["account_id"], "profile": account["profile"], "region": label,
                        "type": key, "id": rid, "file": rel, **change})
    write_json(path, {
        "_meta": {"account_id": account["account_id"], "account_alias": account.get("alias"),
                  "profile": account["profile"], "region": label, "service": rt["service"],
                  "type": rt["type"], "id": rid, "arn": resource_arn(item), "hash": h,
                  "last_changed": entry["last_changed"]},
        "resource": item,
    })
    return entry


def scan_scope(run, aws, account, label, region, rtypes):
    """Scan one region (or 'global') of one account; write changed files and the manifest.

    Every type runs in its own worker and streams into a temporary file; then the files are
    read back one resource at a time and saved. Ctrl+C (Stopped) leaves this region as it was.
    """
    acct_dir = run.out / account["account_id"]
    manifest_path = acct_dir / label / "_manifest.json"
    manifest = read_json(manifest_path, {})
    tmp = run.tmp / account["account_id"] / label
    try:
        done, errors, denials = {}, [], {}
        waiting, running = list(rtypes), {}
        # A child type starts once its parent's file is complete.
        with cf.ThreadPoolExecutor(run.settings["type_workers"]) as pool:
            while waiting or running:
                for rt in list(waiting):
                    parent = rt.get("parent")
                    if parent and parent not in done and parent not in {e["type"] for e in errors}:
                        continue
                    waiting.remove(rt)
                    if parent and parent not in done:
                        status = next(e["status"] for e in errors if e["type"] == parent)
                        errors.append({"scope": label, "type": rt["key"], "status": status, "code": "ParentFailed",
                                       "message": f"{parent} could not be listed"})
                        if run.progress:
                            run.progress.tick(account["profile"])
                        continue
                    if run.stop.is_set():
                        raise Stopped()
                    path = tmp / f"{rt['service']}__{rt['type']}.jsonl"
                    prev = manifest.get(rt["key"], {}).get("items", {})
                    retry = account.get("retry", set())
                    denied = {} if "*" in retry or rt["key"] in retry else manifest.get(rt["key"], {}).get("denied_details", {})
                    running[pool.submit(fetch_type, run, aws, account, rt.get("region", region), rt, prev,
                                        done.get(parent), path, denied)] = (rt, path)
                if not running:
                    continue
                finished, _ = cf.wait(running, return_when=cf.FIRST_COMPLETED)
                for f in finished:
                    rt, path = running.pop(f)
                    if run.progress and not isinstance(f.exception(), Stopped):
                        run.progress.tick(account["profile"])
                    try:
                        count, denials[rt["key"]] = f.result()
                        done[rt["key"]] = path
                        if run.progress:
                            run.progress.add_work(count, account["profile"])
                    except AwsError as e:
                        status = error_status(e.code)
                        errors.append({"scope": label, "type": rt["key"], "status": status, "code": e.code, "message": e.message[:500]})
                        # No permission is normal here: counted per account on screen, listed in run.log.
                        if status in ("no_permission", "not_available"):
                            log.debug("%s %s %s: %s, skipped (%s)", account["profile"], label, rt["key"], status, e.code)
                        else:
                            log.warning("%s %s %s: %s", account["profile"], label, rt["key"], e)
        if run.stop.is_set():
            raise Stopped()
        return save_scope(run, account, label, manifest, manifest_path, done, errors, denials)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def save_scope(run, account, label, manifest, manifest_path, done, errors, denials):
    acct_dir = run.out / account["account_id"]
    now = iso(utc_now())

    def load(key):
        if key in done:
            for line in read_lines(done[key]):
                yield line["id"], line["item"]
            return
        for rid, entry in manifest.get(key, {}).get("items", {}).items():
            doc = read_json(acct_dir / entry["file"])
            if doc:
                yield rid, doc["resource"]

    index = NetworkIndex(load) if label != "global" else None
    dns_key = run.commands.get("dns_lookup", {}).get("resource") if run.settings["dns_lookup"] else None
    changes = []
    for key, path in done.items():
        rt = run.by_key[key]
        prev = manifest.get(key, {}).get("items", {})
        entries = {}
        for line in read_lines(path):
            rid, item = line["id"], line["item"]
            if rt.get("network") == "sg":
                item["_rules"] = sg_rule_set(item)
            elif rt.get("network") == "nacl":
                item["_rules"] = nacl_rule_set(item)
            elif rt.get("network") == "attach" and index:
                index.attach(item)
            if key == dns_key:
                add_dns_lookups(run, {rid: item})
            entries[rid] = save_resource(run, account, label, rt, rid, item, line["detail_ts"], prev.get(rid), now, changes)
            if run.progress:
                run.progress.tick_work(profile=account["profile"])
        for rid in set(prev) - set(entries):
            archive(run, account, prev[rid]["file"])
            (acct_dir / prev[rid]["file"]).unlink(missing_ok=True)
            changes.append({"account_id": account["account_id"], "profile": account["profile"], "region": label,
                            "type": key, "id": rid, "file": prev[rid]["file"], "action": "removed"})
        manifest[key] = {"status": "ok", "last_run": now, "count": len(entries), "items": entries}
        if denials.get(key):
            manifest[key]["denied_details"] = denials[key]

    for e in errors:
        # A failed list keeps the previous files: nothing is reported as removed.
        manifest.setdefault(e["type"], {"items": {}})
        manifest[e["type"]].update({"status": e["status"], "error": e["code"], "last_error": now})

    write_json(manifest_path, manifest)
    counts = {k: v.get("count", 0) for k, v in manifest.items()}
    return changes, errors, counts


def archive(run, account, rel):
    if not run.settings["keep_history"]:
        return
    src = run.out / account["account_id"] / rel
    if src.exists():
        dst = run.out / "_history" / run.id / account["account_id"] / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def connectivity(aws, commands, region):
    """sts get-caller-identity: proves the profile can reach AWS before anything else runs."""
    try:
        ident = run_named(aws, commands, "identity", region)
        return {"status": "ok", "arn": ident.get("Arn"), "user_id": ident.get("UserId"), "account_id": ident["Account"],
                "checked_at": iso(utc_now())}
    except AwsError as e:
        return {"status": "timeout" if e.code == "Timeout" else "error", "error": e.code, "message": e.message[:500],
                "checked_at": iso(utc_now())}


def mark_unreachable(run, account_cfg, conn):
    """Keep the old data of a known account, marked as not reachable this time."""
    account_id = account_cfg.get("account_id")
    acct_dir = run.out / str(account_id)
    if account_id and (acct_dir / "_account.json").exists():
        write_json(acct_dir / "_account.json", {**read_json(acct_dir / "_account.json", {}), "connectivity": conn})
        build_account_inventory(acct_dir, run.by_key)


def scan_account(run, profile, account_cfg, conn):
    """Sync one account whose sign-in (conn) was already checked."""
    aws = Aws(profile, run.settings, run.gate, run.stop)
    result = {"profile": profile, "connectivity": conn, "added": 0, "modified": 0, "removed": 0, "errors": [],
              "no_permission": [], "timeout": [], "not_available": 0}
    account_id = conn["account_id"]
    result["account_id"] = account_id
    with run.lock:
        if account_id in run.seen_accounts:
            result["duplicate_of"] = run.seen_accounts[account_id]
            if run.progress:
                run.progress.add_total(-run.planned.get(profile, 0), profile)
            return result
        run.seen_accounts[account_id] = profile
        started = run.running[profile] = time.monotonic()
    g = run.settings["global_region"]
    counts, changes, stopped = {}, [], False
    log.info("Start %s (%s), usually takes %s", profile, account_id, fmt_seconds(account_cfg.get("avg_seconds")))
    try:
        try:
            alias = run_named(aws, run.commands, "alias", g)
        except AwsError:
            alias = None
        regions = account_cfg.get("regions") or run.settings["regions"]
        if regions == "all" or regions == ["all"]:
            regions = sorted(run_named(aws, run.commands, "regions", g) or [])
        retry = account_cfg.get("retry_permissions") or []
        account = {"profile": profile, "account_id": account_id, "alias": alias, "retry": set(retry)}
        scopes, result["skipped_types"], result["denied_skipped"], sweep = account_plan(run, account_id, regions, retry)
        result["sweep"] = sweep
        if run.progress:
            run.progress.add_total(sum(len(s[2]) for s in scopes) - run.planned.get(profile, 0), profile)

        with cf.ThreadPoolExecutor(run.settings["region_workers"]) as pool:
            futures = {pool.submit(scan_scope, run, aws, account, *s): s[0] for s in scopes}
            for f in cf.as_completed(futures):
                label = futures[f]
                try:
                    c, errs, counts[label] = f.result()
                except Stopped:
                    stopped = True
                    continue
                except Exception as e:
                    log.exception("%s %s failed", profile, label)
                    result["errors"].append({"scope": label, "code": type(e).__name__, "message": str(e)})
                    continue
                changes += c
                for e in errs:
                    if e["status"] == "not_available":
                        result["not_available"] += 1
                    elif e["status"] in ("no_permission", "timeout"):
                        result[e["status"]].append(f"{label} {e['type']}")
                    else:
                        result["errors"].append(e)
        if stopped:
            raise Stopped()
        result["coverage"] = check_coverage(run, aws, account, regions)
    except Stopped:
        # Regions that finished are saved; the account's summary files are left as they were.
        result["stopped"] = True
        log_changes(run, run.out / account_id, changes)
        return result
    finally:
        with run.lock:
            run.running.pop(profile, None)

    acct_dir = run.out / account_id
    old = read_json(acct_dir / "_account.json", {})
    write_json(acct_dir / "_account.json", {
        **old, "account_id": account_id, "alias": alias, "profile": profile, "connectivity": conn,
        "regions": regions, "last_sync": iso(run.started), "resource_counts": counts,
        "last_full_sweep": iso(run.started) if sweep and not run.filtered else old.get("last_full_sweep"),
    })
    log_changes(run, acct_dir, changes)
    for c in changes:
        result[c["action"]] += 1
    result["resources"] = sum(sum(c.values()) for c in counts.values())
    build_account_inventory(acct_dir, run.by_key, run.progress)
    result["seconds"] = round(time.monotonic() - started, 1)
    return result


def log_changes(run, acct_dir, changes):
    if not changes:
        return
    acct_dir.mkdir(parents=True, exist_ok=True)
    with open(acct_dir / "_changelog.jsonl", "a", encoding="utf-8") as f:
        for c in changes:
            f.write(json.dumps({"run": run.id, **{k: v for k, v in c.items() if k != "diff"}}, default=str) + "\n")
    with run.lock:
        run.changes += changes


# ---------------------------------------------------------------------------- coverage

ID_LIKE = re.compile(r"^[a-z][a-z0-9]*-[0-9A-Za-z]{6,}$")


def id_forms(value):
    """An ARN or id, and the short ids it ends with (".../i-123" -> "i-123", "...:function:f" -> "f")."""
    value = str(value)
    return {value, value.rstrip("/").split("/")[-1], value.split(":")[-1]}


def inventory_tokens(acct_dir, progress=None):
    """Every ARN and id the account's saved resources hold, read one file at a time."""
    tokens = set()
    manifests = [read_json(path, {}) or {} for path in acct_dir.glob("*/_manifest.json")]
    if progress:
        progress.add_work(sum(len(e.get("items", {})) for m in manifests for e in m.values()))

    def walk(obj):
        if isinstance(obj, str):
            if obj.startswith("arn:") or ID_LIKE.match(obj):
                tokens.update(id_forms(obj))
        elif isinstance(obj, dict):
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)

    for manifest in manifests:
        for entry in manifest.values():
            for rid, item in entry.get("items", {}).items():
                tokens.update(id_forms(rid))
                resource = (read_json(acct_dir / item["file"]) or {}).get("resource")
                if resource is not None:
                    walk(resource)
                if progress:
                    progress.tick_work()
    return tokens


def arn_type(arn):
    """service:type of an ARN, e.g. ec2:instance, elasticloadbalancing:loadbalancer, s3:bucket."""
    parts = arn.split(":", 5)
    if len(parts) < 6:
        return "unknown"
    service, resource = parts[2], parts[5]
    for sep in ("/", ":"):
        if sep in resource:
            return f"{service}:{resource.split(sep)[0]}"
    return f"{service}:" + {"s3": "bucket", "sns": "topic", "sqs": "queue"}.get(service, "resource")


def norm(name):
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def type_matches(ours, theirs):
    """Our type name (plural, snake_case) and AWS's (ARN or CloudFormation): instances ~ instance,
    db_instances ~ DBInstance, policies ~ ManagedPolicy, hosted_zones ~ hostedzone."""
    ours, theirs = norm(ours), norm(theirs)
    forms = {ours, ours[:-1] if ours.endswith("s") else ours, ours[:-2] if ours.endswith("es") else ours,
             ours[:-3] + "y" if ours.endswith("ies") else ours}
    return bool(theirs) and any(f == theirs or f.endswith(theirs) or theirs.endswith(f) for f in forms if f)


def cfn_type_list(run, aws):
    """CloudFormation resource types Cloud Control can list, cached for a week in inventory/_cfn_types.json."""
    with run.lock:
        if run.cfn_types is not None:
            return run.cfn_types
    path = run.out / "_cfn_types.json"
    cached = read_json(path)
    if cached and time.time() - cached.get("fetched", 0) < 7 * 24 * 3600:
        types = set(cached["types"])
    else:
        types = set()
        for c in run.commands["coverage"].get("cfn_types", []):
            try:
                types.update(aws(c["command"], run.settings["global_region"], c.get("query")) or [])
            except AwsError as e:
                log.info("cloudformation list-types: %s", e.code)
        if types:
            write_json(path, {"fetched": time.time(), "types": sorted(types)})
    with run.lock:
        run.cfn_types = types
    return types


def check_coverage(run, aws, account, regions):
    """Ask AWS for its own lists of the account's resources and note what the inventory lacks.

    Writes <account>/_coverage.json and returns a short summary for the run, including the
    CloudFormation types aws_commands.json does not cover that Cloud Control could list.
    """
    cfg = run.commands.get("coverage")
    if not cfg:
        return None
    acct_dir = run.out / account["account_id"]
    catalog = run.commands["resources"]
    arn_services, config_services = cfg.get("arn_services", {}), cfg.get("config_services", {})

    def covered(names, kind_type):
        return any(r["service"] in names and type_matches(r["type"], kind_type) for r in catalog)

    tokens = inventory_tokens(acct_dir, run.progress)
    # Types this account could not list (no permission, timeout, error) often explain a gap.
    skipped = sorted({key for path in acct_dir.glob("*/_manifest.json")
                      for key, entry in (read_json(path, {}) or {}).items()
                      if entry.get("status") in ("no_permission", "timeout", "error")})
    ignore = set(cfg.get("ignore_arn_types", []))
    ignore_config = [re.compile(p) for p in cfg.get("ignore_config_type_patterns", [])]
    missed, sources, config_types, config_counts = {}, {}, {}, {}
    for region in [run.settings["global_region"], *regions]:
        if region in sources:
            continue
        try:
            arns = aws(cfg["tagged"]["command"], region, cfg["tagged"].get("query")) or []
            sources[region] = {"tagged": len(arns)}
        except AwsError as e:
            sources[region] = {"tagged": error_status(e.code)}
            arns = []
        for arn in arns:
            kind = arn_type(arn)
            if kind not in ignore and not (id_forms(arn) & tokens):
                missed.setdefault(kind, set()).add(arn)
        try:
            counts = aws(cfg["config_counts"]["command"], region, cfg["config_counts"].get("query")) or []
            sources[region]["config"] = "on" if counts else "off"
        except AwsError as e:
            sources[region]["config"] = error_status(e.code)
            counts = []
        if counts:
            config_counts[region] = {c.get("resourceType", ""): c.get("count", 0) for c in counts}
        for c in counts:
            name = c.get("resourceType", "")
            if name.count("::") != 2 or any(p.search(name) for p in ignore_config):
                continue
            service, type_ = name.split("::")[1:]
            if not covered(config_services.get(service.lower(), [service.lower()]), type_):
                config_types[name] = config_types.get(name, 0) + c.get("count", 0)

    types = {}
    for kind, arns in sorted(missed.items(), key=lambda kv: -len(kv[1])):
        service, type_ = kind.split(":", 1)
        names = arn_services.get(service, [service])
        types[kind] = {
            "count": len(arns),
            "type_in_commands": covered(names, type_),
            # The likely reason first: a skipped type of the same kind.
            "skipped_types_of_service": sorted((k for k in skipped if k.split("/")[0] in names),
                                               key=lambda k: not type_matches(k.split("/")[1], type_)),
            "examples": sorted(arns)[:10],
        }

    # Types nothing covers: the CloudFormation name Cloud Control can list them by.
    wanted = set(config_types)
    for kind, t in types.items():
        if not t["type_in_commands"]:
            service, type_ = kind.split(":", 1)
            wanted.add((service, type_))
    suggested = []
    if wanted:
        cfn = cfn_type_list(run, aws)
        by_parts = {(norm(n.split("::")[1]), norm(n.split("::")[2])): n for n in cfn if n.count("::") == 2}
        for w in wanted:
            name = w if isinstance(w, str) else by_parts.get((norm(w[0]), norm(w[1])))
            if name in cfn:
                suggested.append(name)

    checked = any(isinstance(s.get("tagged"), int) or s.get("config") == "on" for s in sources.values())
    report = {
        "checked_at": iso(utc_now()),
        "checked": checked,
        "sources": sources,
        "missed": sum(t["count"] for t in types.values()),
        "missed_types": types,
        "config_types_not_in_commands": dict(sorted(config_types.items(), key=lambda kv: -kv[1])),
        "suggested_commands": sorted(set(suggested)),
        "config_counts": config_counts,
        "_help": "missed_types: resources AWS lists (tagged ones) that no saved resource matches. "
                 "type_in_commands true: aws_commands.json has that type, so the gap is usually a skipped list "
                 "(skipped_types_of_service: no permission, timeout, error). config_types_not_in_commands: types "
                 "AWS Config records that aws_commands.json does not cover. suggested_commands: the CloudFormation "
                 "types of the uncovered ones that Cloud Control can list; a sync offers to add them.",
    }
    write_json(acct_dir / "_coverage.json", report)
    return {"checked": checked, "missed": report["missed"],
            "types": {k: v["count"] for k, v in types.items()},
            "config_types": len(config_types), "suggested": report["suggested_commands"]}


def add_commands(cfn_types, cfg):
    """Append a Cloud Control entry per CloudFormation type to aws_commands.json (backup first).

    Returns the new resource keys. The file keeps its layout: one line per new entry.
    """
    text = COMMANDS_FILE.read_text()
    data = json.loads(text)
    existing = {r["service"] + "/" + r["type"] for r in data["resources"]}
    template = cfg["new_resource"]
    lines, keys = [], []
    for name in sorted(cfn_types):
        service, type_ = name.split("::")[1:]
        service = service.lower()
        type_ = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", type_).lower() + "s"
        key = f"{service}/{type_}"
        if key in existing:
            key, type_ = key + "_cc", type_ + "_cc"
        entry = {"service": service, "type": type_}
        if service in cfg.get("global_services", []):
            entry["scope"] = "global"
        entry.update({"command": fill(template["command"], {"cfn_type": name}), "query": template.get("query"),
                      "id": template["id"], "added": f"coverage {utc_now():%Y-%m-%d}"})
        lines.append("    " + json.dumps(entry))
        keys.append(key)
    end = text.rstrip().rfind("]")
    new_text = text[:end].rstrip() + ",\n" + ",\n".join(lines) + "\n  " + text[end:]
    json.loads(new_text)  # never write a broken file
    shutil.copy2(COMMANDS_FILE, COMMANDS_FILE.with_name(COMMANDS_FILE.name + ".bak"))
    COMMANDS_FILE.write_text(new_text)
    return keys


# ---------------------------------------------------------------------------- merged json

def inventory_path(acct_dir, profile):
    """The account's merged file: inventory/<profile>-<account number>.json."""
    return acct_dir.parent / f"{safe_name(profile)}-{acct_dir.name}.json"


def build_account_inventory(acct_dir, by_key, progress=None):
    """Merge every resource file of one account into inventory/<profile>-<account number>.json.

    {"account": {...}, "coverage": {what AWS lists that the inventory lacks}, "global": {service: {type: {id: resource}}},
     "regions": {region: {"vpcs": {vpc_id: {"vpc": {...}, service: {type: {id: resource}}}},
                          "outside_vpc": {service: {type: {id: resource}}},
                          "skipped": [{"type", "status": no_permission|timeout|error, "error", "at"}]}}}

    The layout is worked out from file paths first, then the file is written one resource
    at a time, so the account is never in memory as a whole.
    """
    tree = {"account": read_json(acct_dir / "_account.json", {}), "coverage": read_json(acct_dir / "_coverage.json"),
            "global": {}, "regions": {}}
    tick = progress.tick_work if progress else None
    if progress:
        # Each file is read once to write it; regional ones (but VPCs) once more to find their VPC.
        units = 0
        for path in acct_dir.glob("*/_manifest.json"):
            for key, entry in (read_json(path, {}) or {}).items():
                n = len(entry.get("items", {}))
                units += n if path.parent.name == "global" or key == "ec2/vpcs" else 2 * n
        progress.add_work(units)
    for manifest_path in sorted(acct_dir.glob("*/_manifest.json")):
        label = manifest_path.parent.name
        manifest = read_json(manifest_path, {})
        entries = {key: entry.get("items", {}) for key, entry in manifest.items()}
        if label == "global":
            section = tree["global"]
            for key, items in entries.items():
                service, type_ = key.split("/", 1)
                for rid, item in items.items():
                    section.setdefault(service, {}).setdefault(type_, {})[rid] = acct_dir / item["file"]
        else:
            section = tree["regions"].setdefault(label, {"vpcs": {}, "outside_vpc": {}})
            place_in_vpcs(section, acct_dir, entries, by_key, tick)
        skipped = [{"type": key, "status": e["status"], "error": e.get("error"), "at": e.get("last_error")}
                   for key, e in sorted(manifest.items()) if e.get("status") in ("no_permission", "timeout", "error")]
        if skipped:
            section["skipped"] = skipped
    path = inventory_path(acct_dir, tree["account"].get("profile") or "account")
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        write_value(f, tree, 0, tick)
        f.write("\n")
    os.replace(tmp, path)
    # A file under the account's old profile name (or the old inventory.json) is out of date.
    for stale in [*acct_dir.parent.glob(f"*-{acct_dir.name}.json"), acct_dir / "inventory.json"]:
        if stale != path and stale.exists():
            stale.unlink()


def write_value(f, value, depth, tick=None):
    """Write JSON piece by piece; a Path stands for that resource file's resource."""
    pad = "  " * depth
    if isinstance(value, Path):
        value = (read_json(value) or {}).get("resource")
        if tick:
            tick()
    elif isinstance(value, dict) and value and not all(isinstance(v, (str, int, float, bool, type(None))) for v in value.values()):
        f.write("{\n")
        items = sorted(value.items(), key=lambda kv: str(kv[0]))
        for i, (k, v) in enumerate(items):
            f.write(f"{pad}  {json.dumps(str(k))}: ")
            write_value(f, v, depth + 1, tick)
            f.write(",\n" if i < len(items) - 1 else "\n")
        f.write(pad + "}")
        return
    f.write(json.dumps(value, indent=2, sort_keys=True, default=str).replace("\n", "\n" + pad))


def place_in_vpcs(section, acct_dir, entries, by_key, tick=None):
    """Put each regional resource file under the VPC it belongs to.

    The VPC is the resource's own VpcId, else the VPC of a subnet or security group it
    uses, else its parent's VPC (an EKS node group follows its cluster).
    """
    def load(key):
        for rid, item in entries.get(key, {}).items():
            resource = (read_json(acct_dir / item["file"]) or {}).get("resource")
            if resource is not None:
                yield rid, resource

    subnet_vpc = {rid: r.get("VpcId") for rid, r in load("ec2/subnets")}
    sg_vpc = {rid: r.get("VpcId") for rid, r in load("ec2/security_groups")}

    def depth(key):
        n = 0
        while by_key.get(key, {}).get("parent"):
            key, n = by_key[key]["parent"], n + 1
        return n

    vpc_of = {}
    for key in sorted(entries, key=lambda k: (depth(k), k)):
        service, type_ = key.split("/", 1)
        parent = by_key.get(key, {}).get("parent")
        for rid, item in entries[key].items():
            path = acct_dir / item["file"]
            if key == "ec2/vpcs":
                section["vpcs"].setdefault(rid, {})["vpc"] = path
                continue
            resource = (read_json(path) or {}).get("resource")
            if tick:
                tick()
            if resource is None:
                continue
            vpc = find_vpc_id({k: v for k, v in resource.items() if k != "_network"})
            if not vpc:
                vpcs = {subnet_vpc[s] for s in find_ids(resource, SUBNET_ID, set()) if subnet_vpc.get(s)}
                vpcs |= {sg_vpc[s] for s in find_ids(resource, SG_ID, set()) if sg_vpc.get(s)}
                vpc = vpcs.pop() if len(vpcs) == 1 else None
            if not vpc and parent:
                vpc = vpc_of.get((parent, resource.get("_parent_id")))
            vpc_of[key, rid] = vpc
            target = section["vpcs"].setdefault(vpc, {}) if vpc else section["outside_vpc"]
            target.setdefault(service, {}).setdefault(type_, {})[rid] = path


# ---------------------------------------------------------------------------- commands

def setup_logging(logs, log_file=None, progress=None):
    """Off: only errors reach the screen. On: info above the progress line, everything in log_file."""
    log.setLevel(logging.DEBUG)
    console = ProgressHandler(progress) if progress else logging.StreamHandler()
    console.setLevel(logging.INFO if logs else logging.ERROR)
    console.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))
    log.addHandler(console)
    if log_file:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(log_file, encoding="utf-8")
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(threadName)s %(message)s"))
        log.addHandler(fh)


def cmd_add(args):
    data = load_accounts()
    settings, commands = data["settings"], load_commands()
    gate = Gate(worker_limits(settings)[0])
    profiles = list(args.profiles)
    if args.file:
        profiles += [l.strip() for l in Path(args.file).read_text().splitlines() if l.strip() and not l.startswith("#")]
    if args.all_profiles:
        c = commands["account"]["profiles"]["command"]
        p = subprocess.run([settings["aws_cli"], *c], capture_output=True, text=True)
        if p.returncode != 0:
            sys.exit(f"{' '.join(c)} failed: {p.stderr.strip()}")
        profiles += p.stdout.split()
    if args.match:
        profiles = [p for p in profiles if re.search(args.match, p)]
    profiles = list(dict.fromkeys(profiles))
    if not profiles:
        sys.exit("No profiles given.")

    def check(profile):
        if args.no_check:
            return profile, {"status": "not checked"}
        return profile, connectivity(Aws(profile, settings, gate), commands, settings["global_region"])

    with cf.ThreadPoolExecutor(worker_limits(settings)[0]) as pool:
        for profile, conn in pool.map(check, profiles):
            entry = data["accounts"].setdefault(profile, {"added": iso(utc_now())})
            entry["enabled"] = True
            if conn.get("account_id"):
                entry["account_id"] = conn["account_id"]
            if args.regions:
                entry["regions"] = "all" if args.regions == ["all"] else args.regions
            note = conn["status"] if conn["status"] in ("ok", "not checked") else f"WARNING {conn['status']}: {conn['message']}"
            print(f"{profile:40} {conn.get('account_id', ''):14} {note}")
    write_json(ACCOUNTS_FILE, data)
    print(f"{len(profiles)} profile(s) saved in {ACCOUNTS_FILE.name}")


def cmd_remove(args):
    data = load_accounts()
    for p in args.profiles:
        if data["accounts"].pop(p, None) is None:
            print(f"{p}: not in the list")
    write_json(ACCOUNTS_FILE, data)


def cmd_list(args):
    data = load_accounts()
    for p, a in sorted(data["accounts"].items()):
        regions = a.get("regions") or "(default)"
        took = f"avg {fmt_seconds(a['avg_seconds'])}" if a.get("avg_seconds") else ""
        print(f"{p:40} {a.get('account_id', '?'):14} {'enabled ' if a.get('enabled', True) else 'disabled'} {took:12} {regions}")
    average = f", average sync {fmt_seconds(data['average_seconds'])} per account" if data.get("average_seconds") else ""
    print(f"{len(data['accounts'])} account(s){average}. Default regions: {data['settings']['regions']}")


def cmd_enable(args, enabled):
    data = load_accounts()
    for p in args.profiles:
        if p in data["accounts"]:
            data["accounts"][p]["enabled"] = enabled
        else:
            print(f"{p}: not in the list")
    write_json(ACCOUNTS_FILE, data)


def cmd_config(args):
    data = load_accounts()
    for pair in args.pairs:
        key, _, value = pair.partition("=")
        if key not in DEFAULT_SETTINGS:
            sys.exit(f"Unknown setting {key}. Known: {', '.join(DEFAULT_SETTINGS)}")
        if key == "regions":
            data["settings"][key] = "all" if value == "all" else [r.strip() for r in value.split(",") if r.strip()]
        else:
            try:
                data["settings"][key] = json.loads(value)
            except ValueError:
                data["settings"][key] = value
    if args.pairs:
        write_json(ACCOUNTS_FILE, data)
    print(json.dumps(data["settings"], indent=2))


def cmd_catalog(args):
    for r in load_commands()["resources"]:
        where = r["scope"] + (f" ({r['region']})" if r.get("region") else "")
        parent = f"  per {r['parent']}" if r.get("parent") else ""
        print(f"{r['key']:48} {where:22} {' '.join(r['command'])}{parent}")


def fmt_seconds(seconds):
    if seconds is None:
        return "unknown"
    seconds = int(round(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60:02d}s"
    return f"{seconds // 3600}h {seconds % 3600 // 60:02d}m"


def check_accounts(settings, commands, accounts, profiles, unresolved):
    """sts get-caller-identity for every account at once. Prints a count and a line per
    account with a problem; returns (results, the profiles that can sign in, one per account)."""
    start = worker_limits(settings)[0]
    gate = Gate(start)
    stamp = lambda: dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{stamp()}] Checking sign-in for {len(profiles)} account(s)...", end=" ", flush=True)
    # A sign-in check that gets no answer must fail soon and say so, not hold the whole sync for the 5 minutes of a list call.
    quick = {**settings, "call_timeout": min(settings["call_timeout"], 60), "timeout_retries": min(settings["timeout_retries"], 1)}
    pool = cf.ThreadPoolExecutor(start)
    conns = {}
    try:
        futures = {pool.submit(connectivity, Aws(p, quick, gate), commands, settings["global_region"]): p for p in profiles}
        for i, f in enumerate(cf.as_completed(futures), 1):
            conns[futures[f]] = f.result()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    ready, owner, rows = [], {}, []
    for p in profiles:
        c, saved = conns[p], accounts[p].get("account_id")
        if c["status"] != "ok":
            label = "TIMEOUT" if c["status"] == "timeout" else "NO ACCESS" if c.get("error") in PERMISSION_ERRORS else "FAILED"
            rows.append((label, saved or "?", p, c.get("message", "")))
        elif c["account_id"] in owner:
            rows.append(("DUPLICATE", c["account_id"], p, f"same account as {owner[c['account_id']]}; skipped"))
        else:
            owner[c["account_id"]] = p
            ready.append(p)
            note = f"WARNING: saved as {saved}, signs in to {c['account_id']}" if saved and saved != c["account_id"] else c.get("arn") or ""
            rows.append(("OK", c["account_id"], p, note))
    rows += [("NO PROFILE", number, "-", "no profile found for this account number") for number in unresolved]
    problems = [r for r in rows if r[0] != "OK" or r[3].startswith("WARNING")]
    print(f"{len(ready)} OK" + (f", {len(rows) - len(ready)} not ready:" if len(rows) > len(ready) else
                                (":" if problems else ".")))
    for status, account, profile, note in sorted(problems, key=lambda r: (r[0], r[1])):
        print(f"  [{stamp()}] {status:10} {account:14} {profile:40} {note[:500]}")
    return conns, ready


def cmd_sync(args):
    """sync, with inventory/_runs/live.json telling the OWL app how far it is and how it ended."""
    out = (HERE / load_accounts()["settings"]["output_dir"]).resolve()
    earlier = []
    if getattr(args, "follow_up", False):  # the types the coverage check added: keep the main sync's result
        before = read_json(out / "_runs" / "live.json", {}) or {}
        earlier = before.get("earlier", []) + [{k: before.get(k) for k in ("run", "message")}]
    stop_file = out / "_runs" / "stop"
    stop_file.unlink(missing_ok=True)  # a request left from an earlier sync
    threading.Thread(target=watch_stop_file, args=(stop_file,), name="stop-file", daemon=True).start()
    live_status(out, reset=True, phase="sign-in", pid=os.getpid(), started=iso(utc_now()),
                command=["sync"] + [a for a in sys.argv[2:]], earlier=earlier,
                follow_up=bool(getattr(args, "follow_up", False)))
    code, message = 1, None
    try:
        code = sync(args, out)
    except KeyboardInterrupt:
        code = 130
        raise
    except SystemExit as e:
        code, message = (e.code, None) if isinstance(e.code, int) or e.code is None else (1, str(e.code))
        raise
    finally:
        fields = {"phase": "done" if not code else "stopped" if code == 130 else "failed",
                  "finished": iso(utc_now()), "code": code or 0}
        live_status(out, **fields, **({"message": message} if message else {}))
    return code


def sync(args, out):
    data = load_accounts()
    commands = load_commands()
    accounts = data["accounts"]
    if args.regions:
        data["settings"]["regions"] = "all" if args.regions == ["all"] else args.regions
    profiles = args.profiles or [p for p, a in accounts.items() if a.get("enabled", True)]
    missing = [p for p in profiles if p not in accounts]
    if missing:
        sys.exit(f"Not added yet (use `add`): {', '.join(missing)}")
    if not profiles:
        sys.exit("No accounts. Add some with: aws_inventory.py add <profile> ...")

    conns, ready = check_accounts(data["settings"], commands, accounts, profiles, getattr(args, "unresolved", []))
    if not ready:
        print("No account can sign in; nothing to sync.")
        live_status(out, message="No account can sign in; nothing to sync.")
        return 1
    if not args.yes and ask(f"Continue with {len(ready)} account(s)? [Y/n] ").lower() in ("n", "no"):
        print("Nothing synced.")
        return 0

    run = Run(data, commands, args)
    if not run.resources:
        sys.exit("No resource types match --services/--types.")
    logs = args.logs or run.settings["logs"]
    progress = run.progress = Progress(run.settings, len(ready), run.gate, run.tuner)
    def status(numbers):
        # The accounts syncing at the same time, each with its own progress.
        with run.lock:
            started = dict(run.running)
        now = time.monotonic()
        current = [{"profile": p, "seconds": round(now - t), "usual": accounts.get(p, {}).get("avg_seconds"),
                    **progress.per_account[p]} for p, t in sorted(started.items())]
        live_status(run.out, phase="sync", run=run.id, **numbers, current=current)
    progress.status = status
    setup_logging(logs, run.run_dir / "run.log" if logs else None, progress)
    for p in profiles:
        if conns[p]["status"] != "ok":
            mark_unreachable(run, accounts[p], conns[p])

    # The total is known up front; "all" regions are counted when the account starts.
    skipped_types, denied_types, sweeps = 0, 0, 0
    for p in ready:
        regions = accounts[p].get("regions") or run.settings["regions"]
        if regions in ("all", ["all"]):
            regions = read_json(run.out / conns[p]["account_id"] / "_account.json", {}).get("regions") or [
                f"unknown-{i}" for i in range(17)]
        plan, skipped, denied, sweep = account_plan(run, conns[p]["account_id"], regions,
                                                    accounts[p].get("retry_permissions") or [])
        run.planned[p] = sum(len(s[2]) for s in plan)
        skipped_types += skipped
        denied_types += denied
        sweeps += sweep
        progress.add_total(run.planned[p], p)

    def overall():
        """Average sync time over every account that has one."""
        known = [a["avg_seconds"] for a in accounts.values() if a.get("avg_seconds")]
        return sum(known) / len(known) if known else None

    results = {}
    t0 = time.monotonic()

    def finished(f, p):
        if f.cancelled():
            return
        try:
            r = f.result()
        except Exception as e:
            log.exception("%s failed", p)
            r = {"profile": p, "error": str(e)}
        results[p] = r
        progress.account_done()
        progress.accounts_running = sum(1 for other in futures if not other.done())
        n = f"[{len(results)}/{len(ready)}]"
        if r.get("stopped"):
            log.info("%s %s: stopped before it finished", n, p)
        elif r.get("error"):
            log.info("%s %s: %s", n, p, r["error"])
        elif r.get("duplicate_of"):
            log.info("%s %s: same account as profile %s, skipped", n, p, r["duplicate_of"])
        else:
            entry = accounts[p]
            entry["durations"] = (entry.get("durations", []) + [r["seconds"]])[-5:]
            entry["avg_seconds"] = round(sum(entry["durations"]) / len(entry["durations"]), 1)
            entry["last_seconds"] = r["seconds"]
            entry["account_id"] = r["account_id"]
            entry["last_sync"] = iso(run.started)
            entry.pop("retry_permissions", None)  # tried; what is still denied is remembered again
            data["average_seconds"] = round(overall(), 1)
            write_json(ACCOUNTS_FILE, data)  # durations survive a stop later in the run
            log.info("%s %s (%s): %d resources, +%d ~%d -%d, %d no permission, %d timeout, %d error(s) | took %s (its average %s)",
                     n, p, r["account_id"], r["resources"], r["added"], r["modified"], r["removed"],
                     len(r["no_permission"]), len(r["timeout"]), len(r["errors"]),
                     fmt_seconds(r["seconds"]), fmt_seconds(entry["avg_seconds"]))

    log.info("Sync %s: %d account(s), %d resource type(s), output %s", run.id, len(ready), len(run.resources), run.out)
    sys.stdout.flush()  # the sign-in lines first, then the progress lines (stderr)
    parts = [f"empty {skipped_types:,}"] * bool(skipped_types) + [f"no permission {denied_types:,}"] * bool(denied_types)
    skip_note = f", {skipped_types + denied_types:,} skipped ({', '.join(parts)})" if parts else ""
    sweep_note = (f", full sweep for {sweeps}" if sweeps and run.settings["smart_skip"] and not run.filtered else "")
    print(f"Syncing {len(ready)} account(s): {progress.total:,} list commands{skip_note}{sweep_note}. Ctrl+C to stop.",
          file=sys.stderr)
    if run.tuner:
        run.tuner.start()
    progress.start()
    fixed = str(run.settings["account_workers"]).isdigit()
    most = int(run.settings["account_workers"]) if fixed else max(4, min(len(ready), worker_limits(run.settings)[2]))
    pool = cf.ThreadPoolExecutor(most)
    waiting, futures, not_done, stopped = list(ready), {}, set(), False

    def launch():
        """Start accounts: up to the fixed number, or (auto) at least 4 and then one more per
        check while fewer than 3/4 of the aws workers are busy."""
        extra = 1
        while waiting and len(not_done) < most:
            if not fixed and len(not_done) >= 4:
                if not extra or run.gate.active >= run.gate.limit * 0.75:
                    break
                extra -= 1
            p = waiting.pop(0)
            f = pool.submit(scan_account, run, p, accounts[p], conns[p])
            futures[f] = p
            not_done.add(f)
        progress.accounts_running = len(not_done)

    try:
        launch()
        while not_done:
            done, rest = cf.wait(not_done, timeout=1, return_when=cf.FIRST_COMPLETED)
            not_done.clear()
            not_done.update(rest)
            for f in done:
                finished(f, futures[f])
            launch()
    except KeyboardInterrupt:
        stopped = True
        run.stop.set()
        progress.stopping = True
        progress.print("Ctrl+C: stopping. Finished accounts are saved; accounts in progress stop now and keep "
                       "their finished regions. Press Ctrl+C again to quit at once.")
        pool.shutdown(wait=False, cancel_futures=True)
        try:
            for f in cf.as_completed(not_done):
                finished(f, futures[f])
        except KeyboardInterrupt:
            progress.print("Quit without cleaning up.")
            os._exit(130)
    finally:
        pool.shutdown(wait=False)
        if run.tuner:
            run.tuner.stop()
        progress.finish()
        shutil.rmtree(run.tmp, ignore_errors=True)
        try:
            run.tmp.parent.rmdir()
        except OSError:
            pass

    write_json(ACCOUNTS_FILE, data)
    totals = {k: sum(r.get(k, 0) for r in results.values()) for k in ("resources", "added", "modified", "removed")}
    not_ready = {p: conns[p] for p in profiles if p not in ready}
    summary = {"run": run.id, "started": iso(run.started), "finished": iso(utc_now()), "full": run.full, "stopped": stopped,
               "seconds": round(time.monotonic() - t0, 1), "average_seconds": overall(),
               "types": [r["key"] for r in run.resources], "totals": totals, "accounts": results, "not_ready": not_ready}
    write_json(run.run_dir / "summary.json", summary)
    write_json(run.run_dir / "changes.json", sorted(run.changes, key=lambda c: (c["account_id"], c["region"], c["type"], c["id"])))
    write_json(run.out / "_runs" / "latest.json", {"run": run.id, "path": str(run.run_dir)})
    done_count = sum(1 for r in results.values() if not r.get("stopped") and not r.get("error"))
    problems = sum(len(r.get("errors", [])) + len(r.get("timeout", [])) for r in results.values())
    message = (f"{'Stopped' if stopped else 'Done'} in {hms(time.monotonic() - t0)}: {done_count}/{len(ready)} accounts, "
               f"{totals['resources']:,} resources (+{totals['added']} ~{totals['modified']} -{totals['removed']}), "
               f"{problems} error(s)" + (f", {len(not_ready)} not ready" if not_ready else "") + ".")
    log.info(message)
    print(message, file=sys.stderr)
    live_status(run.out, message=message, stopped=stopped, not_ready=sorted(not_ready))
    for line in coverage_summary(run, results):
        log.info(line)
        print(line, file=sys.stderr)
    print(f"Files in {os.path.relpath(run.out)}{os.sep}. See: aws_inventory.py changes, permissions", file=sys.stderr)
    if stopped:
        if run.settings["write_db"]:
            print("Database not updated (stopped): the next run catches up, or run aws_db.py.", file=sys.stderr)
        return 130
    # This run goes into the database first, so it is there with its summary even when the
    # follow-up for the types the coverage check found (which writes the database again) is stopped.
    code = write_database(run, results, summary)
    if not code and not getattr(args, "follow_up", False):
        follow_up = add_missing_types(run, args, results)
        if follow_up is not None:
            return follow_up
    return code


def write_database(run, results, summary):
    """The last step: the accounts of this run (and any the database is behind on) into SQLite."""
    if not run.settings["write_db"]:
        return 0
    sys.path.insert(0, str(HERE))
    import aws_db
    accounts = [run.out / r["account_id"] for r in results.values()
                if r.get("account_id") and (run.out / r["account_id"] / "_account.json").exists()]
    try:
        aws_db.update(run.out / run.settings["db_file"], run.out, accounts, run=summary,
                      status=lambda numbers: live_status(run.out, phase="database", database=numbers))
    except KeyboardInterrupt:
        print("\nStopped writing the database: accounts written so far are in it; the next run continues.",
              file=sys.stderr)
        return 130
    print(f"Search it: aws_db.py search <text>", file=sys.stderr)
    return 0


def coverage_summary(run, results):
    """One line on what AWS lists that the inventory lacks, over all accounts of this run."""
    reports = {p: r["coverage"] for p, r in results.items() if r.get("coverage")}
    if not reports:
        return []
    unchecked = [p for p, c in reports.items() if not c["checked"]]
    gaps = {p: c for p, c in reports.items() if c["missed"] or c["config_types"]}
    types = collections.Counter()
    for c in gaps.values():
        types.update(c["types"])
    top = f" ({', '.join(f'{kind} {count}' for kind, count in types.most_common(4))})" if types else ""
    line = (f"Coverage: {len(reports) - len(unchecked) - len(gaps)} complete, {len(gaps)} with gaps{top}"
            + (f", {len(unchecked)} not checked (no access)" if unchecked else "")
            + (". Details: <account>/_coverage.json" if gaps else "."))
    return [line]


def add_missing_types(run, args, results):
    """Offer to add the types AWS lists that aws_commands.json lacks, then download only those."""
    wanted = {}
    for p, r in results.items():
        for name in (r.get("coverage") or {}).get("suggested", []):
            wanted.setdefault(name, []).append(p)
    mode = str(run.settings["add_commands"]).lower()
    if not wanted or mode == "no":
        return None
    print(f"aws_commands.json does not cover {len(wanted)} type(s) found in these accounts:", file=sys.stderr)
    for name, profiles in sorted(wanted.items()):
        print(f"  {name:50} {len(profiles)} account(s)", file=sys.stderr)
    if mode != "yes" and not args.yes:
        if ask("Add them to aws_commands.json (as Cloud Control commands) and download them now? [Y/n] ").lower() in ("n", "no"):
            return None
    keys = add_commands(wanted, run.commands["coverage"])
    profiles = sorted({p for ps in wanted.values() for p in ps})
    print(f"Added {len(keys)} type(s) to aws_commands.json (previous file: aws_commands.json.bak). "
          f"Downloading them for {len(profiles)} account(s)...", file=sys.stderr)
    for handler in list(log.handlers):
        log.removeHandler(handler)
    return cmd_sync(argparse.Namespace(profiles=profiles, services=None, types=keys, regions=None, full=False,
                                       sweep=False, logs=args.logs, yes=True, unresolved=[], follow_up=True))


def denied_by_account(data, profiles=None):
    """{profile: {"account_id", "types": {type: [regions]}, "details": {"type detail": [regions]},
    "retry"}} for the remembered accounts (or just these profiles), read from their manifests."""
    out = (HERE / data["settings"]["output_dir"]).resolve()
    report = {}
    for profile, a in sorted(data["accounts"].items()):
        if profiles is not None and profile not in profiles:
            continue
        if not a.get("account_id"):
            continue
        types, details = {}, {}
        for path in sorted((out / a["account_id"]).glob("*/_manifest.json")):
            for key, entry in (read_json(path, {}) or {}).items():
                if entry.get("status") == "no_permission":
                    types.setdefault(key, []).append(path.parent.name)
                for detail in entry.get("denied_details") or {}:
                    details.setdefault(f"{key} {detail}", []).append(path.parent.name)
        report[profile] = {"account_id": a["account_id"], "types": types, "details": details,
                           "retry": a.get("retry_permissions")}
    return report


def cmd_permissions(args):
    """List what each account had no permission for, or flag it to be tried on the next run."""
    data = load_accounts()
    accounts = data["accounts"]
    if args.retry or args.retry_all or args.clear:
        names = args.retry or args.clear or []
        targets = list(accounts) if args.retry_all else [
            p for p, a in accounts.items() if p in names or a.get("account_id") in names]
        missing = [n for n in names if not any(n in (p, accounts[p].get("account_id")) for p in targets)]
        if missing:
            sys.exit(f"Not a saved profile or account number: {', '.join(missing)}")
        keys = ["*"]
        if args.types:
            catalog = [r["key"] for r in load_commands()["resources"]]
            # "s3" means every s3 type; "s3/buckets" one type.
            keys = sorted({k for t in args.types for k in catalog if k == t or k.split("/")[0] == t})
            if not keys:
                sys.exit(f"No such types in aws_commands.json: {', '.join(args.types)}")
        for p in targets:
            if args.clear:
                accounts[p].pop("retry_permissions", None)
            else:
                accounts[p]["retry_permissions"] = keys
        write_json(ACCOUNTS_FILE, data)
        what = "all its no-permission types and detail calls" if keys == ["*"] else ", ".join(keys)
        if args.clear:
            print(f"Cleared the retry flag for {len(targets)} account(s).")
        else:
            print(f"Flagged {len(targets)} account(s): the next run tries {what} again. "
                  "What is still denied is remembered again.")
        return 0

    report = {p: r for p, r in denied_by_account(data).items()
              if (r["types"] or r["details"]) and (not args.account or args.account in (p, r["account_id"]))}
    if not report:
        print("Nothing remembered as no permission." if not args.account else "Nothing remembered for that account.")
        return 0
    full = bool(args.account) or len(report) <= 5
    for p, r in report.items():
        flag = f"   [flagged for retry: {', '.join(r['retry'])}]" if r["retry"] else ""
        print(f"{p} ({r['account_id']}): {len(r['types'])} type(s), {len(r['details'])} detail call(s) "
              f"without permission{flag}")
        if full:
            for name, regions in sorted({**r["types"], **r["details"]}.items()):
                print(f"    {name:55} {', '.join(regions)}")
    print(f"\n{len(report)} account(s) with remembered no-permission items; the runs skip them.")
    if not full:
        print("See one account: aws_inventory.py permissions --account <profile or account number>")
    print("Got a permission? Flag it for the next run:\n"
          "  aws_inventory.py permissions --retry <profile or account number> [--types s3/buckets ec2 ...]\n"
          "  aws_inventory.py permissions --retry-all")
    return 0


def cmd_changes(args):
    data = load_accounts()
    out = (HERE / data["settings"]["output_dir"]).resolve()
    run_id = args.run or (read_json(out / "_runs" / "latest.json") or {}).get("run")
    if not run_id:
        sys.exit("No sync has run yet.")
    changes = read_json(out / "_runs" / run_id / "changes.json", [])
    if args.account:
        changes = [c for c in changes if args.account in (c["account_id"], c["profile"])]
    print(f"Run {run_id}: {len(changes)} change(s)")
    for c in changes:
        print(f"  {c['action']:8} {c['account_id']} {c['region']:15} {c['type']:35} {c['id']}")
        if args.diff:
            for d in c.get("diff", [])[:args.diff]:
                old = json.dumps(d.get("old"), default=str)[:80]
                new = json.dumps(d.get("new"), default=str)[:80]
                print(f"             {d['op']:7} {d['path']}: {old} -> {new}")


def config_profiles():
    """{account number: [profile, ...]} from ~/.aws/config (sso_account_id, role_arn or a number in the name)."""
    parser = configparser.RawConfigParser()
    parser.read(Path(os.environ.get("AWS_CONFIG_FILE", "~/.aws/config")).expanduser())
    found = {}
    for section in parser.sections():
        if section != "default" and not section.startswith("profile "):
            continue  # sso-session and services sections
        name = section[len("profile "):] if section.startswith("profile ") else section
        values = parser[section]
        role = re.search(r":iam::(\d{12}):", values.get("role_arn", ""))
        number = re.search(r"(?<!\d)\d{12}(?!\d)", name)
        account = values.get("sso_account_id") or (role and role.group(1)) or (number and number.group(0))
        if account:
            found.setdefault(account.strip(), []).append(name)
    return found


def ask(prompt):
    try:
        return input(prompt).strip()
    except EOFError:
        return ""


def profile_for(account, data, from_config):
    """The profile to use for an account number: a saved one, else from ~/.aws/config, else ask."""
    saved = sorted(p for p, a in data["accounts"].items() if a.get("account_id") == account)
    if saved:
        return saved[0]
    candidates = from_config.get(account, [])
    if len(candidates) == 1:
        print(f"  {account}: profile {candidates[0]}")
        return candidates[0]
    if candidates:
        for i, p in enumerate(candidates, 1):
            print(f"    {i}. {p}")
        choice = ask(f"  {account} has {len(candidates)} profiles, which one? [1] ")
        if choice.isdigit() and 1 <= int(choice) <= len(candidates):
            return candidates[int(choice) - 1]
        return choice if choice in candidates else candidates[0]
    return ask(f"  No profile in ~/.aws/config for {account}. Profile name (Enter to skip): ") or None


REGION = re.compile(r"[a-z]{2}(-gov|-iso[a-z]?)?-[a-z]+-\d")


def ask_regions(label, default):
    """Regions for one account: a list, or "all". Enter keeps the default."""
    shown = default if default == "all" else ", ".join(default)
    while True:
        answer = ask(f"  Regions for {label} [{shown}]: ")
        if not answer:
            return default
        if answer.lower() == "all":
            return "all"
        regions = list(dict.fromkeys(r.lower() for r in re.split(r"[\s,]+", answer) if r))
        wrong = [r for r in regions if not REGION.fullmatch(r)]
        if not wrong:
            return regions
        print(f"  Not a region: {', '.join(wrong)} (e.g. us-east-1, eu-west-1, or all)")


def cmd_interactive(args):
    """Ask which accounts and regions to sync; Enter syncs every account used before."""
    data = load_accounts()
    saved = [p for p, a in data["accounts"].items() if a.get("enabled", True)]
    print(f"{len(saved)} saved account(s) in {ACCOUNTS_FILE.name}.")
    shown = sorted(saved, key=lambda p: data["accounts"][p].get("account_id", p))[:20]
    denied = denied_by_account(data, shown)
    for p in shown:
        regions = data["accounts"][p].get("regions") or data["settings"]["regions"]
        d = denied.get(p, {})
        note = f"{len(d.get('types', {})) + len(d.get('details', {}))} no permission" if d.get("types") or d.get("details") else ""
        print(f"  {data['accounts'][p].get('account_id', '?'):14} {p:40} {note:18} "
              f"{regions if regions == 'all' else ', '.join(regions)}")
    if len(saved) > 20:
        print(f"  ... and {len(saved) - 20} more (see: aws_inventory.py list)")
    answer = ask("AWS account numbers (or profiles), separated by spaces or commas. Enter = all saved: ")
    if not answer:
        if not saved:
            sys.exit("No saved accounts yet: type at least one account number.")
        profiles = saved
    else:
        from_config = config_profiles()
        profiles, unresolved = [], []
        for token in re.split(r"[\s,]+", answer):
            number = token.replace("-", "")
            if re.fullmatch(r"\d{12}", number):
                profile = profile_for(number, data, from_config)
                if not profile:
                    unresolved.append(number)
                    continue
                entry = data["accounts"].setdefault(profile, {"added": iso(utc_now())})
                entry.setdefault("account_id", number)
            elif token:
                profile = token
                entry = data["accounts"].setdefault(profile, {"added": iso(utc_now())})
            else:
                continue
            label = f"{entry.get('account_id', profile)} ({profile})" if entry.get("account_id") else profile
            # A known account offers its saved regions; a new one offers settings.regions (us-east-1).
            entry["regions"] = ask_regions(label, entry.get("regions") or data["settings"]["regions"])
            entry["enabled"] = True
            entry["last_used"] = iso(utc_now())
            profiles.append(profile)
        if not profiles:
            sys.exit(f"Nothing to sync: no profile for {', '.join(unresolved)}." if unresolved else "Nothing to sync.")
        write_json(ACCOUNTS_FILE, data)
        print(f"Saved. Next time press Enter to sync all {len({*saved, *profiles})} account(s).")
    profiles = list(dict.fromkeys(profiles))
    ask_retry(data, profiles)
    return cmd_sync(argparse.Namespace(profiles=profiles, services=None, types=None, regions=None,
                                       full=False, sweep=False, logs=False, yes=False,
                                       unresolved=unresolved if answer else []))


def ask_retry(data, profiles):
    """If the chosen accounts skip things for no permission, offer to try them again this run."""
    denied = {p: r for p, r in denied_by_account(data, set(profiles)).items() if r["types"] or r["details"]}
    if not denied:
        return
    items = sum(len(r["types"]) + len(r["details"]) for r in denied.values())
    print(f"{len(denied)} of these account(s) skip {items:,} type(s) or detail call(s) remembered as no permission"
          " (aws_inventory.py permissions lists them).")
    answer = ask("Got new permissions? Account numbers to try again (all = every one, Enter = none): ")
    if not answer:
        return
    tokens = [t for t in re.split(r"[\s,]+", answer) if t]
    names = set(tokens) | {t.replace("-", "") for t in tokens}  # profiles keep dashes; 1234-5678-9012 too
    chosen = list(denied) if "all" in {n.lower() for n in names} else [
        p for p, r in denied.items() if p in names or r["account_id"] in names]
    for p in chosen:
        data["accounts"][p]["retry_permissions"] = ["*"]
    write_json(ACCOUNTS_FILE, data)
    print(f"This run tries them again for {len(chosen)} account(s); what is still denied is remembered again.")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.set_defaults(func=cmd_interactive)
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("add", help="remember profiles (accounts) to scan")
    p.add_argument("profiles", nargs="*")
    p.add_argument("--file", help="text file with one profile per line")
    p.add_argument("--all-profiles", action="store_true", help="every profile from `aws configure list-profiles`")
    p.add_argument("--match", help="keep only profiles matching this regex")
    p.add_argument("--regions", nargs="+", help="regions for these accounts (default: settings.regions); 'all' for every enabled region")
    p.add_argument("--no-check", action="store_true", help="do not call sts get-caller-identity")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("remove", help="forget profiles")
    p.add_argument("profiles", nargs="+")
    p.set_defaults(func=cmd_remove)

    p = sub.add_parser("enable", help="scan these profiles again")
    p.add_argument("profiles", nargs="+")
    p.set_defaults(func=lambda a: cmd_enable(a, True))

    p = sub.add_parser("disable", help="keep but do not scan these profiles")
    p.add_argument("profiles", nargs="+")
    p.set_defaults(func=lambda a: cmd_enable(a, False))

    p = sub.add_parser("list", help="show remembered accounts")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("config", help="show or change settings: config key=value ...")
    p.add_argument("pairs", nargs="*")
    p.set_defaults(func=cmd_config)

    p = sub.add_parser("catalog", help="list the resource types from aws_commands.json")
    p.set_defaults(func=cmd_catalog)

    p = sub.add_parser("sync", help="download new and changed resources")
    p.add_argument("--profiles", nargs="+", help="only these remembered profiles")
    p.add_argument("--services", nargs="+", help="only these services, e.g. ec2 elbv2 route53")
    p.add_argument("--types", nargs="+", help="only these types, e.g. ec2/instances")
    p.add_argument("--regions", nargs="+", help="regions for this run only")
    p.add_argument("--full", action="store_true", help="repeat every detail call, even for unchanged resources")
    p.add_argument("--sweep", action="store_true", help="list every type, also those empty before (no-permission ones stay skipped until `permissions --retry`)")
    p.add_argument("-y", "--yes", action="store_true", help="do not ask before syncing the accounts that can sign in")
    p.add_argument("-v", "--logs", action="store_true", help="show log lines and write _runs/<run>/run.log")
    p.set_defaults(func=cmd_sync)

    p = sub.add_parser("permissions", help="what each account had no permission for; flag it for a retry")
    p.add_argument("--account", help="only this profile or account number, with every item")
    p.add_argument("--retry", nargs="+", metavar="ACCOUNT", help="try these accounts' no-permission items on the next run")
    p.add_argument("--retry-all", action="store_true", help="try every account's no-permission items on the next run")
    p.add_argument("--types", nargs="+", help="with --retry: only these types or services, e.g. s3/buckets ec2")
    p.add_argument("--clear", nargs="+", metavar="ACCOUNT", help="remove the retry flag")
    p.set_defaults(func=cmd_permissions)

    p = sub.add_parser("changes", help="show what the last (or a given) sync changed")
    p.add_argument("--run", help="run id from inventory/_runs")
    p.add_argument("--account", help="account id or profile")
    p.add_argument("--diff", type=int, nargs="?", const=20, default=0, help="also show up to N changed fields")
    p.set_defaults(func=cmd_changes)

    args = parser.parse_args()
    # Ctrl+C stops cleanly, also when started in the background (which ignores it) or by the OWL app.
    signal.signal(signal.SIGINT, signal.default_int_handler)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, signal.default_int_handler)  # Windows: the OWL app's stop is a Ctrl+Break
    try:
        code = args.func(args) or 0
    except KeyboardInterrupt:
        # Ctrl+C at a prompt or during the sign-in check: nothing was synced yet.
        print("\nCancelled.", file=sys.stderr)
        code = 130
    sys.exit(code)


if __name__ == "__main__":
    main()
