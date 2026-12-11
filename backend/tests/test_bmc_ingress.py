"""UC-2 (ingress / PrivateLink) Excel: the sheet is filled from the project and AWS Inventory."""
import io
import unittest
from unittest.mock import patch

from openpyxl import load_workbook

from app.bmchelix import excel, ingress

PROJECT = {"name": "Stablecoin Security", "cloud_accounts": [
    {"env": "dev", "cloud": "aws", "account_id": "502263855347", "network_id": "vpc-0b3ebeff3f0bef813"},
    {"env": "prod", "cloud": "aws", "account_id": "999999999999", "network_id": ""}]}
ENDPOINTS = [
    {"vpc_id": "vpc-0b3ebeff3f0bef813", "record_names": ["test-stablecoin-security-gateway.test.aws-us-east-1.sep"], "dns_name": "x",
     "lb_dns": "a52cb0d7.elb.us-east-1.amazonaws.com", "endpoint_service_name": "vpce-svc-011668eb4bf7b2d11", "ports": [443], "hints": ""},
    {"vpc_id": "vpc-other", "record_names": [], "dns_name": "", "lb_dns": "", "endpoint_service_name": "vpce-svc-other", "ports": [80], "hints": ""}]


class IngressTest(unittest.TestCase):
    def run_build(self, env="dev"):
        accounts = {"accounts": [{"account_id": "006801292500", "profile": "mc-centralized-endpoint-service-nonp"}]}
        networks = [{"region": "us-east-1", "vpc_id": "vpc-072a0cf466710d53f", "name": "central-work-vpc"}]
        with patch("app.bmchelix.sharedlink.endpoint_services", return_value=ENDPOINTS), \
                patch("app.bmchelix.inventory.aws_accounts", return_value=accounts), \
                patch("app.bmchelix.inventory.aws_networks", return_value=networks):
            return ingress.build(PROJECT, env)

    def test_the_sheet_has_the_template_layout_and_the_picked_values(self):
        wb, expected = self.run_build("dev")
        self.assertEqual(wb.sheetnames, ["Summary", "From outside AWS"])
        ws = wb["From outside AWS"]
        self.assertIn("ingress connectivity - Create centralized NLB/privatelink(Dev)", ws["B1"].value)
        self.assertEqual((ws["B3"].value, ws["C4"].value, ws["C5"].value), ("Source - Centralized VPC", "006801292500", "vpc-072a0cf466710d53f"))
        self.assertEqual((ws["B9"].value, ws["C10"].value, ws["C11"].value), ("Application VPC", "502263855347", "vpc-0b3ebeff3f0bef813"))
        self.assertEqual([ws.cell(r, 2).value for r in range(12, 16)],
                         ["DnsName - SEP URL", "NLB DNS name", "VPC endpoint service ID", "ServiceDestinationPort"])
        values = [ws.cell(r, 3).value for r in range(3, 20)]
        for want in ("006801292500", "502263855347", "vpc-0b3ebeff3f0bef813", "test-stablecoin-security-gateway.test.aws-us-east-1.sep",
                     "a52cb0d7.elb.us-east-1.amazonaws.com", "vpce-svc-011668eb4bf7b2d11", "443"):
            self.assertIn(want, values)
        self.assertNotIn("vpce-svc-other", values)  # only the project's VPC
        text = [ws.cell(r, 2).value for r in range(3, 30) if ws.cell(r, 2).value]
        self.assertIn("Outcome of this task will be:", text)
        self.assertIn("Create centralized NLB", text)
        self.assertTrue(all(isinstance(k, tuple) for k in expected))

    def test_missing_pieces_are_noted_not_invented(self):
        with patch("app.bmchelix.sharedlink.endpoint_services", return_value=[]), \
                patch("app.bmchelix.inventory.aws_accounts", return_value={"accounts": []}):
            wb, _ = ingress.build(PROJECT, "prod")
        ws = wb["From outside AWS"]
        notes = [ws.cell(r, 2).value for r in range(3, 40) if str(ws.cell(r, 2).value or "").startswith("Note:")]
        self.assertTrue(any("not in AWS Inventory" in n for n in notes))
        self.assertTrue(any("no VPC endpoint service" in n for n in notes))

    def test_a_value_that_is_not_there_yet_is_a_dash(self):
        with patch("app.bmchelix.sharedlink.endpoint_services", return_value=[]), \
                patch("app.bmchelix.inventory.aws_accounts", return_value={"accounts": []}):
            wb, expected = ingress.build({"name": "P", "cloud_accounts": []}, "dev")
        ws = wb["From outside AWS"]
        self.assertEqual([ws.cell(r, 3).value for r in (4, 5, 10, 11, 12, 13, 14, 15)], ["-"] * 8)
        self.assertTrue(all(v == "-" for v in expected.values()))
