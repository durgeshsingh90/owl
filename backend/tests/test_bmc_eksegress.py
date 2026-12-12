"""UC-5: the EKS egress sheet per tech asset and deployable asset."""
import io
import unittest
from unittest.mock import patch

from app.bmchelix import eksegress
from fastapi.testclient import TestClient
from main import app
from openpyxl import load_workbook

PROJECT = {"id": 1, "name": "P", "code": "PRD-1",
           "cloud_accounts": [{"env": "dev", "cloud": "aws", "account_id": "111111111111", "region": "us-east-1", "network_id": ""}],
           "tech_assets": [{"asset_id": "TA-1", "name": "one", "owner": "o", "uuid": "aaaa1111", "tat": "T"},
                           {"asset_id": "TA-2", "name": "two", "owner": "o", "uuid": "bbbb2222", "tat": "T"}],
           "deployable_assets": [{"tech_asset": "TA-1", "name": "da1", "uuid": "dau-1"}, {"tech_asset": "TA-1", "name": "da2", "uuid": "dau-2"},
                                 {"tech_asset": "TA-2", "name": "da3", "uuid": "dau-3"}],
           "eks_scope": {"all": True, "assets": []}}
CLUSTERS = [{"name": "dev-one-cluster", "region": "us-east-1", "text": "dev-one-cluster aaaa1111"},
            {"name": "dev-two-cluster", "region": "us-east-1", "text": "dev-two-cluster bbbb2222"}]


class EksEgressTest(unittest.TestCase):
    def pick(self, project=PROJECT, found=CLUSTERS):
        with patch("app.bmchelix.eksegress.clusters", return_value=found):
            return eksegress.pick(project, "dev")

    def test_all_tech_assets_with_their_cluster_and_deployable_assets(self):
        v = self.pick()
        self.assertEqual((v["hosting"], v["app_env"], v["region"], v["account_id"]), ("non-p", "Dev", "US-EAST-1", "111111111111"))
        self.assertEqual([(b["asset_id"], b["cluster"], [d["uuid"] for d in b["daus"]]) for b in v["blocks"]],
                         [("TA-1", "dev-one-cluster", ["dau-1", "dau-2"]), ("TA-2", "dev-two-cluster", ["dau-3"])])

    def test_one_or_some_tech_assets(self):
        v = self.pick({**PROJECT, "eks_scope": {"all": False, "assets": ["TA-2"]}})
        self.assertEqual([b["asset_id"] for b in v["blocks"]], ["TA-2"])

    def test_the_only_cluster_is_used_and_several_untagged_ones_are_not_guessed(self):
        self.assertEqual(self.pick(found=[{"name": "solo", "region": "r", "text": "solo"}])["blocks"][0]["cluster"], "solo")
        many = [{"name": "a", "region": "r", "text": "a"}, {"name": "b", "region": "r", "text": "b"}]
        v = self.pick(found=many)
        self.assertEqual(v["blocks"][0]["cluster"], "")
        self.assertTrue(any("2 EKS clusters" in n for n in v["notes"]))

    def test_sheet_and_endpoints(self):
        with patch("app.bmchelix.eksegress.clusters", return_value=CLUSTERS):
            wb, _ = eksegress.build(PROJECT, "dev")
        ws = wb["Connectivity between dauuid's"]
        text = [str(c.value) for row in ws.iter_rows() for c in row if c.value]
        for want in ("Hosting env", "non-p", "dev-one-cluster", "aaaa1111", "dau-1", "dau-3", "vpcEndpoints", "dynamoDbGatewayEndpoint"):
            self.assertIn(want, text)
        self.assertIn("Egress Connectivity from new dauuid through fine grain network policy(Dev)", text)
        with patch("app.api.bmc_helix.load_project", return_value=PROJECT), patch("app.bmchelix.store.ensure"), \
                patch("app.bmchelix.eksegress.clusters", return_value=CLUSTERS):
            c = TestClient(app)
            self.assertEqual(c.get("/api/bmc-helix/eks-egress?project_id=1").json()["envs"], ["dev"])
            x = c.get("/api/bmc-helix/eks-egress/export?project_id=1&env=dev")
            self.assertEqual(x.status_code, 200)
            load_workbook(io.BytesIO(x.content))


class FlagsTest(unittest.TestCase):
    def test_defaults_and_changed_flags_reach_the_sheet(self):
        project = {**PROJECT, "eks_scope": {"all": False, "assets": ["TA-1"]}, "deployable_assets": [{"tech_asset": "TA-1", "name": "d", "uuid": "dau-1",
                                                     "flags": {"dynamoDbGatewayEndpoint": True, "vpcEndpoints": False}}]}
        project["egress"] = {"services": ["api-gw", "akms"], "zones": []}
        values = {"api-gw": {"app_ip": "10.139.10.170", "ports[]": ["18443"]}, "akms": {"firewall_targets[]": ["10.1.1.5", "10.1.1.6/32"], "port": "5432"}}
        with patch("app.bmchelix.eksegress.clusters", return_value=CLUSTERS), \
                patch("app.bmchelix.inventory.onprem_services", return_value=[{"slug": "api-gw", "name": "API Gateway"}, {"slug": "akms", "name": "AKMS"}]), \
                patch("app.bmchelix.inventory.onprem_service_values", side_effect=lambda slug, env: values[slug]):
            ws = eksegress.build(project, "dev")[0]["Connectivity between dauuid's"]
        cells = {c.value for row in ws.iter_rows() for c in row if c.value}
        self.assertIn("443, 18443, 5432", cells)  # 443, then the ports of the egress services
        self.assertIn("API Gateway: 10.139.10.170/32 TCP 18443;\nAKMS: 10.1.1.5/32, 10.1.1.6/32 TCP 5432;", cells)
        rows = {r[2].value: r[3].value for r in ws.iter_rows() if r[2].value in {"vpcEndpoints", "s3GatewayEndpoint", "dynamoDbGatewayEndpoint"}}
        self.assertEqual(rows, {"vpcEndpoints": "FALSE", "s3GatewayEndpoint": "TRUE", "dynamoDbGatewayEndpoint": "TRUE"})
        self.assertEqual(eksegress.flags_of(None), {"vpcEndpoints": True, "s3GatewayEndpoint": True, "dynamoDbGatewayEndpoint": False})


class ProjectDeployableAssetsTest(unittest.TestCase):
    def test_round_trip(self):
        import os, tempfile
        tmp = tempfile.mkdtemp()
        with patch.dict(os.environ, {"OWL_BMC_DATA": tmp}):
            from app.bmchelix import store
            with patch.object(store, "data_folder", return_value=__import__("pathlib").Path(tmp)):
                store._ready.clear()
                c = TestClient(app)
                body = {"name": "x", "program_name": "p", "product_name": "q", "tech_assets": [{"asset_id": "TA-1", "name": "n"}],
                        "deployable_assets": [{"tech_asset": "TA-1", "name": "d", "uuid": "u", "services": {"AKMS": "9443", "Other": "1"}, "flags": {"s3GatewayEndpoint": False}}], "eks_scope": {"all": False, "assets": ["TA-1"]}}
                r = c.post("/api/bmc-helix/projects", json=body)
                self.assertEqual(r.status_code, 200, r.text)
                p = c.get(f"/api/bmc-helix/projects/{r.json()['project']['id']}").json()["project"]
                self.assertEqual(p["deployable_assets"], [{"tech_asset": "TA-1", "name": "d", "uuid": "u", "services": {"AKMS": "9443"},
                                                           "flags": {"vpcEndpoints": True, "s3GatewayEndpoint": False, "dynamoDbGatewayEndpoint": False}}])
                self.assertEqual(p["eks_scope"], {"all": False, "assets": ["TA-1"]})
