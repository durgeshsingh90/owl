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

    def test_stage_mtf_prod_stay_a_dash_until_given(self):
        for env in ("stage", "mtf", "prod"):
            v = dbx.pick(PROJECT, env)
            self.assertEqual((v["dbx_account"], v["url"], v["port"], v["service"]), ("", "", "", ""), env)
            self.assertTrue(v["notes"])
        text = [str(c.value) for row in dbx.build(PROJECT, "stage")[0]["AWS account to Databricks SaaS"].iter_rows() for c in row if c.value]
        self.assertEqual(text.count("-"), 5)  # the VPC (not set on this stage account) and the four destination values

    def test_details_are_built_in_and_not_editable(self):
        v = dbx.pick({**PROJECT, "dbx": {}}, "dev")
        self.assertEqual((v["url"], v["service"]), ("https://scs-dev-tasdbx.cloud.databricks.com", "com.amazonaws.vpce.us-east-1.vpce-svc-09143d1e626de2f04"))
        typed = {**PROJECT, "dbx": {"dev": {"url": "evil.example.com", "service": "vpce-svc-x"}, "stage": {"url": "x.cloud.databricks.com", "service": "vpce-svc-1"}}}
        self.assertEqual(dbx.pick(typed, "dev")["url"], v["url"])  # what a project holds is ignored
        self.assertEqual(dbx.pick(typed, "stage")["url"], "")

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
