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
        for name in ("aws_inventory.py", "aws_db.py", "aws_boto.py"):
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
        slow = self.root / "slow_login.py"  # a login waiting for the browser
        slow.write_text("import time\ntime.sleep(60)\n")
        config = self.root / "aws-config"
        config.write_text(f"[profile a-dev]\nsso_account_id = {NONP}\n")
        script = self.root / "aws_login.py"
        script.write_text("raise SystemExit('the old script must not run')\n")
        inv.write_json(self.root / "aws_accounts.json", {"settings": {}, "accounts": {"a-dev": {}}})
        with patch.dict(os.environ, {"OWL_AWS_CONFIG": str(config)}), patch("app.api.aws_inventory_home.BUILTIN_LOGIN", slow), \
                TestClient(app) as client:
            client.put(f"{API}/login/settings", json={"script": str(script)})
            started = client.post(f"{API}/login", json={}).json()
            self.assertIn("slow_login.py", started["command"])  # OWL's own login, not the saved script
            self.assertNotIn(str(script), started["command"])
            self.assertTrue(client.get(f"{API}/login").json()["running"])
            self.assertEqual(client.post(f"{API}/login/stop", json={}).status_code, 200)
            stopped = client.get(f"{API}/login").json()
            self.assertEqual((stopped["state"], stopped["running"]), ("stopped", False))
            self.assertEqual(client.post(f"{API}/login/stop", json={}).status_code, 409)

    def test_built_in_login_uses_boto3(self):
        """OWL logs in itself: the profile is found by account number or name; an account that is signed in already is not
        logged in again; one that is not goes through the boto3 device sign-in; each result is written as it goes."""
        import importlib
        import json as _json
        config = self.root / "aws-config"
        config.write_text(f"[profile a-dev]\nsso_account_id = {NONP}\n\n[profile b-prod]\nsso_account_id = {PROD}\n\n[profile c-x]\nsso_account_id = 333333333333\n")
        with patch.dict(os.environ, {"OWL_AWS_CONFIG": str(config)}):
            login = importlib.import_module("app.aws_login")
            importlib.reload(login)
            calls = []
            def signed_in(profile, settings=None):
                calls.append(("check", profile))
                ok = profile == "a-dev" or ("login", profile) in calls
                return ok, "" if ok else "The SSO session associated with this profile has expired"
            def sign_in(profile, **kw):
                calls.append(("login", profile))
                if profile == "c-x":
                    raise login.aws_boto.AwsError("AccessDeniedException", "The sign-in was denied in the browser.")
                return True
            result = self.root / "result.json"
            with patch.object(login.aws_boto, "signed_in", signed_in), patch.object(login.aws_boto, "login", sign_in):
                code = login.main(["--result", str(result), NONP, "b-prod", "333333333333"])
        done = _json.loads(result.read_text())
        self.assertEqual(code, 1)
        self.assertTrue(done[NONP]["ok"] and done["b-prod"]["ok"])
        self.assertFalse(done["333333333333"]["ok"])
        self.assertIn("denied", done["333333333333"]["error"])
        self.assertNotIn(("login", "a-dev"), calls)  # signed in already
        self.assertIn(("login", "b-prod"), calls)

    def test_check_says_who_is_already_signed_in(self):
        inv.write_json(self.root / "aws_accounts.json", {"settings": {}, "accounts": {"a-dev": {}, "b-prod": {}}})
        fake = lambda profile: (profile != "b-prod", "" if profile != "b-prod" else "The SSO session has expired")
        with patch("app.api.aws_inventory_home.ask_signed_in", fake), TestClient(app) as client:
            r = client.post(f"{API}/login/check", json={"profiles": ["a-dev", "b-prod"]})
            self.assertEqual(r.json()["profiles"], {"a-dev": True, "b-prod": False})
            self.assertIn("b-prod", r.json()["errors"])
            self.assertEqual(client.post(f"{API}/login/check", json={"profiles": ["nope"]}).status_code, 404)

    def test_each_account_signs_in_on_its_own(self):
        """Each Sign in button starts its own login process; the sign-in table (a live check) says who is in."""
        import sys
        marker = self.root / "signed-in"
        login = self.root / "fake_login.py"  # stands in for aws_login.py: signs in, then reports it as the real one does
        login.write_text("import sys, json, pathlib\nargs = sys.argv[1:]\nresult = args[args.index('--result') + 1]\n"
                         f"pathlib.Path({str(marker)!r}).write_text('x')\n"
                         "pathlib.Path(result).write_text(json.dumps({a: {'profile': a, 'ok': True} for a in args[2:]}))\n")
        inv.write_json(self.root / "aws_accounts.json", {"settings": {}, "accounts": {"a-dev": {"account_id": "111"}, "b-prod": {"account_id": "222"}}})
        fake = lambda profile: (True, "") if profile == "a-dev" or marker.exists() else (False, "token expired")
        with patch("app.api.aws_inventory_home.ask_signed_in", fake), patch("app.api.aws_inventory_home.BUILTIN_LOGIN", login), \
                TestClient(app) as client:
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


class SsoAccountsTest(HomeScreensTest):
    def test_every_account_of_the_sso_sign_in_is_listed(self):
        config = self.root / "cfg"
        config.write_text(f"[profile payments-nonp]\nsso_account_id = {NONP}\n")
        import aws_boto as boto
        accounts = [{"accountId": NONP, "accountName": "Payments NonP"}, {"accountId": "999999999999", "accountName": "Other"}]
        with patch.dict(os.environ, {"OWL_AWS_CONFIG": str(config)}), patch.object(boto, "sso_profiles", lambda: ["payments-nonp"]), \
                patch.object(boto, "list_sso_accounts", lambda *a, **k: accounts), TestClient(app) as client:
            r = client.get(f"{API}/sso/accounts").json()
        rows = {a["account_id"]: a for a in r["accounts"]}
        self.assertEqual(r["total"], 2)
        self.assertTrue(rows[NONP]["in_inventory"])
        self.assertEqual(rows[NONP]["profiles"], ["payments-nonp"])
        self.assertEqual(rows["999999999999"]["profiles"], [])
        self.assertFalse(rows["999999999999"]["in_inventory"])


class DismissLoginTest(HomeScreensTest):
    def test_an_old_failed_login_notice_can_be_dismissed(self):
        aws_login_module  # noqa: B018
        from app.api import aws_inventory_home as home
        with TestClient(app) as client:
            home.write_login({"state": "failed", "finished": "2026-12-10T22:10:00", "message": "SSL", "profiles": {"a": {"status": "failed"}}})
            self.assertEqual(client.get(f"{API}/login").json()["state"], "failed")
            self.assertEqual(client.post(f"{API}/login/dismiss", json={}).status_code, 200)
            after = client.get(f"{API}/login").json()
            self.assertEqual((after["state"], after["message"]), ("dismissed", ""))
            self.assertIn("a", after["profiles"])


class SessionTimerTest(HomeScreensTest):
    def test_a_session_lasts_twelve_hours_from_its_sign_in_and_a_new_login_resets_it(self):
        from app import aws_signin as store
        now = time.time()
        with TestClient(app):
            store.record_check("a-dev", True, "", now - 3600)
            first = store.get("a-dev")
            self.assertAlmostEqual(first["signed_at"], now - 3600, delta=1)
            self.assertAlmostEqual(first["expires_at"], now - 3600 + 12 * 3600, delta=1)
            store.record_check("a-dev", True, "", now - 3600)  # the same session
            self.assertEqual(store.get("a-dev")["signed_at"], first["signed_at"])
            store.record_check("a-dev", True, "", now - 10)  # a new login
            self.assertAlmostEqual(store.get("a-dev")["signed_at"], now - 10, delta=1)
            store.record_check("a-dev", False, "expired")
            self.assertIsNone(store.get("a-dev")["signed_at"])


class HistoryCopyTest(unittest.TestCase):
    def test_a_history_copy_that_fails_does_not_stop_the_scan(self):
        class Run:
            settings = {"keep_history": True}
            id = "r1"
            out = Path(tempfile.mkdtemp())
        (Run.out / "111" / "x").mkdir(parents=True)
        (Run.out / "111" / "x" / "f.json").write_text("{}")
        with patch("aws_inventory.shutil.copy2", side_effect=OSError("path too long")):
            inv.archive(Run, {"account_id": "111"}, "x/f.json")  # logged, not raised
        inv.archive(Run, {"account_id": "111"}, "x/f.json")
        self.assertTrue((Run.out / "_history" / "r1" / "111" / "x" / "f.json").exists())


class SharedFamilyTest(HomeScreensTest):
    def test_marking_one_environment_shared_marks_every_environment_of_it(self):
        inv.write_json(self.root / "aws_accounts.json", {"settings": {}, "accounts": {
            "mc-spm-edge-site-nonp": {}, "mc-spm-edge-site-prod": {}, "mc-spm-edge-site-work": {}, "other-prod": {}}})
        with TestClient(app) as client:
            r = client.put(f"{API}/accounts/mc-spm-edge-site-nonp/shared", json={"shared": True}).json()
            self.assertEqual(sorted(r["profiles"]), ["mc-spm-edge-site-nonp", "mc-spm-edge-site-prod", "mc-spm-edge-site-work"])
            rows = {a["profile"]: a["is_shared"] for a in client.get(f"{API}/home").json()["accounts"]}
            self.assertEqual([p for p, v in rows.items() if v], sorted(r["profiles"]))
            client.put(f"{API}/accounts/mc-spm-edge-site-prod/shared", json={"shared": False})
            rows = {a["profile"]: a["is_shared"] for a in client.get(f"{API}/home").json()["accounts"]}
            self.assertFalse(any(rows[p] for p in r["profiles"]))


class SharedServiceEnvsTest(HomeScreensTest):
    def test_a_shared_service_lists_every_environment_including_dev_and_work_from_the_aws_config(self):
        config = self.root / "cfg"
        config.write_text("".join(f"[profile mc-spm-edge-site-{w}]\nsso_account_id = {n}\n" for w, n in
                                  (("dev", "111111111111"), ("work", "222222222222"), ("nonp", "333333333333"), ("prod", "444444444444"))))
        inv.write_json(self.root / "aws_accounts.json", {"settings": {}, "accounts": {
            "mc-spm-edge-site-nonp": {"account_id": "333333333333"}, "mc-spm-edge-site-prod": {"account_id": "444444444444"}}})
        with patch.dict(os.environ, {"OWL_AWS_CONFIG": str(config)}), TestClient(app) as client:
            client.put(f"{API}/accounts/mc-spm-edge-site-nonp/shared", json={"shared": True})
            listed = client.get("/api/onprem-inventory/services").json()["services"]
        aws = [s for s in listed if s["platform"] == "aws"]
        self.assertEqual(len(aws), 1)  # one service for the family
        self.assertEqual([p["profile"] for p in aws[0]["places"]],
                         ["mc-spm-edge-site-dev", "mc-spm-edge-site-work", "mc-spm-edge-site-nonp", "mc-spm-edge-site-prod"])
