"""UC-10: user authenticated access, the firewall review form."""
import io
import unittest
from unittest.mock import patch

from app.bmchelix import uaa
from fastapi.testclient import TestClient
from main import app
from openpyxl import load_workbook

PROJECT = {"id": 1, "name": "P", "code": "PRD-1", "product_name": "Stablecoin",
           "cloud_accounts": [{"env": "dev", "cloud": "aws", "account_id": "1", "region": "us-east-1", "network_id": "vpc-a"}],
           "uaa": {"dev": {"ad_group": "fw-group-107703-nonp-stbcon", "sep": "test-stablecoin-security-gateway.test.aws-us-east-1.sep."}}}
IPS = ["10.160.208.119", "10.160.209.157", "10.160.210.108"]


class UaaTest(unittest.TestCase):
    def test_nslookup_output_is_parsed(self):
        out = ("Server:  dns\\nAddress:  10.0.0.2#53\\n\\nNon-authoritative answer:\\nName:    x.sep\\nAddress: 10.160.208.119\\nAddress: 10.160.209.157\\n"
               ).replace("\\n", "\n")
        self.assertEqual(uaa.parse_nslookup(out), ["10.160.208.119", "10.160.209.157"])
        win = "Server:  dns\nAddress:  10.0.0.2\n\nName:    x.sep\nAddresses:  10.160.208.119\n          10.160.209.157\n"
        self.assertEqual(uaa.parse_nslookup(win), ["10.160.208.119", "10.160.209.157"])

    def test_values_come_from_the_project_and_the_lookup(self):
        v = uaa.pick(PROJECT, "dev", lookup=lambda name: (IPS, ""))
        self.assertEqual((v["ad_group"], v["destination"], v["ips"], v["port"], v["protocol"]),
                         ("fw-group-107703-nonp-stbcon", "test-stablecoin-security-gateway.test.aws-us-east-1.sep", IPS, "443", "TCP"))
        self.assertEqual(v["notes_text"], "Stablecoin AD group to Dev AWS API end point")
        self.assertEqual(v["notes"], [])

    def test_nothing_given_is_a_dash_with_notes(self):
        v = uaa.pick({**PROJECT, "uaa": {}}, "stage", lookup=lambda name: self.fail("no lookup without a record"))
        self.assertEqual((v["ad_group"], v["destination"], v["ips"]), ("", "", []))
        self.assertEqual(len(v["notes"]), 2)
        wb, _ = uaa.build({**PROJECT, "uaa": {}}, "stage", lookup=lambda n: ([], ""))
        self.assertEqual(wb[uaa.SHEET]["A18"].value, "-")

    def test_sheet_and_endpoints(self):
        wb, _ = uaa.build(PROJECT, "dev", lookup=lambda n: (IPS, ""))
        ws = wb[uaa.SHEET]
        self.assertEqual([ws.cell(18, c).value for c in range(1, 8)],
                         ["fw-group-107703-nonp-stbcon", "Stablecoin FW AD Group", "test-stablecoin-security-gateway.test.aws-us-east-1.sep",
                          "\n".join(IPS), "443", "TCP", "Stablecoin AD group to Dev AWS API end point"])
        self.assertEqual(ws["A2"].value, "Connectivity Additions")
        self.assertEqual(ws["A16"].value, "User Authenticated Access")
        with patch("app.api.bmc_helix.load_project", return_value=PROJECT), patch("app.bmchelix.store.ensure"), \
                patch("app.bmchelix.uaa.lookup_now", return_value=(IPS, "")), patch("app.bmchelix.store.settings", return_value={}), patch("app.bmchelix.store.save_settings"):
            c = TestClient(app)
            self.assertEqual(c.get("/api/bmc-helix/uaa?project_id=1").json()["values"]["dev"]["ips"], [])  # the page never runs nslookup
            self.assertEqual(c.post("/api/bmc-helix/uaa/refresh?project_id=1&env=dev").status_code, 200)
            x = c.get("/api/bmc-helix/uaa/export?project_id=1&env=dev")
            self.assertEqual(x.status_code, 200)
            load_workbook(io.BytesIO(x.content))


class FormTest(unittest.TestCase):
    def test_form_carries_the_egress_section_and_every_env(self):
        wb, _ = uaa.build(PROJECT, "dev", lookup=lambda n: (IPS, ""))
        self.assertIn("Connectivity between dauuid's", wb.sheetnames)
        self.assertNotIn("Summary", wb.sheetnames)
        with patch("app.api.bmc_helix.load_project", return_value=PROJECT), patch("app.bmchelix.store.ensure"), \
                patch("app.bmchelix.uaa.lookup_now", return_value=(IPS, "")), patch("app.bmchelix.store.settings", return_value={}), patch("app.bmchelix.store.save_settings"):
            self.assertEqual(TestClient(app).get("/api/bmc-helix/uaa?project_id=1").json()["envs"], ["dev", "stage", "mtf", "prod"])


class RefreshTest(unittest.TestCase):
    def test_refresh_remembers_and_the_page_reads_the_memory(self):
        saved = {}
        with patch("app.bmchelix.store.settings", side_effect=lambda: dict(saved)), \
                patch("app.bmchelix.store.save_settings", side_effect=lambda d: saved.update(d)), \
                patch("app.bmchelix.uaa.lookup_now", return_value=(IPS, "")) as now:
            self.assertEqual(uaa.cached("x.sep")[0], [])
            self.assertEqual(uaa.refresh("x.sep")[0], IPS)
            self.assertEqual(uaa.cached("x.sep")[0], IPS)
            self.assertEqual(uaa.resolve("x.sep")[0], IPS)
            self.assertEqual(now.call_count, 1)  # resolve used the memory

    def test_a_failed_lookup_is_not_remembered(self):
        saved = {}
        with patch("app.bmchelix.store.settings", side_effect=lambda: dict(saved)), \
                patch("app.bmchelix.store.save_settings", side_effect=lambda d: saved.update(d)), \
                patch("app.bmchelix.uaa.lookup_now", return_value=([], "timed out")):
            self.assertEqual(uaa.refresh("x.sep"), ([], "timed out"))
            self.assertEqual(saved, {})
