"""AWS Inventory, the redesigned screens: accounts and sync, best-match search, the changes feed,
the subnet map, prod vs non-prod counts and Log in to all. Synthetic data only."""

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from main import app

from tests.test_aws_inventory import SCRIPTS, sg, write_account  # noqa: F401 — puts scripts/ on sys.path
import aws_db  # noqa: E402
from app import aws_login as aws_login_module  # noqa: E402
import aws_inventory as inv  # noqa: E402

API = "/api/aws-inventory"
NONP, PROD = "111111111111", "222222222222"
RUN1, RUN2 = "20261101T080000Z", "20261103T041200Z"

LOGIN_SCRIPT = """
import os, pathlib, sys
pathlib.Path("ran.txt").write_text(os.getcwd())  # run from its own folder, like from a command prompt
print("logged in to everything")
sys.exit(int(os.environ.get("FAIL_LOGIN", "0")))
"""


class HomeScreensTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.out = self.root / "inventory"
        self.env = patch.dict(os.environ, {"OWL_DB_PATH": str(self.root / "owl.db"), "OWL_ONPREM_DB_PATH": str(self.root / "onprem.db"), "OWL_CONFIG_DIR": str(self.root / "config"),
                                           "OWL_AWS_SCRIPTS_DIR": str(self.root)})
        self.env.start()
        inv.write_json(self.root / "aws_accounts.json", {"settings": {"regions": ["us-east-1"]}, "accounts": {
            "payments-nonp": {"account_id": NONP, "regions": ["us-east-1"], "avg_seconds": 100},
            "payments-prod": {"account_id": PROD, "regions": ["us-east-1", "us-east-2"], "avg_seconds": 200}}})
        (self.root / "aws_commands.json").write_text((SCRIPTS / "aws_commands.json").read_text())

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def build(self):
        def net(account, profile, base, extra=()):
            vpc = {"VpcId": f"vpc-{base}", "CidrBlock": f"10.{base}.0.0/16", "Tags": [{"Key": "Name", "Value": f"{profile}-vpc"}]}
            subnet_a = {"SubnetId": f"subnet-{base}a", "VpcId": f"vpc-{base}", "CidrBlock": f"10.{base}.14.0/24",
                        "AvailabilityZone": "us-east-1a", "AvailableIpAddressCount": 248, "Tags": [{"Key": "Name", "Value": "private-app-1a"}]}
            subnet_b = {"SubnetId": f"subnet-{base}b", "VpcId": f"vpc-{base}", "CidrBlock": f"10.{base}.15.0/24",
                        "AvailabilityZone": "us-east-1b", "MapPublicIpOnLaunch": True, "Tags": [{"Key": "Name", "Value": "public-1b"}]}
            instance = {"InstanceId": f"i-{base}", "VpcId": f"vpc-{base}", "SubnetId": f"subnet-{base}a",
                        "PrivateIpAddress": f"10.{base}.14.37", "Tags": [{"Key": "Name", "Value": "payments-api-1"}]}
            eni = {"NetworkInterfaceId": f"eni-{base}1", "VpcId": f"vpc-{base}", "SubnetId": f"subnet-{base}a",
                   "PrivateIpAddress": f"10.{base}.14.37", "PrivateIpAddresses": [{"PrivateIpAddress": f"10.{base}.14.37"}],
                   "Attachment": {"InstanceId": f"i-{base}"}, "Description": "Primary network interface"}
            alb = {"NetworkInterfaceId": f"eni-{base}2", "VpcId": f"vpc-{base}", "SubnetId": f"subnet-{base}a",
                   "PrivateIpAddresses": [{"PrivateIpAddress": f"10.{base}.14.112"}], "Description": "ELB app/internal-alb/50dc6c495c0c9188"}
            items = [("us-east-1", "ec2/vpcs", f"vpc-{base}", vpc), ("us-east-1", "ec2/subnets", f"subnet-{base}a", subnet_a),
                     ("us-east-1", "ec2/subnets", f"subnet-{base}b", subnet_b), ("us-east-1", "ec2/instances", f"i-{base}", instance),
                     ("us-east-1", "ec2/network_interfaces", f"eni-{base}1", eni), ("us-east-1", "ec2/network_interfaces", f"eni-{base}2", alb),
                     ("us-east-1", "ec2/security_groups", f"sg-{base}", sg(f"sg-{base}", "payments-api-sg", 443, f"10.{base}.14.0/24"))]
            write_account(self.out, account, profile, list(items) + list(extra), changelog=[
                {"run": RUN1, "region": "us-east-1", "type": "ec2/instances", "id": f"i-{base}", "action": "added"},
                {"run": RUN2, "region": "us-east-1", "type": "ec2/security_groups", "id": f"sg-{base}", "action": "modified"},
                {"run": RUN2, "region": "us-east-1", "type": "ec2/network_interfaces", "id": f"eni-{base}2", "action": "added"}])
        net(NONP, "payments-nonp", 30)
        net(PROD, "payments-prod", 20, [("us-east-1", "ec2/vpc_endpoints", "vpce-1", {"VpcEndpointId": "vpce-1", "VpcId": "vpc-20"})])
        summary = {"run": RUN2, "started": "2026-11-03T04:12:00Z", "finished": "2026-11-03T04:19:02Z", "seconds": 422, "stopped": False,
                   "totals": {"added": 2, "modified": 2, "removed": 0},
                   "accounts": {"payments-nonp": {"connectivity": {"status": "ok"}, "seconds": 95},
                                "payments-prod": {"connectivity": {"status": "expired"}, "seconds": 210}}}
        aws_db.update(self.out / "inventory.db", self.out, run=summary, quiet=True)

    def test_home_lists_accounts_with_commands_times_and_new_changes(self):
        self.build()
        with TestClient(app) as client:
            body = client.get(f"{API}/home").json()
        self.assertTrue(body["ready"])
        rows = {r["profile"]: r for r in body["accounts"]}
        self.assertEqual(rows["payments-prod"]["env"], "prod")
        self.assertEqual(rows["payments-nonp"]["env"], "stage")
        self.assertTrue(rows["payments-prod"]["prod"])
        # Two regions plus global for prod: more list commands than nonp's one region.
        self.assertGreater(rows["payments-prod"]["commands"], rows["payments-nonp"]["commands"])
        self.assertGreater(rows["payments-nonp"]["commands"], 0)
        # The first time, the newest sync's changes are new: two per account.
        self.assertEqual(rows["payments-nonp"]["new"], 2)
        self.assertEqual(body["totals"]["new"], 4)
        self.assertEqual(body["totals"]["seconds_each_summed"], 300)
        self.assertEqual(body["totals"]["prod"], 1)
        self.assertTrue(rows["payments-prod"]["needs_login"])
        self.assertFalse(rows["payments-nonp"]["needs_login"])
        self.assertEqual(body["totals"]["needs_login"], ["payments-prod"])

    def test_home_without_a_database_still_lists_saved_accounts(self):
        with TestClient(app) as client:
            body = client.get(f"{API}/home").json()
        self.assertFalse(body["ready"])
        self.assertEqual([r["profile"] for r in body["accounts"]], ["payments-nonp", "payments-prod"])

    def test_changes_feed_and_mark_seen(self):
        self.build()
        with TestClient(app) as client:
            feed = client.get(f"{API}/changes/feed?days=3650").json()
            self.assertEqual(feed["new"], 4)
            self.assertEqual([(g["run"], g["new"]) for g in feed["groups"]][:2], [(RUN2, True), (RUN2, True)])
            self.assertEqual(feed["groups"][-1]["run"], RUN1)
            self.assertFalse(feed["groups"][-1]["new"])
            group = next(g for g in feed["groups"] if g["run"] == RUN2 and g["account_id"] == PROD)
            self.assertEqual((group["added"], group["modified"], group["removed"]), (1, 1, 0))
            self.assertEqual(group["seconds"], 210)
            self.assertEqual(group["items"][0]["action"], "added")
            only = client.get(f"{API}/changes/feed?days=3650&only_new=true&account={NONP}").json()
            self.assertEqual({g["account_id"] for g in only["groups"]}, {NONP})
            self.assertEqual(client.post(f"{API}/changes/seen", json={"account": NONP}).json()["new"], 2)
            accounts = {a["profile"]: a["new"] for a in client.get(f"{API}/changes/feed").json()["accounts"]}
            self.assertEqual(accounts, {"payments-nonp": 0, "payments-prod": 2})
            self.assertEqual(client.post(f"{API}/changes/seen", json={}).json()["new"], 0)

    def test_creation_time_is_read_from_whatever_field_aws_uses(self):
        from app.api.aws_inventory_home import created_of
        self.assertEqual(created_of({"LaunchTime": "2026-03-02T10:00:00+00:00"}), "2026-03-02T10:00:00+00:00")
        self.assertEqual(created_of('{"CreationTime": 1772445600000}'), "2026-03-02T10:00:00Z")
        self.assertEqual(created_of({"CidrBlock": "10.0.0.0/16"}), "")
        self.assertEqual(created_of("not json"), "")

    def test_best_match_for_an_ip(self):
        self.build()
        with TestClient(app) as client:
            body = client.get(f"{API}/search/best?q=10.20.14.37").json()
            self.assertIn("created", body["best"])
            self.assertTrue(all("created" in h for h in body["hits"]))
            self.assertTrue(body["is_ip"])
            best = body["best"]
            self.assertIn(best["type"], ("ec2/network_interfaces", "ec2/instances"))
            self.assertEqual(best["account_id"], PROD)
            self.assertEqual(best["subnet"]["cidr"], "10.20.14.0/24")
            self.assertEqual(best["vpc"]["cidr"], "10.20.0.0/16")
            whys = {(h["type"], h["why"]) for h in body["hits"]}
            self.assertIn(("ec2/subnets", "IP in CIDR"), whys)
            self.assertIn(("ec2/security_groups", "IP in CIDR"), whys)
            kinds = dict(body["kinds"])
            self.assertGreaterEqual(kinds.get("Subnets", 0), 1)
            prod_only = client.get(f"{API}/search/best?q=10.20.14.37&scope=nonprod").json()
            self.assertEqual(prod_only["hits"], [])
            named = client.get(f"{API}/search/best?q=payments-api-1").json()
            self.assertEqual(named["best"]["why"], "Exact name")

    def test_subnet_map_and_lookup(self):
        self.build()
        with TestClient(app) as client:
            body = client.get(f"{API}/subnets?account=payments-prod").json()
            self.assertEqual(body["vpc"], "vpc-20")
            subnets = {s["name"]: s for s in body["subnets"]}
            app_subnet = subnets["private-app-1a"]
            self.assertEqual(app_subnet["usable"], 251)
            self.assertEqual(app_subnet["used"], 3)  # 251 usable, 248 free
            self.assertEqual([(i["ip"], i["what"], i["category"]) for i in app_subnet["ips"]],
                             [("10.20.14.37", "payments-api-1", "ec2"), ("10.20.14.112", "internal-alb", "lb")])
            self.assertEqual(subnets["public-1b"]["kind"], "public")
            found = client.get(f"{API}/subnets/lookup?ip=10.20.15.88").json()["matches"]
            self.assertEqual([(m["name"], m["used_by"]) for m in found], [("public-1b", [])])
            used = client.get(f"{API}/subnets/lookup?ip=10.30.14.37").json()["matches"][0]
            self.assertEqual(used["used_by"][0]["what"], "payments-api-1")
            self.assertEqual(client.get(f"{API}/subnets/lookup?ip=nope").status_code, 400)

    def test_counts_by_type(self):
        self.build()
        with TestClient(app) as client:
            counts = client.get(f"{API}/counts?accounts=payments-nonp,payments-prod").json()["counts"]
            self.assertEqual(counts["payments-prod"]["ec2/vpc_endpoints"], 1)
            self.assertNotIn("ec2/vpc_endpoints", counts["payments-nonp"])
            self.assertEqual(client.get(f"{API}/counts?accounts=nobody").status_code, 404)

    def test_add_rename_and_remove_an_account(self):
        for name in ("aws_inventory.py", "aws_db.py"):
            (self.root / name).write_text((SCRIPTS / name).read_text())
        with TestClient(app) as client:
            bad = client.post(f"{API}/accounts", json={"profile": "x; rm -rf /"})
            self.assertEqual(bad.status_code, 400)
            self.assertEqual(client.post(f"{API}/accounts", json={"profile": "ok", "env": "qa"}).status_code, 400)
            with patch("app.api.aws_inventory.script") as script:
                script.return_value.stdout = "data-dev                                  not checked\n"
                added = client.post(f"{API}/accounts", json={"profile": "data-dev", "name": "Data dev", "env": "dev",
                                                              "regions": ["us-east-1"]}).json()
                self.assertEqual(script.call_args.args, ("aws_inventory.py", "add", "data-dev", "--regions", "us-east-1"))
            self.assertTrue(added["ok"])
            ui = json.loads((self.out / "_owl" / "ui.json").read_text())
            self.assertEqual(ui["accounts"]["data-dev"], {"name": "Data dev", "env": "dev"})
            changed = client.put(f"{API}/accounts/payments-nonp/meta", json={"name": "Payments stage", "env": "stage"}).json()
            self.assertEqual((changed["name"], changed["env"]), ("Payments stage", "stage"))
            self.assertEqual(client.delete(f"{API}/accounts/payments-nonp").status_code, 400)
            gone = client.delete(f"{API}/accounts/payments-nonp?confirm=payments-nonp")
            self.assertEqual(gone.status_code, 200, gone.text)
            self.assertNotIn("payments-nonp", json.loads((self.root / "aws_accounts.json").read_text())["accounts"])

    def test_a_login_can_be_stopped_and_an_old_script_setting_is_ignored(self):
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "aws"
        fake.write_text("#!/bin/sh\nsleep 30\n")
        fake.chmod(0o755)
        config = self.root / "aws-config"
        config.write_text(f"[profile a-dev]\nsso_account_id = {NONP}\n")
        script = self.root / "aws_login.py"
        script.write_text("raise SystemExit('the old script must not run')\n")
        inv.write_json(self.root / "aws_accounts.json", {"settings": {}, "accounts": {"a-dev": {}}})
        with patch.dict(os.environ, {"OWL_AWS_CONFIG": str(config), "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}), TestClient(app) as client:
            client.put(f"{API}/login/settings", json={"script": str(script)})
            started = client.post(f"{API}/login", json={}).json()
            self.assertIn("aws_login.py", started["command"])  # OWL's own app/aws_login.py, not the saved script
            self.assertNotIn(str(script), started["command"])
            self.assertTrue(client.get(f"{API}/login").json()["running"])
            self.assertEqual(client.post(f"{API}/login/stop", json={}).status_code, 200)
            stopped = client.get(f"{API}/login").json()
            self.assertEqual((stopped["state"], stopped["running"]), ("stopped", False))
            self.assertEqual(client.post(f"{API}/login/stop", json={}).status_code, 409)

    def test_built_in_login_uses_the_users_logic(self):
        """No script to point at: OWL logs in itself, with aws sso login then aws sts get-caller-identity, both
        --no-verify-ssl, per profile found in ~/.aws/config by account number (or by name), old credentials dropped."""
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        record = self.root / "aws-calls.txt"
        fake = bin_dir / "aws"
        fake.write_text(f'#!/bin/sh\necho "$* | key=${{AWS_ACCESS_KEY_ID:-none}} ca=${{AWS_CA_BUNDLE:-none}}" >> "{record}"\n'
                        'case "$*" in *b-prod*) echo "The SSO session associated with this profile has expired" >&2; exit 1;; esac\nexit 0\n')
        fake.chmod(0o755)
        config = self.root / "aws-config"
        config.write_text(f"[profile a-dev]\nsso_account_id = {NONP}\n\n[profile b-prod]\nsso_account_id = {PROD}\n")
        inv.write_json(self.root / "aws_accounts.json", {"settings": {}, "accounts": {"a-dev": {}, "b-prod": {}}})
        env = {"OWL_AWS_CONFIG": str(config), "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
               "AWS_ACCESS_KEY_ID": "OLD", "AWS_CA_BUNDLE": "/old/bundle.pem"}
        # the status polls would also check the sessions (their own sts calls); this test follows the login script's calls only
        with patch.dict(os.environ, env), patch("app.api.aws_inventory_home.refresh_bulk", lambda status: status), TestClient(app) as client:
            self.assertTrue(client.get(f"{API}/login").json()["settings"]["builtin"])
            self.assertTrue(client.get(f"{API}/home").json()["login"]["configured"])
            self.assertEqual(client.post(f"{API}/login", json={"profiles": ["nope"]}).status_code, 404)
            started = client.post(f"{API}/login", json={}).json()
            self.assertEqual(started["profiles"], ["a-dev", "b-prod"])
            for _ in range(150):
                status = client.get(f"{API}/login").json()
                if status.get("state") != "running":
                    break
                time.sleep(0.1)
            else:
                self.fail("the login did not end")
        calls = [c for c in record.read_text().splitlines() if not c.startswith("--version")]  # the diagnostics line
        # a-dev answers the check, so it is not logged in again; b-prod fails the check, its sso login fails too
        self.assertEqual(calls[0], "sts get-caller-identity --profile a-dev --no-verify-ssl | key=none ca=none")
        self.assertEqual(calls[1], "sts get-caller-identity --profile b-prod --no-verify-ssl | key=none ca=none")
        self.assertEqual(calls[2], "sso login --profile b-prod --no-verify-ssl | key=none ca=none")
        self.assertEqual(len(calls), 3)
        self.assertEqual(status["state"], "failed")
        self.assertEqual({p: s["status"] for p, s in status["profiles"].items()}, {"a-dev": "ok", "b-prod": "failed"})
        self.assertIn("b-prod", status["message"])
        self.assertIn("has expired", status["message"])  # the reason the AWS CLI gave
        self.assertIn("has expired", status["profiles"]["b-prod"]["message"])

    def test_check_says_who_is_already_signed_in(self):
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "aws"
        fake.write_text('#!/bin/sh\ncase "$*" in *sts\\ get-caller-identity*b-prod*) exit 255;; esac\nexit 0\n')
        fake.chmod(0o755)
        inv.write_json(self.root / "aws_accounts.json", {"settings": {}, "accounts": {"a-dev": {}, "b-prod": {}}})
        with patch.dict(os.environ, {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}), TestClient(app) as client:
            r = client.post(f"{API}/login/check", json={"profiles": ["a-dev", "b-prod"]})
            self.assertEqual(r.json()["profiles"], {"a-dev": True, "b-prod": False})
            self.assertIn("b-prod", r.json()["errors"])
            self.assertEqual(client.post(f"{API}/login/check", json={"profiles": ["nope"]}).status_code, 404)

    def test_each_account_signs_in_on_its_own(self):
        from app.api import aws_inventory_home as home_api
        home_api.SINGLE.clear()
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        marker = self.root / "signed-in"
        fake = bin_dir / "aws"
        fake.write_text(f'#!/bin/sh\ncase "$*" in\n *"sso login"*b-prod*) touch {marker}; exit 0;;\n *"sts get-caller-identity"*b-prod*) [ -f {marker} ] && exit 0; echo "token expired" >&2; exit 255;;\nesac\nexit 0\n')
        fake.chmod(0o755)
        inv.write_json(self.root / "aws_accounts.json", {"settings": {}, "accounts": {"a-dev": {"account_id": "111"}, "b-prod": {"account_id": "222"}}})
        config = self.root / "cfg"
        config.write_text("[profile a-dev]\nsso_account_id = 111\n[profile b-prod]\nsso_account_id = 222\n")
        with patch.dict(os.environ, {"OWL_AWS_CONFIG": str(config), "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}), TestClient(app) as client:
            rows = {a["profile"]: a for a in client.get(f"{API}/login/accounts?check=true").json()["accounts"]}
            self.assertTrue(rows["a-dev"]["signed_in"])
            self.assertFalse(rows["b-prod"]["signed_in"])
            self.assertEqual(rows["b-prod"]["account_id"], "222")
            self.assertIn("token expired", rows["b-prod"]["error"])
            self.assertEqual(client.post(f"{API}/login/accounts/nope").status_code, 404)
            self.assertEqual(client.post(f"{API}/login/accounts/b-prod").status_code, 200)
            for _ in range(100):
                state = {a["profile"]: a for a in client.get(f"{API}/login/accounts").json()["accounts"]}["b-prod"]["task"]["state"]
                if state != "running":
                    break
                time.sleep(0.1)
            self.assertEqual(state, "done")
            rows = {a["profile"]: a for a in client.get(f"{API}/login/accounts?check=true").json()["accounts"]}
            self.assertTrue(rows["b-prod"]["signed_in"])

    def test_other_environments_of_a_saved_account_are_added(self):
        config = self.root / "cfg"
        config.write_text("[profile mc-net-prod]\nsso_account_id = 111111111111\n[profile mc-net-nonp]\nsso_account_id = 222222222222\n"
                          "[profile other-prod]\nsso_account_id = 333333333333\n")
        inv.write_json(self.root / "aws_accounts.json", {"settings": {}, "accounts": {"mc-net-prod": {"account_id": "111111111111"}}})
        added = []
        fake = lambda name, *args, **kw: added.append(args) or None
        with patch.dict(os.environ, {"OWL_AWS_CONFIG": str(config)}), patch("app.api.aws_inventory.script", fake), TestClient(app) as client:
            r = client.post(f"{API}/accounts/discover").json()
        self.assertEqual(r["added"], ["mc-net-nonp"])  # not other-prod: a different name
        self.assertEqual(added, [("add", "mc-net-nonp", "--no-check")])

    def test_built_in_login_finds_a_profile_by_number_or_name(self):
        config = self.root / "cfg"
        config.write_text(f"[profile mc-x-dev]\nsso_account_id = {NONP}\n")
        with patch.object(aws_login_module, "AWS_CONFIG", config):
            self.assertEqual(aws_login_module.find_profile(NONP), "mc-x-dev")
            self.assertEqual(aws_login_module.find_profile("mc-x-dev"), "mc-x-dev")
            self.assertIsNone(aws_login_module.find_profile("999999999999"))


if __name__ == "__main__":
    unittest.main()


class SharedFlagTest(HomeScreensTest):
    def test_an_account_can_be_marked_shared_or_not(self):
        with TestClient(app) as client:
            rows = lambda: {a["profile"]: a for a in client.get(f"{API}/home").json()["accounts"]}
            self.assertFalse(rows()["payments-prod"]["is_shared"])  # in no shared service, nothing set
            r = client.put(f"{API}/accounts/payments-prod/shared", json={"shared": True}).json()
            self.assertTrue(r["is_shared"])
            self.assertIs(rows()["payments-prod"]["shared"], True)
            # renaming keeps the flag
            client.put(f"{API}/accounts/payments-prod/meta", json={"name": "Prod", "env": "prod"})
            self.assertIs(rows()["payments-prod"]["shared"], True)
            client.put(f"{API}/accounts/payments-prod/shared", json={"shared": False})
            self.assertFalse(rows()["payments-prod"]["is_shared"])
            self.assertEqual(client.put(f"{API}/accounts/nope/shared", json={"shared": True}).status_code, 404)

    def test_marking_accounts_shared_keeps_one_service_per_family(self):
        from app.onprem import store
        with TestClient(app) as client:
            r = client.put(f"{API}/accounts/payments-nonp/shared", json={"shared": True}).json()
            client.put(f"{API}/accounts/payments-prod/shared", json={"shared": True})
            aws = [s for s in store.services() if s.get("platform") == "aws"]
            self.assertEqual(len(aws), 1)
            self.assertEqual(r["service"], aws[0]["slug"])
            self.assertEqual({p["profile"] for p in aws[0]["places"]}, {"payments-nonp", "payments-prod"})
            home = client.get(f"{API}/home").json()["accounts"]
            self.assertEqual({a["family"] for a in home}, {"payments"})

    def test_share_all_marks_every_account(self):
        with TestClient(app) as client:
            r = client.post(f"{API}/accounts/shared-all").json()
            self.assertEqual((r["accounts"], r["services"]), (2, 1))
            home = client.get(f"{API}/home").json()["accounts"]
            self.assertTrue(all(a["is_shared"] for a in home))

    def test_accounts_in_a_shared_service_are_shared_by_default(self):
        with patch("app.onprem.store.aws_service_accounts", return_value=({"payments-nonp"}, set())), TestClient(app) as client:
            rows = {a["profile"]: a for a in client.get(f"{API}/home").json()["accounts"]}
            self.assertTrue(rows["payments-nonp"]["is_shared"])
            self.assertFalse(rows["payments-prod"]["is_shared"])
            client.put(f"{API}/accounts/payments-nonp/shared", json={"shared": False})  # an explicit choice wins
            rows = {a["profile"]: a for a in client.get(f"{API}/home").json()["accounts"]}
            self.assertFalse(rows["payments-nonp"]["is_shared"])


class NewTagTest(unittest.TestCase):
    def test_new_means_the_latest_sync_only(self):
        from app.api.aws_inventory_home import is_new
        last = {"a": "20261210T100000Z", "b": "20261201T100000Z"}  # b was not in the latest sync
        self.assertTrue(is_new("20261210T100000Z", "a", last, {}))
        self.assertFalse(is_new("20261201T100000Z", "b", last, {}))  # its own last sync, but not the latest one
        self.assertFalse(is_new("20261210T100000Z", "a", last, {"a": "20261210T100000Z"}))  # seen
