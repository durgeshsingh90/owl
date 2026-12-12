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


class IngressEndpointTest(unittest.TestCase):
    def test_details_and_export_endpoints(self):
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        from main import app

        project = {"id": 1, "name": "P", "code": "PRD-1", "cloud_accounts": [{"env": "dev", "cloud": "aws", "account_id": "1", "network_id": "vpc-a"}]}
        values = {"central_account": "9", "central_vpc": "vpc-c", "app_account": "1", "app_vpc": "vpc-a", "dns": "x.sep", "nlb": "n", "service_id": "vpce-svc-1", "port": "443", "notes": []}
        with patch("app.api.bmc_helix.load_project", return_value=project), patch("app.bmchelix.store.ensure"), \
                patch("app.bmchelix.ingress.pick", return_value=values):
            c = TestClient(app)
            r = c.get("/api/bmc-helix/ingress?project_id=1")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["envs"], ["dev"])
            self.assertEqual(r.json()["values"]["dev"]["service_id"], "vpce-svc-1")
            x = c.get("/api/bmc-helix/ingress/export?project_id=1&env=dev")
            self.assertEqual(x.status_code, 200)
            self.assertIn("spreadsheetml", x.headers["content-type"])


class CentralVpcTest(unittest.TestCase):
    PROJECT = {"id": 1, "name": "P", "code": "X", "cloud_accounts": [{"env": "dev", "cloud": "aws", "account_id": "1", "network_id": "vpc-a"}]}
    ACCOUNTS = {"accounts": [{"account_id": "9", "profile": "mc-centralized-endpoint-service-nonp"}]}

    def run_pick(self, vpcs, via_endpoint=()):
        eps = [{"vpc_id": "vpc-a", "endpoint_service_name": "vpce-svc-1", "record_names": ["x.sep"]}]
        with patch("app.bmchelix.sharedlink.endpoint_services", return_value=eps), patch("app.bmchelix.inventory.aws_accounts", return_value=self.ACCOUNTS), \
                patch("app.bmchelix.inventory.aws_networks", return_value=vpcs), \
                patch("app.bmchelix.ingress._vpc_of_endpoint", return_value=[{"vpc_id": v, "name": ""} for v in via_endpoint]):
            return ingress.pick(self.PROJECT, "dev")

    def test_vpc_holding_the_endpoint_is_used_when_no_name_says_the_environment(self):
        two = [{"vpc_id": "vpc-1", "name": "", "region": "r"}, {"vpc_id": "vpc-2", "name": "", "region": "r"}]
        self.assertEqual(self.run_pick(two, via_endpoint=["vpc-2"])["central_vpc"], "vpc-2")

    def test_the_vpc_tagged_with_the_project_ids_wins_among_many(self):
        many = [{"vpc_id": f"vpc-{i}", "name": "dev", "region": "r"} for i in range(4)]
        texts = {"vpc-0": "dev", "vpc-1": "dev 1", "vpc-2": "dev uuid-xyz-1234 1", "vpc-3": "dev"}
        project = {**self.PROJECT, "tech_assets": [{"asset_id": "TA-9", "uuid": "uuid-xyz-1234"}]}
        with patch("app.bmchelix.ingress._vpc_texts", return_value=texts):
            self.assertEqual(ingress.choose_central(project, "dev", "9", many, [])[0][0]["vpc_id"], "vpc-2")
            # all four named for dev and none tagged with the project: no guess
            self.assertEqual(ingress.choose_central(self.PROJECT, "dev", "9", many, [])[0], [])

    def test_the_vpc_named_centralized_ingress_from_mastercard_is_used(self):
        vpcs = [{"vpc_id": "vpc-04201", "name": "omnius-centralized-ingress-from-mastercard", "region": "r"},
                {"vpc_id": "vpc-072a0", "name": "centralized-ingress-from-mastercard", "region": "r"},
                {"vpc_id": "vpc-0aaa9", "name": "centralized-egress-to-mastercard", "region": "r"}]
        with patch("app.bmchelix.ingress._nlb_vpcs", return_value=["vpc-0aaa9"]):
            self.assertEqual(self.run_pick(vpcs)["central_vpc"], "vpc-072a0")

    def test_the_vpc_holding_the_centralized_nlb_is_used(self):
        many = [{"vpc_id": f"vpc-{i}", "name": "x", "region": "r"} for i in range(5)]
        with patch("app.bmchelix.ingress._nlb_vpcs", return_value=["vpc-3"]):
            self.assertEqual(self.run_pick(many)["central_vpc"], "vpc-3")

    def test_several_nlb_vpcs_are_narrowed_by_environment_name(self):
        many = [{"vpc_id": "vpc-1", "name": "central-prod", "region": "r"}, {"vpc_id": "vpc-2", "name": "central-dev", "region": "r"}]
        with patch("app.bmchelix.ingress._nlb_vpcs", return_value=["vpc-1", "vpc-2"]), \
                patch("app.bmchelix.ingress._vpc_texts", return_value={"vpc-1": "central-prod", "vpc-2": "central-dev"}):
            self.assertEqual(self.run_pick(many)["central_vpc"], "vpc-2")

    def test_a_picked_centralized_vpc_wins_and_the_account_vpcs_are_offered(self):
        two = [{"vpc_id": "vpc-1", "name": "a", "region": "r"}, {"vpc_id": "vpc-2", "name": "b", "region": "r"}]
        with patch("app.bmchelix.sharedlink._pins", return_value={"UC-2 central": {"dev": "vpc-2"}}), patch("app.bmchelix.ingress._nlb_vpcs", return_value=["vpc-1"]):
            v = self.run_pick(two)
        self.assertEqual((v["central_vpc"], v["central_pin"], len(v["central_options"])), ("vpc-2", "vpc-2", 2))

    def test_missing_vpc_says_why(self):
        two = [{"vpc_id": "vpc-1", "name": "a", "region": "r"}, {"vpc_id": "vpc-2", "name": "b", "region": "r"}]
        v = self.run_pick(two)
        self.assertEqual(v["central_vpc"], "")
        self.assertTrue(any("none can be tied" in n for n in v["notes"]))
        self.assertTrue(any("has no VPC" in n for n in self.run_pick([])["notes"]))
