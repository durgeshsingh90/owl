"""UC-7: AWS account to Databricks SaaS sheet."""
import io
import unittest
from unittest.mock import patch

from app.bmchelix import dbx
from fastapi.testclient import TestClient
from main import app
from openpyxl import load_workbook

PROJECT = {"id": 1, "name": "P", "code": "PRD-1",
           "cloud_accounts": [{"env": "dev", "cloud": "aws", "account_id": "502263855347", "region": "us-east-1", "network_id": "vpc-0b3ebeff3f0bef813"},
                              {"env": "stage", "cloud": "aws", "account_id": "1", "region": "eu-west-1", "network_id": ""}],
           "dbx": {"dev": {"url": "scs-dev-tasdbx.cloud.databricks.com", "service": ""}}}


class DbxTest(unittest.TestCase):
    def test_values_from_the_project_and_the_regions_service(self):
        v = dbx.pick(PROJECT, "dev")
        self.assertEqual((v["account_id"], v["vpc_id"], v["region"], v["port"]), ("502263855347", "vpc-0b3ebeff3f0bef813", "US-EAST-1", "443"))
        self.assertEqual(v["url"], "https://scs-dev-tasdbx.cloud.databricks.com")
        self.assertEqual(v["service"], "com.amazonaws.vpce.us-east-1.vpce-svc-09143d1e626de2f04")
        self.assertEqual(v["notes"], [])

    def test_missing_values_say_why(self):
        v = dbx.pick(PROJECT, "stage")
        self.assertEqual((v["url"], v["service"]), ("", ""))
        text = " ".join(v["notes"])
        self.assertIn("No VPC is set", text)
        self.assertIn("workspace URL", text)
        self.assertIn("eu-west-1", text)

    def test_the_workspace_url_is_found_in_the_accounts_route53_when_not_typed(self):
        project = {**PROJECT, "dbx": {}}
        with patch("app.bmchelix.dbx.workspace_urls", return_value=["scs-stage-tasdbx.cloud.databricks.com"]):
            self.assertEqual(dbx.pick(project, "stage")["url"], "https://scs-stage-tasdbx.cloud.databricks.com")
        with patch("app.bmchelix.dbx.workspace_urls", return_value=["a.cloud.databricks.com", "b.cloud.databricks.com"]):
            v = dbx.pick(project, "stage")
        self.assertEqual(v["url"], "https://a.cloud.databricks.com\nhttps://b.cloud.databricks.com")
        self.assertTrue(any("2 Databricks workspace records" in n for n in v["notes"]))
        with patch("app.bmchelix.dbx.workspace_urls", return_value=[]):
            self.assertEqual(dbx.pick(project, "stage")["url"], "")
            self.assertEqual(dbx.pick(project, "dev")["url"], "https://scs-dev-tasdbx.cloud.databricks.com")  # the static Dev URL
        self.assertEqual(dbx.pick(PROJECT, "dev")["url"], "https://scs-dev-tasdbx.cloud.databricks.com")  # typed one wins

    def test_the_projects_own_service_wins(self):
        project = {**PROJECT, "dbx": {"stage": {"url": "x.cloud.databricks.com", "service": "vpce-svc-abc"}}}
        self.assertEqual(dbx.pick(project, "stage")["service"], "com.amazonaws.vpce.eu-west-1.vpce-svc-abc")

    def test_sheet_and_endpoints(self):
        wb, _ = dbx.build(PROJECT, "dev")
        self.assertEqual(wb.sheetnames, ["Summary", "AWS account to Databricks SaaS"])
        text = [str(c.value) for row in wb["AWS account to Databricks SaaS"].iter_rows() for c in row if c.value]
        for want in ("AWS VPC to DBX RESTAPI connectivity(Dev)", "502263855347", "vpc-0b3ebeff3f0bef813", "US-EAST-1", dbx.ACCOUNT,
                     "https://scs-dev-tasdbx.cloud.databricks.com", "443", "3 Create R53 records in Source VPC", "4 Create outbound rules in SG"):
            self.assertIn(want, text)
        with patch("app.api.bmc_helix.load_project", return_value=PROJECT), patch("app.bmchelix.store.ensure"):
            c = TestClient(app)
            self.assertEqual(c.get("/api/bmc-helix/dbx?project_id=1").json()["envs"], ["dev", "stage"])
            x = c.get("/api/bmc-helix/dbx/export?project_id=1&env=dev")
            self.assertEqual(x.status_code, 200)
            load_workbook(io.BytesIO(x.content))
