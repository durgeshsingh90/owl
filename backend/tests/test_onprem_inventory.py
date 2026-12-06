"""Shared Services (was On-prem Inventory): upload, preview the differences, versions with JSON copies, values per environment.

The sample is shaped like the DCaaS Attestation Service file but every value is made up.
"""

import copy
import json
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from main import app

API = "/api/onprem-inventory"

SAMPLE = {
    "application": "Example Attestation Service (EAS)",
    "source_file": "example-tad.pdf",
    "environments": {
        "dev": {"site": "STL", "fqdn": "eas.dev.example.internal", "app_ip": "192.0.2.14", "port": 17825,
                "f5": "f5-eas-tcp", "private_link_service": "vpce-svc-0000000000000dev",
                "aws_vpc_subnet": "198.51.100.0/25", "nated_ips": ["198.51.100.11", "198.51.100.28"]},
        "stage": {"site": "STL", "fqdn": "eas.stage.example.internal", "app_ip": "192.0.2.24", "port": 17825},
        "mtf": {"stl": {"fqdn": "eas-mtf.example.internal", "app_ip": "192.0.2.33", "sep_ip": "192.0.2.39", "port": 17825},
                "ksc": {"fqdn": "eas-mtf.example.internal", "app_ip": "192.0.2.43", "sep_ip": "192.0.2.49", "port": 17825},
                "new_pas_foundation": {"stl": {"sep_fqdn": "eas.mtf.apps.example.sep", "sep_ip": "192.0.2.59"}}},
        "prod": {"stl": {"fqdn": "eas.example.internal", "app_ip": "203.0.113.14", "port": 17825, "aws_subnet": "198.51.100.128/25"},
                 "nated_ips": ["198.51.100.140", "198.51.100.141"]},
    },
    "firewall_targets": {"stage": ["192.0.2.24"], "mtf": ["192.0.2.33", "192.0.2.43"], "prod": ["203.0.113.14"]},
}


def body(data, **extra):
    return {"filename": "eas.json", "text": json.dumps(data, indent=2), **extra}


class OnpremInventoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = patch.dict(os.environ, {"OWL_ONPREM_DB_PATH": os.path.join(self.tmp, "onprem-inventory.db")})
        self.env.start()
        self.client = TestClient(app)

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_first_upload_then_identical(self):
        preview = self.client.post(f"{API}/preview", json=body(SAMPLE)).json()
        self.assertEqual((preview["slug"], preview["status"]), ("eas", "new"))
        self.assertGreater(preview["counts"]["added"], 20)
        self.assertEqual((preview["counts"]["removed"], preview["counts"]["changed"]), (0, 0))
        saved = self.client.post(f"{API}/upload", json=body(SAMPLE, note="From the TAD")).json()
        self.assertTrue(saved["saved"])
        self.assertEqual(saved["version"], 1)
        # Same content, different formatting and key order: recognised as identical, not saved again.
        shuffled = json.dumps(dict(reversed(list(SAMPLE.items()))))
        again = self.client.post(f"{API}/upload", json={"filename": "eas.json", "text": shuffled}).json()
        self.assertEqual((again["status"], again["saved"]), ("identical", False))
        listed = self.client.get(f"{API}/services").json()["services"]
        self.assertEqual([(s["slug"], s["version"], s["versions"]) for s in listed], [("eas", 1, 1)])
        self.assertEqual(listed[0]["environments"], ["dev", "mtf", "prod", "stage"])

    def test_reupload_shows_added_removed_changed(self):
        self.client.post(f"{API}/upload", json=body(SAMPLE))
        new = copy.deepcopy(SAMPLE)
        new["environments"]["dev"]["app_ip"] = "192.0.2.15"                       # changed
        new["environments"]["dev"]["nated_ips"] = ["198.51.100.28", "198.51.100.11", "198.51.100.40"]  # reordered + one added
        del new["environments"]["stage"]["port"]                                    # removed
        new["environments"]["mtf"]["bel"] = {"app_ip": "192.0.2.53"}               # added site
        new["firewall_targets"]["prod"] = []                                        # list emptied
        preview = self.client.post(f"{API}/preview", json=body(new)).json()
        self.assertEqual(preview["status"], "changed")
        changes = {(c["kind"], c["path"], c.get("old"), c.get("new")) for c in preview["changes"]}
        self.assertIn(("changed", "environments.dev.app_ip", "192.0.2.14", "192.0.2.15"), changes)
        self.assertIn(("added", "environments.dev.nated_ips[]", None, "198.51.100.40"), changes)
        self.assertNotIn(("added", "environments.dev.nated_ips[]", None, "198.51.100.11"), changes)  # order is not a change
        self.assertIn(("removed", "environments.stage.port", "17825", None), changes)
        self.assertIn(("added", "environments.mtf.bel.app_ip", None, "192.0.2.53"), changes)
        self.assertIn(("removed", "firewall_targets.prod[]", "203.0.113.14", None), changes)
        # Previewing saves nothing.
        self.assertEqual(self.client.get(f"{API}/services/eas").json()["version"], 1)
        saved = self.client.post(f"{API}/upload", json=body(new)).json()
        self.assertEqual(saved["version"], 2)
        detail = self.client.get(f"{API}/services/eas").json()
        self.assertEqual(detail["data"]["environments"]["dev"]["app_ip"], "192.0.2.15")
        self.assertEqual([v["version"] for v in detail["versions"]], [2, 1])
        v2 = self.client.get(f"{API}/services/eas/versions/2").json()
        self.assertEqual(len(v2["changes"]), len(preview["changes"]))
        # The JSON copy of each version is kept exactly as uploaded.
        first = self.client.get(f"{API}/services/eas/versions/1/download")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(json.loads(first.content), SAMPLE)

    def test_env_values(self):
        self.client.post(f"{API}/upload", json=body(SAMPLE))
        mtf = self.client.get(f"{API}/services/eas/env/mtf").json()["values"]
        self.assertEqual(mtf["ksc.app_ip"], "192.0.2.43")
        self.assertEqual(mtf["new_pas_foundation.stl.sep_ip"], "192.0.2.59")
        self.assertEqual(mtf["firewall_targets[]"], ["192.0.2.33", "192.0.2.43"])
        prod = self.client.get(f"{API}/services/eas/env/prod").json()["values"]
        self.assertEqual(prod["nated_ips[]"], ["198.51.100.140", "198.51.100.141"])

    def test_env_keyed_sections(self):
        data = copy.deepcopy(SAMPLE)
        data["environments"]["stage_int"] = {"fqdn": "eas.stage-int.example.internal"}
        data["dns_entries"] = {"stage": "192.0.2.24", "stage_int": "192.0.2.25", "mtf_stl": "192.0.2.33", "mtf_ksc": "192.0.2.43"}
        self.client.post(f"{API}/upload", json=body(data))
        stage = self.client.get(f"{API}/services/eas/env/stage").json()["values"]
        self.assertEqual(stage["dns_entries"], "192.0.2.24")
        self.assertNotIn("dns_entries.stage_int", stage)  # stage_int is its own environment
        mtf = self.client.get(f"{API}/services/eas/env/mtf").json()["values"]
        self.assertEqual((mtf["dns_entries.mtf_stl"], mtf["dns_entries.mtf_ksc"]), ("192.0.2.33", "192.0.2.43"))
        stage_int = self.client.get(f"{API}/services/eas/env/stage_int").json()["values"]
        self.assertEqual(stage_int["dns_entries"], "192.0.2.25")

    def test_bad_files(self):
        for text, word in (("{", "JSON"), ("[]", "object"), ('{"environments": {"dev": {}}}', "application"),
                           ('{"application": "X"}', "environments")):
            r = self.client.post(f"{API}/preview", json={"filename": "x.json", "text": text})
            self.assertEqual(r.status_code, 400)
            self.assertIn(word, r.json()["detail"])

    def test_location_default_and_edit(self):
        das = {"application": "Example Attestation Service (DAS)", "environments": {"dev": {"app_ip": "192.0.2.1"}}}
        self.client.post(f"{API}/upload", json=body(das))
        got = self.client.get(f"{API}/services/das").json()
        self.assertEqual((got["site"], got["zone"], got["location"]), ("us_traditional", "DMZ-4", "US Traditional › DMZ-4"))
        self.client.post(f"{API}/upload", json=body(SAMPLE))
        self.assertEqual(self.client.get(f"{API}/services/eas").json()["location"], "")
        self.assertEqual(self.client.put(f"{API}/services/eas/location", json={"site": "us_central", "zone": "DMZ-1"}).status_code, 400)
        moved = self.client.put(f"{API}/services/eas/location", json={"site": "us_central", "zone": "EZ2"}).json()
        self.assertEqual(moved["location"], "US Central › EZ2")
        self.assertEqual(self.client.get(f"{API}/locations").json()["locations"][0]["zones"], ["DMZ-1", "DMZ-4"])

    def test_service_in_several_zones(self):
        gw = {"application": "Example Gateway (APIGW)", "environments": {"stage": {"inbound": {"ips": ["192.0.2.10"]}},
                                                                       "prod": {"snat": {"ez1": "192.0.2.20"}}}}
        self.client.post(f"{API}/upload", json=body(gw))
        got = self.client.get(f"{API}/services/apigw").json()
        self.assertEqual((got["site"], got["zones"], got["location"]), ("us_central", ["EZ1", "EZ2", "EZ3"], "US Central › EZ1 / EZ2 / EZ3"))
        moved = self.client.put(f"{API}/services/apigw/location", json={"site": "us_central", "zone": "EZ3,EZ1"}).json()
        self.assertEqual(moved["zones"], ["EZ1", "EZ3"])
        self.assertEqual(self.client.put(f"{API}/services/apigw/location", json={"site": "us_central", "zone": "EZ1,DMZ-4"}).status_code, 400)
        self.assertEqual(self.client.get(f"{API}/services/apigw/env/stage").status_code, 200)

    def test_named_service_slug(self):
        her = {"application": "Heracles Web Authentication", "environments": {"prod_b2e": {"stl": {"runtime_ips": ["192.0.2.30"]}}}}
        self.client.post(f"{API}/upload", json=body(her))
        got = self.client.get(f"{API}/services/heracles").json()
        self.assertEqual(got["location"], "US Traditional › DMZ-1")
        self.client.post(f"{API}/upload", json=body({"application": "Axo Manager", "environments": {"prod": {"del": {"ip": "192.0.2.40"}}}}))
        self.assertEqual(self.client.get(f"{API}/services/axon-manager").json()["location"], "")
        self.client.post(f"{API}/upload", json=body({"application": "DCaaS360", "environments": {"dev": {"deployment": "x"}}}))
        self.assertEqual(self.client.get(f"{API}/services/dcaas360").json()["location"], "US Traditional › DMZ-1")

    def test_batch_upload(self):
        das = {"application": "Example Attestation Service (DAS)", "environments": {"dev": {"app_ip": "192.0.2.1"}}}
        gw = {"application": "Example Gateway (APIGW)", "environments": {"prod": {"ip": "192.0.2.2"}}}
        files = [{"filename": "das.json", "text": json.dumps(das)}, {"filename": "gw.json", "text": json.dumps(gw)},
                 {"filename": "bad.json", "text": "{not json"}, {"filename": "das2.json", "text": json.dumps(das)}]
        got = self.client.post(f"{API}/preview-batch", json={"files": files}).json()["files"]
        self.assertEqual([f["ok"] for f in got], [True, True, False, False])
        self.assertEqual([f.get("status") for f in got[:2]], ["new", "new"])
        self.assertIn("Same service (das)", got[3]["error"])
        # One bad file and nothing is saved.
        refused = self.client.post(f"{API}/upload-batch", json={"files": files[:3], "note": "batch"})
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(self.client.get(f"{API}/services").json()["services"], [])
        saved = self.client.post(f"{API}/upload-batch", json={"files": files[:2], "note": "batch"}).json()["files"]
        self.assertEqual([(f["slug"], f["version"], f["saved"]) for f in saved], [("das", 1, True), ("apigw", 1, True)])
        # A re-upload of both: one identical, one changed.
        gw["environments"]["prod"]["ip"] = "192.0.2.3"
        files[1]["text"] = json.dumps(gw)
        again = self.client.post(f"{API}/upload-batch", json={"files": files[:2]}).json()["files"]
        self.assertEqual([(f["status"], f["saved"]) for f in again], [("identical", False), ("changed", True)])
        self.assertEqual(self.client.post(f"{API}/preview-batch", json={"files": []}).status_code, 422)
        hist = self.client.get(f"{API}/services/apigw/history").json()["versions"]
        self.assertEqual([h["version"] for h in hist], [2, 1])
        self.assertEqual(hist[0]["changes"], [{"kind": "changed", "path": "environments.prod.ip", "old": "192.0.2.2", "new": "192.0.2.3"}])
        self.assertTrue(hist[0]["uploaded_at"])
        recent = self.client.get(f"{API}/recent").json()["uploads"]
        self.assertEqual([(r["slug"], r["version"]) for r in recent][0], ("apigw", 2))
        self.assertEqual(len(recent), 3)

    def test_aws_shared_services(self):
        vpce = {"application": "Central Endpoint Service (CES)", "platform": "aws", "aws_account": "123456789012",
                "region": "us-east-1", "environments": {"prod": {"service_name": "com.amazonaws.vpce.us-east-1.vpce-svc-0a1"}}}
        plain = {"application": "Shared Egress (EGR)", "environments": {"prod": {"nat_ip": "192.0.2.50"}}}
        das = {"application": "Example Attestation Service (DAS)", "environments": {"dev": {"app_ip": "192.0.2.1"}}}
        files = [{"filename": n, "text": json.dumps(d)} for n, d in (("ces.json", vpce), ("egr.json", plain))]
        previewed = self.client.post(f"{API}/preview-batch", json={"files": files}).json()["files"]
        self.assertEqual([f["platform"] for f in previewed], ["aws", "onprem"])
        forced = self.client.post(f"{API}/preview-batch", json={"files": files, "platform": "aws"}).json()["files"]
        self.assertEqual([f["platform"] for f in forced], ["aws", "aws"])
        self.client.post(f"{API}/upload-batch", json={"files": files, "platform": "aws"})
        self.client.post(f"{API}/upload", json=body(das))
        ces = self.client.get(f"{API}/services/ces").json()
        self.assertEqual((ces["platform"], ces["account"], ces["region"], ces["location"]),
                         ("aws", "123456789012", "us-east-1", "AWS › 123456789012 · us-east-1"))
        self.assertEqual(ces["zones"], [])
        self.assertEqual(self.client.get(f"{API}/services/egr").json()["location"], "")
        self.assertEqual(self.client.get(f"{API}/services/das").json()["platform"], "onprem")
        moved = self.client.put(f"{API}/services/egr/location", json={"platform": "aws", "account": "210987654321", "region": "eu-west-1"}).json()
        self.assertEqual(moved["location"], "AWS › 210987654321 · eu-west-1")
        self.assertEqual(self.client.put(f"{API}/services/egr/location", json={"platform": "aws", "account": "12"}).status_code, 400)
        back = self.client.put(f"{API}/services/egr/location", json={"platform": "onprem", "site": "us_central", "zone": "EZ1"}).json()
        self.assertEqual((back["platform"], back["account"], back["location"]), ("onprem", "", "US Central › EZ1"))
        # A re-upload keeps where the service is.
        vpce["environments"]["prod"]["extra"] = "x"
        self.client.post(f"{API}/upload-batch", json={"files": [{"filename": "ces.json", "text": json.dumps(vpce)}], "platform": "onprem"})
        self.assertEqual(self.client.get(f"{API}/services/ces").json()["platform"], "aws")
        self.assertIn("aws_accounts", self.client.get(f"{API}/locations").json())
        # One service in several accounts: mc-secureaccess-nonp and mc-secureaccess-prod, say.
        two = self.client.put(f"{API}/services/ces/location", json={"platform": "aws", "places": [
            {"account": "111111111111", "region": "us-east-1"}, {"account": "222222222222", "region": "us-east-1"},
            {"account": "111111111111", "region": "us-east-1"}, {"account": "", "region": ""}]}).json()
        self.assertEqual([p["account"] for p in two["places"]], ["111111111111", "222222222222"])
        self.assertEqual(two["location"], "AWS › 111111111111, 222222222222 · us-east-1")
        self.assertEqual(self.client.put(f"{API}/services/ces/location", json={"platform": "aws", "places": [{"account": "1"}]}).status_code, 400)
        listed = next(s for s in self.client.get(f"{API}/services").json()["services"] if s["slug"] == "ces")
        self.assertEqual(len(listed["places"]), 2)

    def test_pdf_documents(self):
        gw = {"application": "Example Gateway (APIGW)", "source_file": "api-gateway-tad (5).pdf", "environments": {"prod": {"ip": "192.0.2.2"}}}
        self.client.post(f"{API}/upload", json=body(gw))
        pdf = b"%PDF-1.7\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
        self.assertEqual(self.client.post(f"{API}/services/apigw/documents?filename=x.pdf", content=b"not a pdf").status_code, 400)
        self.assertEqual(self.client.post(f"{API}/services/nope/documents?filename=x.pdf", content=pdf).status_code, 404)
        doc = self.client.post(f"{API}/services/apigw/documents?filename=api-gateway-tad.pdf&note=TAD", content=pdf,
                               headers={"Content-Type": "application/pdf"}).json()
        self.assertFalse(doc["duplicate"])
        again = self.client.post(f"{API}/services/apigw/documents?filename=copy.pdf", content=pdf).json()
        self.assertEqual((again["id"], again["duplicate"]), (doc["id"], True))
        service = self.client.get(f"{API}/services/apigw").json()
        self.assertEqual([(d["filename"], d["note"]) for d in service["documents"]], [("api-gateway-tad.pdf", "TAD")])
        self.assertEqual(self.client.get(f"{API}/services").json()["services"][0]["documents"], 1)
        opened = self.client.get(f"{API}/documents/{doc['id']}")
        self.assertEqual(opened.headers["content-type"], "application/pdf")
        self.assertTrue(opened.headers["content-disposition"].startswith("inline"))
        self.assertEqual(opened.content, pdf)
        self.assertTrue(self.client.get(f"{API}/documents/{doc['id']}?download=true").headers["content-disposition"].startswith("attachment"))
        # PDF names find their service: from its JSON's source_file, or a JSON uploaded with them.
        matches = self.client.post(f"{API}/documents/match", json={"filenames": ["API-Gateway-TAD.pdf", "das-tad.pdf", "other.pdf"],
                                                                   "pending": [["das", "DAS-TAD (1).pdf"]]}).json()["matches"]
        self.assertEqual(matches, {"API-Gateway-TAD.pdf": "apigw", "das-tad.pdf": "das", "other.pdf": None})
        self.assertEqual(self.client.delete(f"{API}/documents/{doc['id']}").status_code, 200)
        listed = self.client.get(f"{API}/services/apigw/documents").json()
        self.assertEqual(listed["documents"], [])
        self.assertEqual([d["id"] for d in listed["removed"]], [doc["id"]])  # nothing is erased
        self.assertEqual(self.client.get(f"{API}/services").json()["services"][0]["documents"], 0)
        self.assertEqual(self.client.get(f"{API}/documents/{doc['id']}").content, pdf)  # the file is still there
        self.assertEqual(self.client.delete(f"{API}/documents/{doc['id']}").status_code, 404)  # not twice
        self.assertEqual(self.client.post(f"{API}/documents/{doc['id']}/restore").status_code, 200)
        self.assertEqual(len(self.client.get(f"{API}/services/apigw").json()["documents"]), 1)
        self.assertEqual(self.client.post(f"{API}/documents/{doc['id']}/restore").status_code, 404)
        # Removed, then the same PDF is uploaded again: the kept copy comes back instead of a second one.
        self.client.delete(f"{API}/documents/{doc['id']}")
        back = self.client.post(f"{API}/services/apigw/documents?filename=again.pdf", content=pdf).json()
        self.assertEqual((back["id"], back["duplicate"], back.get("restored")), (doc["id"], False, True))
        self.assertEqual(len(self.client.get(f"{API}/services/apigw").json()["documents"]), 1)

    def test_aws_account_numbers_are_shown_and_searchable(self):
        from app.onprem import store
        self.assertEqual(store.account_label("123456789012", {"123456789012": "mc-secureaccess-nonp"}),
                         "mc-secureaccess-nonp (123456789012)")
        self.assertEqual(store.account_label("123456789012", {}), "123456789012")
        ces = {"application": "Central Endpoint Service (CES)", "platform": "aws", "environments": {"prod": {"fqdn": "ces.example.test"}}}
        self.client.post(f"{API}/upload", json=body(ces))
        self.client.put(f"{API}/services/ces/location", json={"platform": "aws", "places": [
            {"account": "111111111111", "region": "us-east-1"}, {"account": "222222222222", "region": "eu-west-1"}]})
        for q in ("222222222222", "111111111111", "eu-west-1"):
            found = self.client.get(f"{API}/search?q={q}").json()["results"]
            self.assertEqual([r["slug"] for r in found], ["ces"], q)
        hit = self.client.get(f"{API}/search?q=222222222222").json()["results"][0]
        self.assertTrue(any(m.startswith("aws account = 222222222222") for m in hit["matches"]), hit["matches"])
        self.assertEqual(self.client.get(f"{API}/search?q=333333333333").json()["results"], [])

    def test_search_any_value(self):
        self.client.post(f"{API}/upload", json=body(SAMPLE))
        gw = {"application": "Example Gateway (APIGW)", "environments": {"prod": {"fqdn": "gw.example.test", "ips": ["192.0.2.77"]}}}
        self.client.post(f"{API}/upload", json=body(gw))
        found = self.client.get(f"{API}/search?q=192.0.2.77").json()["results"]
        self.assertEqual([r["slug"] for r in found], ["apigw"])
        self.assertIn("environments.prod.ips[] = 192.0.2.77", found[0]["matches"])
        self.assertEqual([r["slug"] for r in self.client.get(f"{API}/search?q=gateway prod").json()["results"]], ["apigw"])
        self.assertEqual(self.client.get(f"{API}/search?q=nothing-like-this").json()["results"], [])
        self.assertEqual(self.client.get(f"{API}/search?q=").json()["results"], [])

    def test_delete_needs_confirmation(self):
        self.client.post(f"{API}/upload", json=body(SAMPLE))
        self.assertEqual(self.client.delete(f"{API}/services/eas").status_code, 400)
        self.assertEqual(self.client.delete(f"{API}/services/eas", params={"confirm": "eas"}).status_code, 200)
        self.assertEqual(self.client.get(f"{API}/services/eas").status_code, 404)


if __name__ == "__main__":
    unittest.main()
