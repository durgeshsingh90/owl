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
    for acct, region, service, type_, rid, name, arn, vpc, data in rows:
        db.execute("INSERT INTO resources (account_id, region, service, type, resource_id, name, arn, vpc_id, data) VALUES (?,?,?,?,?,?,?,?,?)",
                   (acct, region, service, type_, rid, name, arn, vpc, json.dumps(data)))
    return db


DEST = {"name": "SPM", "accounts": {"dev": SPM_DEV}}
PROJECT = {"id": 1, "name": "Pay", "onprem_services": ["spm"], "cloud_accounts": [
    {"env": "dev", "cloud": "aws", "account_id": APP_DEV, "account_name": "pay-dev", "region": "eu-west-1", "network_id": "vpc-app1"}]}
KNOWN = {SPM_DEV: {"account_id": SPM_DEV, "name": "mc-spm-dev", "profile": "mc-spm-dev", "regions": ["eu-west-1"]}}


class SharedLinkTest(unittest.TestCase):
    def run_with(self, fn, dests=(DEST,)):
        with patch.object(sharedlink, "destinations", return_value=list(dests)), \
                patch("app.bmchelix.inventory.aws_account", side_effect=lambda a: KNOWN.get(a)), \
                patch("app.bmchelix.inventory._aws_db", side_effect=lambda: (inventory_db(), "x")):
            return fn()

    def test_destination_is_the_account_picked_and_what_the_inventory_holds(self):
        d = self.run_with(lambda: sharedlink.destination(DEST, "dev"))
        self.assertEqual((d["account_id"], d["region"]), (SPM_DEV, "eu-west-1"))
        e = d["endpoints"][0]
        self.assertEqual((e["vpc_id"], e["dns_name"], e["ports"], e["endpoint_service_name"]),
                         ("vpc-spm1", "spm.example.invalid", [443, 8443], "com.amazonaws.vpce.eu-west-1.vpce-svc-1"))

    def test_missing_pieces_are_said(self):
        self.assertIn("No AWS account picked for Stage", self.run_with(lambda: sharedlink.destination(DEST, "stage"))["note"])
        other = {"name": "X", "accounts": {"dev": SPM_PROD}}
        self.assertIn("not in AWS Inventory", self.run_with(lambda: sharedlink.destination(other, "dev"))["note"])
        KNOWN[SPM_PROD] = {"account_id": SPM_PROD, "name": "p", "profile": "p", "regions": []}
        try:
            self.assertIn("no VPC endpoint service", self.run_with(lambda: sharedlink.destination(other, "dev"))["note"])
        finally:
            KNOWN.pop(SPM_PROD)

    def test_source_is_the_projects_account_and_a_destination_is_picked_by_name(self):
        built = self.run_with(lambda: {s["key"]: s for s in sharedlink.build(PROJECT)}, (DEST, {"name": "Other", "accounts": {}}))
        self.assertEqual(built["SPM"]["envs"]["dev"]["source"], {"env": "dev", "account_id": APP_DEV, "account_name": "pay-dev",
                                                                 "vpc_id": "vpc-app1", "region": "eu-west-1"})
        self.assertTrue(built["SPM"]["picked"])
        self.assertFalse(built["Other"]["picked"])
        self.assertIn("No AWS account", built["SPM"]["envs"]["stage"]["source"]["note"])
        self.assertTrue(sharedlink.matches("spm", "Mc SPM service") and not sharedlink.matches("spm", "spmx") and not sharedlink.matches("", "x"))

    def test_clean_keeps_a_name_and_valid_account_numbers(self):
        got = sharedlink.clean([{"name": " SPM  ", "accounts": {"dev": SPM_DEV, "prod": "abc", "x": SPM_DEV}}, {"name": "spm"}, {"name": ""}])
        self.assertEqual(got, [{"name": "SPM", "accounts": {"dev": SPM_DEV}}])


if __name__ == "__main__":
    unittest.main()
