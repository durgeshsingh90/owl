"""BMC Helix: projects, readiness checks, the changes register and its gates, rules, on-prem uploads."""

import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient
from main import app

API = "/api/bmc-helix"
DEV, STAGE, MTF, PROD = "111111111111", "222222222222", "333333333333", "444444444444"
UUID = "0f8fad5b-d9cb-469f-a165-70867728950e"


def fake_inventory(folder, synced):
    """A minimal AWS Inventory database: four accounts and their VPCs."""
    db = sqlite3.connect(os.path.join(folder, "inventory.db"))
    db.executescript("""
        CREATE TABLE accounts (account_id TEXT PRIMARY KEY, profile TEXT, alias TEXT, last_sync TEXT,
            last_full_sweep TEXT, connectivity TEXT, regions TEXT, written_at TEXT);
        CREATE TABLE resources (id INTEGER PRIMARY KEY, account_id TEXT, region TEXT, service TEXT, type TEXT,
            resource_id TEXT, name TEXT, arn TEXT, vpc_id TEXT, parent_id TEXT, hash TEXT, last_changed TEXT);
    """)
    for acct, alias in ((DEV, "pay-dev"), (STAGE, "pay-stg"), (MTF, "pay-mtf"), (PROD, "pay-prd")):
        db.execute("INSERT INTO accounts (account_id, profile, alias, last_sync, regions) VALUES (?,?,?,?,?)",
                   (acct, alias, alias, synced, '["eu-west-1"]'))
        db.execute("INSERT INTO resources (account_id, region, service, type, resource_id, name) VALUES (?,?,?,?,?,?)",
                   (acct, "eu-west-1", "ec2", "ec2/vpcs", f"vpc-{acct[:4]}", f"{alias}-vpc"))
    db.commit()
    db.close()


def project_body(**overrides):
    body = {
        "name": "Payments API to partner bank",
        "program_name": "Payments", "product_name": "Payments API", "product_type": "Service",
        "product_id": "PRD-1", "product_uuid": UUID, "use_case": "UC-7", "reference": "JIRA-1",
        "change_owner": "Durgesh Singh",
        "summary": "Create private connectivity from Payments API to the partner endpoint service.",
        "description": "Interface endpoint, security group and private DNS record.",
        "envs": ["dev", "stage", "mtf", "prod"], "clouds": ["aws"], "zones": [],
        "shared_services": ["DNS"],
        "tech_assets": [{"asset_id": "A1", "name": "Payments API", "owner": "Owner", "uuid": UUID, "tat": "TAT-0001"}],
        "cloud_accounts": [
            {"env": e, "cloud": "aws", "account_id": a, "region": "eu-west-1", "network_id": f"vpc-{a[:4]}",
             "source": "aws_inventory"}
            for e, a in (("dev", DEV), ("stage", STAGE), ("mtf", MTF), ("prod", PROD))
        ],
    }
    body.update(overrides)
    return body


class ChangePilotTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.inventory = os.path.join(self.tmp, "inventory")
        os.makedirs(self.inventory)
        fake_inventory(self.inventory, datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
        self.env = patch.dict(os.environ, {
            "OWL_BMC_HELIX_DB_PATH": os.path.join(self.tmp, "bmc-helix.db"),
            "OWL_AWS_INVENTORY_DIR": self.inventory,
            "OWL_ONPREM_DB_PATH": os.path.join(self.tmp, "onprem-inventory.db"),
        })
        self.env.start()
        self.client = TestClient(app)

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def create(self, **overrides):
        r = self.client.post(f"{API}/projects", json=project_body(**overrides))
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def checks(self, data, env):
        return {c["id"]: c for c in data["envs"][env]["checks"]}

    def record(self, project_id, env, crq, **extra):
        return self.client.post(f"{API}/changes", json={"project_id": project_id, "env": env, "crq": crq, **extra})

    # ------------------------------------------------------------------

    def test_catalog_is_seeded(self):
        data = self.client.get(f"{API}/catalog").json()
        codes = [u["code"] for u in data["use_cases"]]
        self.assertIn("UC-1", codes)
        self.assertNotIn("UC-6", codes)
        self.assertEqual([z["label"] for z in data["zones"]], ["US Traditional", "US Central"])
        self.assertEqual(data["zones"][1]["zones"], ["EZ1", "EZ2", "EZ3"])
        self.assertEqual(data["settings"]["summary_words"], 80)

    def test_spm_and_sas_are_shown_with_the_projects_source(self):
        pid = self.create()["project"]["id"]
        data = self.client.get(f"{API}/shared-links", params={"project_id": pid}).json()
        self.assertEqual([s["key"] for s in data["services"]], ["SPM", "SAS"])  # the defaults
        dev = data["services"][0]["envs"]["dev"]
        self.assertEqual((dev["source"]["account_id"], dev["source"]["vpc_id"], dev["source"]["region"]), (DEV, f"vpc-{DEV[:4]}", "eu-west-1"))
        self.assertEqual(dev["destination"]["profile"], "mc-spm-edge-site-nonp")
        self.assertEqual(data["services"][1]["envs"]["prod"]["destination"]["profile"], "mc-secureaccess-prod")
        self.assertIsNone(self.client.get(f"{API}/shared-links").json()["services"][0]["envs"]["dev"]["source"])
        self.assertEqual(self.client.get(f"{API}/shared-links", params={"project_id": 99}).status_code, 404)
        self.assertEqual(self.client.get(f"{API}/shared-links/export", params={"project_id": pid, "env": "dev"}).status_code, 200)
        self.assertEqual(self.client.get(f"{API}/shared-links/export", params={"project_id": pid, "env": "zzz"}).status_code, 404)

    def test_the_jira_feature_number_is_optional_and_saved(self):
        made = self.create()["project"]
        self.assertEqual(made.get("jira_feature", ""), "")  # not required
        body = self.client.get(f"{API}/projects/{made['id']}").json()["project"]
        body.update(jira_feature="PAY-1234")
        saved = self.client.put(f"{API}/projects/{made['id']}", json={k: v for k, v in body.items() if k in __import__("app.api.bmc_helix", fromlist=["ProjectIn"]).ProjectIn.model_fields})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(self.client.get(f"{API}/projects/{made['id']}").json()["project"]["jira_feature"], "PAY-1234")

    def test_uc2_excel_uses_the_ingress_sheet(self):
        import io
        import openpyxl
        pid = self.create(use_case="UC-2")["project"]["id"]
        made = self.client.post(f"{API}/projects/{pid}/excel", params={"env": "dev"})
        self.assertEqual(made.status_code, 200, made.text)
        wb = openpyxl.load_workbook(io.BytesIO(self.client.get(f"{API}/excel/{made.json()['id']}/download").content))
        self.assertEqual(wb.sheetnames, ["Summary", "From outside AWS"])
        self.assertEqual(wb["From outside AWS"]["C10"].value, DEV)  # the project's own account for Dev

    def test_a_failed_export_says_why_instead_of_returning_a_file(self):
        from unittest.mock import patch
        pid = self.create()["project"]["id"]
        with patch("app.bmchelix.sharedlink.workbook", side_effect=KeyError("ports")):
            r = self.client.get(f"{API}/shared-links/export", params={"project_id": pid, "env": "dev"})
        self.assertEqual(r.status_code, 500)
        self.assertIn("KeyError", r.json()["detail"])

    def test_change_template_summary_and_description_reach_the_change_record(self):
        code = "UC-1"
        uc = next(u for u in self.client.get(f"{API}/catalog").json()["use_cases"] if u["code"] == code)
        body = {"name": uc["name"], "description": uc["description"], "also_involves": uc["also_involves"], "status": uc["status"],
                "rule_sets": uc["rule_sets"], "reaches_onprem": uc["reaches_onprem"],
                "change_details": {"summary": "Open VPC link", "description": "Template text"}}
        self.assertEqual(self.client.put(f"{API}/use-cases/{code}", json=body).status_code, 200)
        got = next(u for u in self.client.get(f"{API}/catalog").json()["use_cases"] if u["code"] == code)
        self.assertEqual((got["change_details"]["summary"], got["change_details"]["description"]), ("Open VPC link", "Template text"))

    def test_new_project_is_ready_for_dev_only(self):
        data = self.create()
        self.assertEqual(data["project"]["code"], "PRJ-0001")
        self.assertEqual(data["envs"]["dev"]["state"], "ready")
        self.assertEqual(data["envs"]["stage"]["state"], "blocked")
        self.assertEqual(self.checks(data, "stage")["E-GATE"]["status"], "fail")
        self.assertTrue(data["to_confirm"])  # UC-7's rule sets

    def test_accounts_added_as_they_are_created(self):
        accounts = [{"env": e, "cloud": "aws", "account_id": a, "region": "eu-west-1", "source": "aws_inventory"}
                    for e, a in (("dev", DEV), ("stage", STAGE))]
        p = self.create(cloud_accounts=accounts + [{"env": "mtf", "cloud": "aws"}])
        self.assertEqual(p["envs"]["dev"]["state"], "ready")
        self.assertEqual(p["envs"]["mtf"]["state"], "waiting")
        self.assertEqual(p["envs"]["prod"]["state"], "waiting")
        aws = next(c for c in p["envs"]["prod"]["checks"] if c["id"] == "E-AWS")
        self.assertIn("Not created yet", aws["detail"])
        listed = next(x for x in self.client.get(f"{API}/projects").json()["projects"] if x["id"] == p["project"]["id"])
        self.assertEqual(listed["next"], "Raise Dev change")
        # Later the MTF and prod accounts exist: add them and they stop waiting.
        later = accounts + [{"env": e, "cloud": "aws", "account_id": a, "region": "eu-west-1", "source": "aws_inventory"}
                            for e, a in (("mtf", MTF), ("prod", PROD))]
        r = self.client.put(f"{API}/projects/{p['project']['id']}", json=project_body(cloud_accounts=later))
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotEqual(r.json()["envs"]["prod"]["state"], "waiting")

    def test_change_details_come_from_the_pattern(self):
        p = self.create(reference="", change_owner="", justification="")
        uc = next(u for u in self.client.get(f"{API}/catalog").json()["use_cases"] if u["code"] == "UC-7")
        details = {"reference": "JIRA-77", "change_owner": "Pattern Owner", "justification": "Approved pattern work"}
        r = self.client.put(f"{API}/use-cases/UC-7", json={"name": uc["name"], "description": uc["description"],
            "also_involves": uc["also_involves"], "status": uc["status"], "rule_sets": uc["rule_sets"],
            "reaches_onprem": uc["reaches_onprem"], "change_details": details})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(next(u for u in self.client.get(f"{API}/catalog").json()["use_cases"]
                              if u["code"] == "UC-7")["change_details"], {**details, "summary": "", "description": ""})
        got = self.client.get(f"{API}/projects/{p['project']['id']}").json()["project"]
        self.assertEqual((got["reference"], got["change_owner"], got["justification"]),
                         ("JIRA-77", "Pattern Owner", "Approved pattern work"))
        self.assertEqual(got["product_id"], "PRD-1")  # program and product stay on the project

    def test_missing_details_block(self):
        data = self.create(summary="", tech_assets=[], product_uuid="not-a-uuid")
        dev = self.checks(data, "dev")
        self.assertEqual(dev["P-04"]["status"], "fail")
        self.assertEqual(dev["P-03"]["status"], "fail")
        self.assertEqual(dev["P-02"]["status"], "warn")
        self.assertEqual(data["envs"]["dev"]["state"], "blocked")

    def test_summary_word_limit(self):
        data = self.create(summary="word " * 81)
        self.assertEqual(self.checks(data, "dev")["P-04"]["status"], "fail")

    def test_account_reused_across_envs_is_caught(self):
        body = project_body()
        body["cloud_accounts"][1]["account_id"] = DEV  # Stage pointed at the Dev account
        data = self.client.post(f"{API}/projects", json=body).json()
        self.assertEqual(self.checks(data, "dev")["E-LEAK"]["status"], "fail")
        self.assertIn("Stage", self.checks(data, "dev")["E-LEAK"]["detail"])

    def test_unknown_account_and_stale_inventory(self):
        body = project_body()
        body["cloud_accounts"][0]["account_id"] = "999999999999"
        data = self.client.post(f"{API}/projects", json=body).json()
        self.assertEqual(self.checks(data, "dev")["E-INV"]["status"], "fail")
        os.remove(os.path.join(self.inventory, "inventory.db"))
        fake_inventory(self.inventory, (datetime.now(timezone.utc) - timedelta(days=40)).strftime("%Y%m%dT%H%M%SZ"))
        data = self.client.get(f"{API}/projects/{data['project']['id']}").json()
        self.assertEqual(self.checks(data, "stage")["E-FRESH"]["status"], "fail")

    def test_onprem_use_case_needs_zones(self):
        data = self.create(use_case="UC-1")
        self.assertEqual(self.checks(data, "dev")["P-08"]["status"], "fail")
        data = self.create(use_case="UC-1", zones=[{"site": "us_central", "zone": "EZ2"}])
        self.assertEqual(self.checks(data, "dev")["P-08"]["status"], "pass")
        bad = self.client.post(f"{API}/projects", json=project_body(zones=[{"site": "us_central", "zone": "DMZ-1"}]))
        self.assertEqual(bad.status_code, 422)

    def test_register_gate_duplicate_and_order(self):
        pid = self.create()["project"]["id"]
        r = self.record(pid, "stage", "CRQ000000000002")
        self.assertEqual(r.status_code, 409)
        self.assertIn("Close the Dev change", r.json()["detail"])
        r = self.record(pid, "dev", "crq000000000001", window_start="2026-12-09T10:00", window_end="2026-12-09T12:00")
        self.assertEqual(r.status_code, 200, r.text)
        dev = r.json()
        self.assertEqual(dev["crq"], "CRQ000000000001")
        self.assertTrue(dev["summary"].startswith("[DEV] "))
        self.assertIn(DEV, dev["inventory_snapshot"])
        self.assertEqual(self.record(pid, "dev", "CRQ000000000003").status_code, 409)  # already open
        self.assertEqual(self.record(pid, "dev", "CRQ000000000001").status_code, 409)  # same number
        self.assertEqual(self.client.put(f"{API}/changes/{dev['id']}", json={"status": "closed"}).status_code, 200)
        self.assertEqual(self.record(pid, "stage", "CRQ000000000002").status_code, 200)
        state = self.client.get(f"{API}/projects/{pid}").json()["envs"]
        self.assertEqual((state["dev"]["state"], state["stage"]["state"], state["mtf"]["state"]),
                         ("done", "raised", "blocked"))
        listed = self.client.get(f"{API}/changes", params={"env": "stage"}).json()["changes"]
        self.assertEqual([c["crq"] for c in listed], ["CRQ000000000002"])
        csv_text = self.client.get(f"{API}/changes.csv").text
        self.assertIn("CRQ000000000001", csv_text)

    def test_gate_override_needs_reason(self):
        pid = self.create()["project"]["id"]
        self.assertEqual(self.record(pid, "stage", "CRQ000000000005", override_reason="short").status_code, 409)
        r = self.record(pid, "stage", "CRQ000000000005", override_reason="Emergency fix approved by CAB")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Order overridden", r.json()["notes"])

    def test_bad_change_input(self):
        pid = self.create()["project"]["id"]
        self.assertEqual(self.record(pid, "dev", "12345").status_code, 400)
        self.assertEqual(self.record(pid, "dev", "CRQ000000000009", url="javascript:alert(1)").status_code, 400)
        self.assertEqual(self.record(pid, "dev", "CRQ000000000009", window_start="2026-12-09T12:00",
                                     window_end="2026-12-09T10:00").status_code, 400)

    def test_projects_list_and_delete(self):
        data = self.create()
        listed = self.client.get(f"{API}/projects").json()["projects"]
        self.assertEqual(listed[0]["next"], "Raise Dev change")
        pid, code = data["project"]["id"], data["project"]["code"]
        self.assertEqual(self.client.delete(f"{API}/projects/{pid}").status_code, 400)
        self.assertEqual(self.client.delete(f"{API}/projects/{pid}", params={"confirm": code}).status_code, 200)
        self.assertEqual(self.client.get(f"{API}/projects/{pid}").status_code, 404)

    def test_rules_edit(self):
        r = self.client.post(f"{API}/rule-sets/tags/rules", json={
            "text": "cost-centre tag present", "type": "required", "checked_at": "before_raise", "severity": "warn"})
        self.assertEqual(r.json()["id"], "TG-06")
        self.assertEqual(self.client.put(f"{API}/rules/TG-06", json={
            "text": "cost-centre tag present", "type": "required", "checked_at": "excel", "severity": "block"}).status_code, 200)
        sets = {s["id"]: s for s in self.client.get(f"{API}/rule-sets").json()["rule_sets"]}
        self.assertIn("UC-1", sets["tags"]["used_by"])
        self.assertEqual(sets["tags"]["rules"][-1]["checked_at"], "excel")
        self.assertEqual(self.client.delete(f"{API}/rules/TG-06").status_code, 200)
        bad = self.client.put(f"{API}/use-cases/UC-1", json={"name": "x", "status": "approved", "rule_sets": ["nope"]})
        self.assertEqual(bad.status_code, 400)

    def test_onprem_upload(self):
        good = [{"site": "US Central", "zone": "EZ1", "cidr": "10.1.0.0/16"},
                {"site": "us_traditional", "zone": "DMZ-1", "cidr": "10.2.0.0/16"}]
        r = self.client.post(f"{API}/inventory/onprem", json={"kind": "dc_cidrs", "filename": "dc.json", "content": good})
        self.assertEqual(r.json()["records"], 2)
        bad = self.client.post(f"{API}/inventory/onprem", json={
            "kind": "dc_cidrs", "filename": "dc.json", "content": [{"site": "US Central", "zone": "DMZ-1"}]})
        self.assertEqual(bad.status_code, 400)
        files = self.client.get(f"{API}/inventory/onprem").json()["files"]
        self.assertEqual([f["records"] for f in files], [2])

    def test_aws_accounts_from_inventory(self):
        data = self.client.get(f"{API}/inventory/aws/accounts").json()
        self.assertTrue(data["ready"])
        self.assertEqual({a["name"] for a in data["accounts"]}, {"pay-dev", "pay-stg", "pay-mtf", "pay-prd"})
        nets = self.client.get(f"{API}/inventory/aws/accounts/{DEV}/networks").json()["networks"]
        self.assertEqual(nets[0]["vpc_id"], "vpc-1111")

    def test_settings(self):
        self.assertEqual(self.client.put(f"{API}/settings", json={
            "smartit_url": "https://x.example/", "warn_days": 10, "block_days": 5, "summary_words": 80}).status_code, 400)
        r = self.client.put(f"{API}/settings", json={
            "smartit_url": "https://x.example/", "warn_days": 3, "block_days": 9, "summary_words": 60})
        self.assertEqual(r.json()["summary_words"], 60)


if __name__ == "__main__":
    unittest.main()


MOCK_SMARTIT = """<!doctype html><html><body><h1>Create Change</h1>
<label>Summary <input id="s"></label>
<label>Class <select id="c"><option></option><option>Standard</option><option>Normal</option></select></label>
<label>Scheduled Start Date <input id="a"></label>
<label>Scheduled End Date <input id="b"></label>
<label>Notes <textarea id="n"></textarea></label>
<input type="file" id="f" onchange="document.getElementById('files').textContent=this.files[0].name">
<div id="files"></div><div id="saved"></div>
<script>
// Stands in for the engineer: "saves" a moment after the form is complete.
const timer = setInterval(() => {
  if (document.getElementById('s').value && document.getElementById('files').textContent) {
    clearInterval(timer);
    setTimeout(() => { document.getElementById('saved').textContent = 'Change CRQ000009999999 created'; }, 2500);
  }
}, 300);
</script></body></html>"""


class OnpremServicesTest(ChangePilotTest):
    def test_ingress_and_egress_scope_round_trip(self):
        data = self.create(ingress={"services": ["das"], "zones": [{"site": "us_central", "zone": "EZ1"}]},
                           egress={"services": ["dns"], "zones": [{"site": "us_traditional", "zone": "DMZ-1"}]})
        pid = data["project"]["id"]
        saved = self.client.get(f"{API}/projects/{pid}").json()["project"]
        self.assertEqual(saved["ingress"]["services"], ["das"])
        self.assertEqual(saved["egress"]["services"], ["dns"])
        self.assertEqual(sorted(saved["onprem_services"]), ["das", "dns"])  # the union, for everything that reads the single list
        self.assertEqual(len(saved["zones"]), 2)
        bad = self.client.put(f"{API}/projects/{pid}", json=project_body(ingress={"services": [], "zones": [{"site": "x", "zone": "Y"}]}))
        self.assertEqual(bad.status_code, 400)

    def test_project_uses_onprem_service(self):
        import io
        import openpyxl
        das = {"application": "Example Attestation Service (DAS)",
               "environments": {"dev": {"fqdn": "das.dev.example.internal", "app_ip": "192.0.2.14", "nated_ips": ["198.51.100.1", "198.51.100.2"]}},
               "firewall_targets": {"dev": ["192.0.2.14"]}}
        self.client.post("/api/onprem-inventory/upload", json={"filename": "das.json", "text": json.dumps(das)})
        data = self.create(onprem_services=["das", "missing"], envs=["dev", "stage"])
        dev = {c["id"] + c["name"]: c for c in data["envs"]["dev"]["checks"]}
        svc = [c for c in data["envs"]["dev"]["checks"] if c["id"] == "E-SVC"]
        self.assertEqual({c["status"] for c in svc}, {"pass", "fail"})  # das found with Dev values, missing not found
        zone = [c for c in data["envs"]["dev"]["checks"] if c["id"] == "E-SVC-ZONE"][0]
        self.assertEqual(zone["status"], "fail")  # DMZ-4 not ticked
        stage = [c for c in data["envs"]["stage"]["checks"] if c["id"] == "E-SVC" and "das" in c["name"]][0]
        self.assertEqual(stage["status"], "warn")  # no Stage section in the file
        pid = data["project"]["id"]
        data = self.client.put(f"{API}/projects/{pid}", json=project_body(onprem_services=["das"], envs=["dev", "stage"],
                                                                         zones=[{"site": "us_traditional", "zone": "DMZ-4"}], use_case="UC-9")).json()
        zone = [c for c in data["envs"]["dev"]["checks"] if c["id"] == "E-SVC-ZONE"][0]
        self.assertEqual(zone["status"], "pass")
        values = self.client.get(f"{API}/projects/{pid}/values", params={"env": "dev"}).json()["values"]
        self.assertIn("- app_ip: 192.0.2.14", values["onprem_services"])
        self.assertIn("- nated_ips[]: 198.51.100.1, 198.51.100.2", values["description_env"])
        made = self.client.post(f"{API}/projects/{pid}/excel", params={"env": "dev"}).json()
        wb = openpyxl.load_workbook(io.BytesIO(self.client.get(f"{API}/excel/{made['id']}/download").content))
        rows = [[c.value for c in r] for r in wb["Shared services"].iter_rows(min_row=2)]
        self.assertIn(["das", "firewall_targets[]", "192.0.2.14"], rows)


class ChangePilotPhaseTwoTest(ChangePilotTest):
    def ready_project(self):
        pid = self.create()["project"]["id"]
        plan = self.client.post(f"{API}/projects/{pid}/plan/generate").json()
        self.assertTrue(plan["work_items"])
        plan["windows"] = {"dev": {"start": "2026-12-09T10:00", "end": "2026-12-09T12:00", "change_class": "Standard"}}
        r = self.client.put(f"{API}/projects/{pid}/plan", json={"work_items": plan["work_items"], "prerequisites": [], "windows": plan["windows"]})
        self.assertEqual(r.status_code, 200, r.text)
        return pid

    def test_plan_generate_edit_lock(self):
        pid = self.ready_project()
        plan = self.client.get(f"{API}/projects/{pid}/plan").json()
        self.assertEqual(plan["work_items"][0]["envs"]["prod"], "needed")
        self.assertEqual(plan["windows"]["dev"]["change_class"], "Standard")
        checks = self.checks(self.client.get(f"{API}/projects/{pid}").json(), "dev")
        self.assertEqual(checks["E-WINDOW"]["status"], "pass")
        self.assertEqual(checks["E-WINDOW"]["status"], "pass")
        self.assertEqual(self.client.post(f"{API}/projects/{pid}/plan/lock").status_code, 200)
        self.assertEqual(self.client.put(f"{API}/projects/{pid}/plan", json={}).status_code, 409)
        self.assertEqual(self.client.post(f"{API}/projects/{pid}/plan/unlock").status_code, 200)
        bad = self.client.put(f"{API}/projects/{pid}/plan", json={"windows": {"dev": {"start": "2026-12-09T12:00", "end": "2026-12-09T10:00"}}})
        self.assertEqual(bad.status_code, 400)
        # The recorded change takes the planned window.
        change = self.record(pid, "dev", "CRQ000000000777").json()
        self.assertEqual(change["window_start"], "2026-12-09T10:00")
        self.assertEqual(self.client.post(f"{API}/projects/{pid}/plan/lock").status_code, 200)
        self.assertEqual(self.client.post(f"{API}/projects/{pid}/plan/unlock").status_code, 409)

    def test_discovery_checks_and_expected(self):
        import socket
        pid = self.create()["project"]["id"]
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        dead = closed.getsockname()[1]
        closed.close()
        try:
            bad = self.client.put(f"{API}/projects/{pid}/discovery/targets", params={"env": "dev"},
                                  json={"targets": [{"kind": "dns", "host": "-rf; ls"}]})
            self.assertEqual(bad.status_code, 400)
            r = self.client.put(f"{API}/projects/{pid}/discovery/targets", params={"env": "dev"}, json={"targets": [
                {"kind": "dns", "host": "localhost"}, {"kind": "tcp", "host": "127.0.0.1", "port": port},
                {"kind": "tcp", "host": "127.0.0.1", "port": dead}]})
            self.assertEqual(len(r.json()["targets"]), 3)
            run = self.client.post(f"{API}/projects/{pid}/discovery/run", params={"env": "dev"}).json()
        finally:
            listener.close()
        by = {r["name"]: r for r in run["results"]}
        self.assertEqual(by[f"Account {DEV} in AWS Inventory"]["status"], "pass")
        self.assertEqual(by[f"VPC vpc-{DEV[:4]} exists"]["status"], "pass")
        self.assertEqual(by["DNS resolves localhost"]["status"], "pass")
        self.assertEqual(by[f"Port {port} open on 127.0.0.1"]["status"], "pass")
        failing = by[f"Port {dead} open on 127.0.0.1"]
        self.assertEqual(failing["status"], "fail")
        dev = self.checks(self.client.get(f"{API}/projects/{pid}").json(), "dev")
        self.assertEqual(dev["E-DISC"]["status"], "fail")
        self.assertEqual(self.client.put(f"{API}/discovery/results/{failing['id']}", json={"reason": "Endpoint not built before the change"}).status_code, 200)
        dev = self.checks(self.client.get(f"{API}/projects/{pid}").json(), "dev")
        self.assertEqual(dev["E-DISC"]["status"], "pass")

    def test_excel_default_and_template(self):
        import base64
        import io
        import openpyxl
        pid = self.ready_project()
        self.client.put(f"{API}/projects/{pid}", json=project_body(use_case="UC-9"))  # UC-7 has its own sheet; UC-9 uses the default workbook
        made = self.client.post(f"{API}/projects/{pid}/excel", params={"env": "dev"}).json()
        self.assertEqual(made["filename"], "PRJ-0001_DEV_v1.xlsx")
        self.assertEqual(len(made["sha256"]), 64)
        data = self.client.get(f"{API}/excel/{made['id']}/download").content
        wb = openpyxl.load_workbook(io.BytesIO(data))
        values = {wb["Change"].cell(r, 1).value: wb["Change"].cell(r, 2).value for r in range(1, 30)}
        self.assertEqual(values["AWS account"], DEV)
        self.assertEqual(values["Change class"], "Standard")
        self.assertIn("Work items", wb.sheetnames)
        self.client.put(f"{API}/projects/{pid}", json=project_body())  # back to UC-7 for the template part
        # A template with a cell map.
        tpl = openpyxl.Workbook()
        tpl.active.title = "Details"
        tpl["Details"]["A1"] = "Account"
        buf = io.BytesIO()
        tpl.save(buf)
        self.assertEqual(self.client.put(f"{API}/use-cases/UC-7/extras", json={"steps": [{"name": "Step one", "team": "Cloud"}],
                                                                               "excel_map": {"B1": "{nope}"}}).status_code, 400)
        self.assertEqual(self.client.put(f"{API}/use-cases/UC-7/extras", json={"steps": [{"name": "Step one", "team": "Cloud"}],
                                                                               "excel_map": {"Details!B1": "{account_id} / {env_upper}"}}).status_code, 200)
        self.assertEqual(self.client.post(f"{API}/use-cases/UC-7/template", json={"filename": "x.xlsx", "content_base64": base64.b64encode(b"nope").decode()}).status_code, 400)
        self.assertEqual(self.client.post(f"{API}/use-cases/UC-7/template", json={"filename": "uc7.xlsx", "content_base64": base64.b64encode(buf.getvalue()).decode()}).status_code, 200)
        made = self.client.post(f"{API}/projects/{pid}/excel", params={"env": "dev"}).json()
        self.assertEqual(made["version"], 2)
        wb = openpyxl.load_workbook(io.BytesIO(self.client.get(f"{API}/excel/{made['id']}/download").content))
        self.assertEqual(wb["Details"]["B1"].value, f"{DEV} / DEV")

    def test_field_map_validation(self):
        base = {"smartit_create_url": "https://x.example/#/create", "browser_channel": "chrome", "crq_wait_minutes": 5,
                "smartit_date_format": "%d/%m/%Y %H:%M"}
        bad = self.client.put(f"{API}/settings/smartit", json={**base, "field_map": [{"key": "a", "kind": "text", "locator": {}, "value": "x"}]})
        self.assertEqual(bad.status_code, 400)
        bad = self.client.put(f"{API}/settings/smartit", json={**base, "field_map": [{"key": "a", "kind": "text", "locator": {"label": "A"}, "value": "{typo}"}]})
        self.assertIn("typo", bad.json()["detail"])
        ok = self.client.put(f"{API}/settings/smartit", json={**base, "field_map": [{"key": "a", "kind": "text", "locator": {"label": "A"}, "value": "{summary_env}"}]})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(self.client.post(f"{API}/settings/smartit/reset-field-map").json()["field_map"][0]["key"], "summary")

    def test_smartit_job_fills_reads_back_and_records(self):
        import http.server
        import threading
        import time as _time
        from app.bmchelix import smartit
        if not smartit.playwright_ready():
            self.skipTest("Playwright is not installed")
        from playwright.sync_api import sync_playwright
        try:
            with sync_playwright() as pw:
                pw.chromium.launch(headless=True).close()
        except Exception as error:  # noqa: BLE001 - no browser on this machine
            self.skipTest(f"No Chromium for Playwright here: {str(error).splitlines()[0]}")
        page = os.path.join(self.tmp, "site")
        os.makedirs(page)
        with open(os.path.join(page, "index.html"), "w") as f:
            f.write(MOCK_SMARTIT)
        handler = lambda *a, **k: http.server.SimpleHTTPRequestHandler(*a, directory=page, **k)  # noqa: E731
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            pid = self.ready_project()
            self.client.put(f"{API}/settings/smartit", json={
                "smartit_create_url": f"http://127.0.0.1:{server.server_address[1]}/index.html", "browser_channel": "chromium",
                "crq_wait_minutes": 2, "smartit_date_format": "%m/%d/%Y %I:%M %p", "field_map": __import__("app.bmchelix.catalog", fromlist=["x"]).DEFAULT_FIELD_MAP})
            with patch.dict(os.environ, {"OWL_BMC_HELIX_HEADLESS": "1"}):
                started = self.client.post(f"{API}/projects/{pid}/smartit", params={"env": "dev", "force": True})
            if started.status_code == 409 and "Playwright" in started.text:
                self.skipTest(started.text)
            self.assertEqual(started.status_code, 200, started.text)
            job_id = started.json()["job"]["id"]
            deadline = _time.time() + 90
            data = None
            while _time.time() < deadline:
                data = self.client.get(f"{API}/smartit/jobs/{job_id}").json()
                if data["job"]["phase"] not in smartit.ACTIVE:
                    break
                _time.sleep(1)
            self.assertEqual(data["job"]["phase"], "done", data)
            fields = {f["key"]: f for f in data["status"]["fields"]}
            self.assertTrue(fields["summary"]["match"], fields["summary"])
            self.assertEqual(fields["summary"]["actual"], "[DEV] Create private connectivity from Payments API to the partner endpoint service.")
            self.assertTrue(fields["change_class"]["match"])
            self.assertEqual(fields["start"]["actual"], "12/09/2026 10:00 AM")
            self.assertIn(DEV, fields["description"]["actual"])
            self.assertTrue(fields["attachment"]["match"], fields["attachment"])
            self.assertEqual(data["job"]["crq"], "CRQ000009999999")
            self.assertTrue(data["job"]["change_id"], data)
            changes = self.client.get(f"{API}/changes").json()["changes"]
            self.assertEqual(changes[0]["crq"], "CRQ000009999999")
            self.assertIn("excel_sha256", changes[0]["inventory_snapshot"])
            self.assertTrue(data["status"]["screenshots"])
            shot = self.client.get(f"{API}/smartit/jobs/{job_id}/screenshots/{data['status']['screenshots'][0]}")
            self.assertEqual(shot.status_code, 200)
            self.assertEqual(self.client.get(f"{API}/smartit/jobs/{job_id}/screenshots/..%2Fjob.json").status_code, 404)
        finally:
            server.shutdown()


class PinSharedVpcTest(unittest.TestCase):
    def test_pin_is_saved_and_cleared(self):
        from app.bmchelix import sharedlink
        from fastapi.testclient import TestClient
        from main import app

        saved = {}
        with patch("app.bmchelix.store.ensure"), patch("app.bmchelix.store.settings", side_effect=lambda: dict(saved)), \
                patch("app.bmchelix.store.save_settings", side_effect=saved.update):
            c = TestClient(app)
            self.assertEqual(c.put("/api/bmc-helix/shared-links/pin", json={"service": "SPM", "env": "stage", "vpc_id": "vpc-1"}).status_code, 200)
            self.assertEqual(saved["shared_vpc_pins"], {"SPM": {"stage": "vpc-1"}})
            c.put("/api/bmc-helix/shared-links/pin", json={"service": "SPM", "env": "stage", "vpc_id": ""})
            self.assertEqual(saved["shared_vpc_pins"], {"SPM": {}})
            self.assertEqual(c.put("/api/bmc-helix/shared-links/pin", json={"service": "X", "env": "stage"}).status_code, 404)
