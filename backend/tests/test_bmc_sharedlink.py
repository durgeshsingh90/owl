"""BMC Helix: source and destination of a project's connection to SPM / SAS (synthetic accounts)."""
import json
import sqlite3
import unittest
from unittest.mock import patch

from app.bmchelix import sharedlink

SPM_DEV, SPM_PROD, APP_DEV = "555555555555", "666666666666", "111111111111"
NLB = "arn:aws:elasticloadbalancing:eu-west-1:555555555555:loadbalancer/net/spm/abc"


def inventory_db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE resources (id INTEGER PRIMARY KEY, account_id TEXT, region TEXT, service TEXT, type TEXT, "
               "resource_id TEXT, name TEXT, arn TEXT, vpc_id TEXT, data TEXT)")
    rows = [
        (SPM_DEV, "eu-west-1", "ec2", "ec2/vpc_endpoint_services", "vpce-svc-1", "", "", "",
         {"ServiceName": "com.amazonaws.vpce.eu-west-1.vpce-svc-1", "NetworkLoadBalancerArns": [NLB],
          "PrivateDnsName": "spm.example.invalid", "BaseEndpointDnsNames": ["vpce-svc-1.eu-west-1.vpce.amazonaws.com"]}),
        (SPM_DEV, "eu-west-1", "elbv2", "elbv2/load_balancers", NLB, "spm", NLB, "vpc-spm1", {"DNSName": "spm-nlb.example.invalid", "VpcId": "vpc-spm1"}),
        (SPM_DEV, "eu-west-1", "elbv2", "elbv2/listeners", "l1", "", "", "", {"LoadBalancerArn": NLB, "Port": 8443}),
        (SPM_DEV, "eu-west-1", "elbv2", "elbv2/listeners", "l2", "", "", "", {"LoadBalancerArn": NLB, "Port": 443}),
    ]
    db.execute("CREATE TABLE dns_records (resource INTEGER, zone_id TEXT, zone_name TEXT, private_zone INTEGER, name TEXT, type TEXT, ttl INTEGER, "
               "record_values TEXT, alias_target TEXT, lookup_status TEXT, lookup_addresses TEXT)")
    db.execute("INSERT INTO resources (id, account_id, type, resource_id) VALUES (900, ?, 'route53/hosted_zones', 'z1')", (SPM_DEV,))
    for name, target in [("spm.test.example.invalid.", "spm-nlb.example.invalid."), ("other.test.example.invalid.", "other-nlb.example.invalid.")]:
        db.execute("INSERT INTO dns_records (resource, name, type, record_values, alias_target) VALUES (900, ?, 'A', '[]', ?)", (name, target))
    for acct, region, service, type_, rid, name, arn, vpc, data in rows:
        db.execute("INSERT INTO resources (account_id, region, service, type, resource_id, name, arn, vpc_id, data) VALUES (?,?,?,?,?,?,?,?,?)",
                   (acct, region, service, type_, rid, name, arn, vpc, json.dumps(data)))
    return db


DEST = {"name": "SPM", "base": "mc-spm-edge-site"}
PROJECT = {"id": 1, "name": "Pay", "onprem_services": ["spm"], "cloud_accounts": [
    {"env": "dev", "cloud": "aws", "account_id": APP_DEV, "account_name": "pay-dev", "region": "eu-west-1", "network_id": "vpc-app1"}]}
ACCOUNTS = [{"account_id": SPM_DEV, "name": "spm nonp", "profile": "mc-spm-edge-site-nonp", "regions": ["eu-west-1"]},
            {"account_id": SPM_PROD, "name": "spm prod", "profile": "mc-spm-edge-site-prod", "regions": ["eu-west-1"]}]


class SharedLinkTest(unittest.TestCase):
    def run_with(self, fn, dests=(DEST,)):
        with patch.object(sharedlink, "destinations", return_value=list(dests)), \
                patch("app.bmchelix.inventory.aws_accounts", return_value={"ready": True, "accounts": ACCOUNTS}), \
                patch("app.bmchelix.inventory._aws_db", side_effect=lambda: (inventory_db(), "x")):
            return fn()

    def test_destination_is_the_nonp_or_prod_account_and_what_the_inventory_holds(self):
        d = self.run_with(lambda: sharedlink.destination(DEST, "dev"))
        self.assertEqual((d["account_id"], d["profile"], d["region"]), (SPM_DEV, "mc-spm-edge-site-nonp", "eu-west-1"))
        self.assertEqual(self.run_with(lambda: sharedlink.destination(DEST, "stage"))["account_id"], SPM_DEV)
        for env in ("mtf", "prod"):
            self.assertEqual(self.run_with(lambda: sharedlink.destination(DEST, env))["profile"], "mc-spm-edge-site-prod")
        e = d["endpoints"][0]
        # The DNS name is the Route 53 record that points at the service's load balancer, not the load balancer's own name.
        self.assertEqual((e["vpc_id"], e["dns_name"], e["ports"], e["endpoint_service_name"]),
                         ("vpc-spm1", "spm.test.example.invalid", [443, 8443], "vpce-svc-1"))  # the service id, as in the sheet

    def test_a_second_vpc_goes_to_its_environment_by_name_or_tag_not_by_id(self):
        def make():
            return self.two_vpcs()

        with patch("app.bmchelix.inventory.aws_accounts", return_value={"ready": True, "accounts": ACCOUNTS}), \
                patch("app.bmchelix.inventory._aws_db", side_effect=lambda: (make(), "x")):
            dev = sharedlink.destination(DEST, "dev")
            stage = sharedlink.destination(DEST, "stage")
        self.assertEqual([e["vpc_id"] for e in dev["endpoints"]], ["vpc-spm1"])
        self.assertEqual([e["vpc_id"] for e in stage["endpoints"]], ["vpc-spm2"])

    def test_a_picked_vpc_wins_and_the_page_lists_every_vpc_of_the_account(self):
        with patch("app.bmchelix.store.settings", return_value={"shared_vpc_pins": {"SPM": {"stage": "vpc-spm2"}}}):
            spm = next(d for d in sharedlink.destinations() if d["name"] == "SPM")
        self.assertEqual(spm["vpcs"]["stage"], "vpc-spm2")
        self.assertIn("dev", spm["vpcs"])  # the built-in pin is kept
        dest = {**DEST, "vpcs": {"stage": "vpc-spm2"}}
        with patch("app.bmchelix.inventory.aws_accounts", return_value={"ready": True, "accounts": ACCOUNTS}), \
                patch("app.bmchelix.inventory._aws_db", side_effect=lambda: (self.two_vpcs(), "x")), \
                patch("app.bmchelix.inventory.aws_networks", return_value=[
                    {"region": "eu-west-1", "vpc_id": "vpc-spm1", "name": "a"}, {"region": "eu-west-1", "vpc_id": "vpc-none", "name": "b"}]):
            stage = sharedlink.destination(dest, "stage")
        self.assertEqual([e["vpc_id"] for e in stage["endpoints"]], ["vpc-spm2"])
        self.assertEqual(stage["pinned"], "vpc-spm2")
        self.assertEqual([(v["vpc_id"], v["has_service"]) for v in stage["vpc_options"]], [("vpc-spm1", True), ("vpc-none", False)])

    @staticmethod
    def two_vpcs():
        db = inventory_db()
        nlb2 = NLB.replace("spm/abc", "spm2/def")
        for rid, type_, name, vpc, data in [
                ("vpce-svc-2", "ec2/vpc_endpoint_services", "", "", {"ServiceName": "com.amazonaws.vpce.eu-west-1.vpce-svc-2", "NetworkLoadBalancerArns": [nlb2],
                                                                      "PrivateDnsName": "spm2.example.invalid"}),
                (nlb2, "elbv2/load_balancers", "spm2", "vpc-spm2", {"DNSName": "x", "VpcId": "vpc-spm2"}),
                ("vpc-spm1", "ec2/vpcs", "", "", {"Tags": [{"Key": "Name", "Value": "spm-dev-vpc"}]}),
                ("vpc-spm2", "ec2/vpcs", "spm-nonprod-stage", "", {})]:
            db.execute("INSERT INTO resources (account_id, region, service, type, resource_id, name, arn, vpc_id, data) VALUES (?,?,?,?,?,?,?,?,?)",
                       (SPM_DEV, "eu-west-1", "x", type_, rid, name, rid if "load" in type_ else "", vpc, json.dumps(data)))
        return db

    def test_a_pinned_vpc_wins_and_the_sheet_follows_the_layout(self):
        import io

        from openpyxl import load_workbook
        pinned = {**DEST, "vpcs": {"dev": "vpc-spm1"}}
        with patch("app.bmchelix.inventory.aws_accounts", return_value={"ready": True, "accounts": ACCOUNTS}), \
                patch("app.bmchelix.inventory._aws_db", side_effect=lambda: (self.two_vpcs(), "x")):
            self.assertEqual([e["vpc_id"] for e in sharedlink.destination(pinned, "dev")["endpoints"]], ["vpc-spm1"])
            self.assertIn("has no VPC endpoint service", sharedlink.destination({**DEST, "vpcs": {"dev": "vpc-zzz"}}, "dev")["note"])
            with patch.object(sharedlink, "destinations", return_value=[pinned]):
                services = sharedlink.build(PROJECT)
        data = sharedlink.workbook(PROJECT, "dev", services)
        book = load_workbook(io.BytesIO(data))
        self.assertEqual(book.sheetnames, ["Summary", "AWS account to account connecti"])
        ws = book["AWS account to account connecti"]
        cells = [[c.value for c in r] for r in ws.iter_rows()]
        flat = [v for r in cells for v in r if v]
        self.assertIn("AWS VPC to VPC connectivity (From Pay VPC To SPM - Dev)", flat)
        self.assertIn("Connectivity #1 - Pay Dev to SPM Non P", flat)
        for label in ("Source", "Destination", "AWS account no", "VPC id (env)", "Region", "DNS name/URL", "Destination Ports", "VPC endpoint service name"):
            self.assertIn(label, flat)
        self.assertIn(SPM_DEV, flat)
        self.assertIn("vpc-app1", flat)
        # the layout of the template: tables in B:C, a yellow heading in B, three empty rows between Source and Destination
        rows = {r[1].value: r[1].row for r in ws.iter_rows() if r[1].value}
        self.assertEqual((rows["Connectivity #1 - Pay Dev to SPM Non P"], rows["Source"], rows["Destination"]), (5, 6, 13))
        self.assertEqual(ws["B5"].fill.fgColor.rgb[-6:], "FFFF00")
        summary = [[c.value for c in r] for r in book["Summary"].iter_rows()]
        self.assertEqual(len(summary), 2)

    def test_work_vpc_is_dev_and_the_other_nonp_vpc_is_stage(self):
        eps = [{"vpc_id": "a", "hints": "mastercard-nonp-work-default-vpc"}, {"vpc_id": "b", "hints": "mastercard-nonp-nonp-default-vpc"}]
        self.assertEqual([e["vpc_id"] for e in sharedlink.for_env(eps, "dev")[0]], ["a"])
        self.assertEqual([e["vpc_id"] for e in sharedlink.for_env(eps, "stage")[0]], ["b"])

    def test_the_note_says_what_the_account_does_have(self):
        eps = [{"vpc_id": "vpc-1", "endpoint_service_name": "vpce-svc-1", "hints": "work-spm-edge"}]
        found, note = sharedlink.for_env(eps, "stage")
        self.assertEqual(found, [])
        self.assertIn("vpc-1 (vpce-svc-1) named for dev", note)

    def test_prod_shows_only_prod_and_mtf_only_mtf(self):
        eps = [{"vpc_id": "p", "hints": "mc-prod-vpc"}, {"vpc_id": "m", "hints": "mc-mtf-vpc"}, {"vpc_id": "pm", "hints": "mc-prod-mtf-vpc"},
               {"vpc_id": "u", "hints": "shared-vpc"}]
        self.assertEqual([e["vpc_id"] for e in sharedlink.for_env(eps, "prod")[0]], ["p"])
        self.assertEqual([e["vpc_id"] for e in sharedlink.for_env(eps, "mtf")[0]], ["m", "pm"])
        # nothing names prod: the unnamed ones are production's; MTF never borrows them
        plain = [{"vpc_id": "m", "hints": "mc-mtf-vpc"}, {"vpc_id": "u", "hints": "shared-vpc"}]
        self.assertEqual([e["vpc_id"] for e in sharedlink.for_env(plain, "prod")[0]], ["u"])
        self.assertEqual(sharedlink.for_env([{"vpc_id": "u", "hints": "shared-vpc"}], "mtf")[0], [])

    def test_vpcs_that_name_no_environment_are_all_shown_with_a_note(self):
        self.assertEqual(sharedlink.env_in("mc-nonprod-vpc"), set())
        eps = [{"hints": "a"}, {"hints": "b"}]
        got, note = sharedlink.for_env(eps, "dev")
        self.assertEqual((len(got), "name no environment" in note), (2, True))
        self.assertEqual(sharedlink.for_env([{"hints": "x-prod"}], "dev")[0], [])

    def test_missing_pieces_are_said(self):
        self.assertIn("no VPC endpoint service", self.run_with(lambda: sharedlink.destination(DEST, "prod"))["note"])
        other = {"name": "SAS", "base": "mc-secureaccess"}
        self.assertIn("mc-secureaccess-nonp is not in AWS Inventory", self.run_with(lambda: sharedlink.destination(other, "dev"))["note"])
        self.assertIn("No profile base", self.run_with(lambda: sharedlink.destination({"name": "X", "base": ""}, "dev"))["note"])

    def test_source_is_the_projects_account_and_a_destination_is_picked_by_name(self):
        built = self.run_with(lambda: {s["key"]: s for s in sharedlink.build(PROJECT)}, (DEST, {"name": "Other", "base": "x"}))
        self.assertEqual(built["SPM"]["envs"]["dev"]["source"], {"env": "dev", "account_id": APP_DEV, "account_name": "pay-dev",
                                                                 "vpc_id": "vpc-app1", "region": "eu-west-1"})
        self.assertTrue(built["SPM"]["picked"])
        self.assertFalse(built["Other"]["picked"])
        self.assertIn("No AWS account", built["SPM"]["envs"]["stage"]["source"]["note"])
        self.assertTrue(sharedlink.matches("spm", "Mc SPM service") and not sharedlink.matches("spm", "spmx") and not sharedlink.matches("", "x"))

    def test_spm_and_sas_are_fixed(self):
        self.assertEqual([d["name"] for d in sharedlink.destinations()], ["SPM", "SAS"])


if __name__ == "__main__":
    unittest.main()
