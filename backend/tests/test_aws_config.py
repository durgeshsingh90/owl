"""AWS accounts found by number or name in ~/.aws/config, for AWS Inventory and for Shared Services.
Synthetic profiles only."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from main import app

from app import aws_config
from tests.test_aws_inventory import SCRIPTS  # noqa: F401 — puts scripts/ on sys.path
import aws_inventory as inv  # noqa: E402

DEV, WORK, PROD, OTHER = "111111111111", "222222222222", "333333333333", "999999999999"

CONFIG = f"""
[default]
region = eu-west-1

[sso-session corp]
sso_start_url = https://example.invalid/start
sso_region = eu-west-1

[profile mc-secureaccess-dev]
sso_session = corp
sso_account_id = {DEV}
region = eu-west-1

[profile mc-secureaccess-work]
sso_session = corp
sso_account_id = {WORK}

[profile mc-secureaccess-prod]
sso_session = corp
sso_account_id = {PROD}
region = us-east-1

[profile payments-prod]
role_arn = arn:aws:iam::{OTHER}:role/Admin
source_profile = default
"""


class AwsConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.config = Path(self.tmp) / "config"
        self.config.write_text(CONFIG, encoding="utf-8")
        self.env = patch.dict(os.environ, {
            "OWL_AWS_CONFIG": str(self.config), "OWL_ONPREM_DB_PATH": os.path.join(self.tmp, "onprem.db"),
            "OWL_DB_PATH": os.path.join(self.tmp, "owl.db"), "OWL_CONFIG_DIR": os.path.join(self.tmp, "cfg"),
            "OWL_AWS_SCRIPTS_DIR": self.tmp})
        self.env.start()
        inv.write_json(Path(self.tmp) / "aws_accounts.json", {"settings": {}, "accounts": {
            "mc-secureaccess-dev": {"account_id": DEV, "regions": ["eu-west-1"]}}})
        self.client = TestClient(app)

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_reads_profiles_and_splits_the_environment(self):
        found = {p["profile"]: p for p in aws_config.profiles()}
        self.assertEqual(sorted(found), ["mc-secureaccess-dev", "mc-secureaccess-prod", "mc-secureaccess-work", "payments-prod"])
        self.assertEqual(found["mc-secureaccess-work"]["account_id"], WORK)
        self.assertEqual(found["payments-prod"]["account_id"], OTHER)  # from the role_arn
        self.assertEqual(aws_config.split_name("mc-secureaccess-prod"), ("mc-secureaccess", "prod"))
        self.assertEqual(aws_config.split_name("solo"), ("solo", ""))

    def test_number_name_or_shared_part_all_find_every_environment(self):
        for q in (PROD, "mc-secureaccess-work", "mc-secureaccess", "MC-SECUREACCESS-DEV"):
            r = aws_config.resolve(q)
            self.assertEqual([m["profile"] for m in r["members"]],
                             ["mc-secureaccess-dev", "mc-secureaccess-work", "mc-secureaccess-prod"], q)  # work is a dev environment
            self.assertEqual(r["base"], "mc-secureaccess")
        r = aws_config.resolve(PROD)
        self.assertEqual(r["matched"], "mc-secureaccess-prod")
        self.assertEqual([(m["env_word"], m["env"]) for m in r["members"]], [("dev", "dev"), ("work", "dev"), ("prod", "prod")])
        self.assertFalse(aws_config.resolve("nothing-like-this")["found"])
        self.assertFalse(aws_config.resolve("")["found"])

    def test_missing_config_is_not_an_error(self):
        self.config.unlink()
        r = aws_config.resolve("mc-secureaccess")
        self.assertEqual((r["found"], r["config_found"]), (False, False))
        self.assertEqual(self.client.post("/api/onprem-inventory/aws/services", json={"q": "x"}).status_code, 404)

    def test_inventory_lookup_shows_what_it_already_has(self):
        r = self.client.get("/api/aws-inventory/config/resolve", params={"q": WORK}).json()
        self.assertEqual({m["profile"]: m["in_inventory"] for m in r["members"]},
                         {"mc-secureaccess-dev": True, "mc-secureaccess-prod": False, "mc-secureaccess-work": False})

    def test_inventory_adds_every_missing_environment(self):
        calls = []

        def fake(name, *args, **kw):
            calls.append(args)
            return type("Done", (), {"stdout": f"{args[1]} ok"})()
        with patch("app.api.aws_inventory.script", side_effect=fake):
            r = self.client.post("/api/aws-inventory/accounts/lookup", json={"q": "mc-secureaccess"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(sorted(r.json()["added"]), ["mc-secureaccess-prod", "mc-secureaccess-work"])  # dev was there
        self.assertEqual(sorted(a[1] for a in calls), ["mc-secureaccess-prod", "mc-secureaccess-work"])
        self.assertEqual(self.client.post("/api/aws-inventory/accounts/lookup", json={"q": "nope"}).status_code, 404)

    def test_shared_service_from_accounts_picked_in_the_inventory(self):
        api = "/api/onprem-inventory"
        inv.write_json(Path(self.tmp) / "aws_accounts.json", {"settings": {"global_region": "us-east-1"}, "accounts": {
            "mc-secureaccess-dev": {"account_id": DEV, "regions": ["eu-west-1"]},
            "payments-prod": {"account_id": OTHER, "regions": "all"}}})
        r = self.client.post(f"{api}/aws/services/accounts", json={"name": "Mixed", "profiles": ["mc-secureaccess-dev", "payments-prod"]})
        self.assertEqual(r.status_code, 200, r.text)
        s = self.client.get(f"{api}/services/{r.json()['slug']}").json()
        self.assertEqual([(p["profile"], p["account"], p["region"]) for p in s["places"]],
                         [("mc-secureaccess-dev", DEV, "eu-west-1"), ("payments-prod", OTHER, "us-east-1")])
        # Every account of the picked list is in the status, not only the first one's family.
        status = self.client.get(f"{api}/services/{r.json()['slug']}/aws-status").json()
        got = {m["profile"]: m["in_inventory"] for m in status["members"]}
        self.assertTrue(got["mc-secureaccess-dev"] and got["payments-prod"])
        self.assertIn("is_shared", next(m for m in status["members"] if m["profile"] == "payments-prod"))
        self.assertEqual(self.client.post(f"{api}/aws/services/accounts", json={"profiles": ["nope"]}).status_code, 404)
        self.assertEqual(self.client.post(f"{api}/aws/services/accounts", json={"profiles": []}).status_code, 422)

    def test_shared_service_from_a_number_is_linked_to_every_environment(self):
        api = "/api/onprem-inventory"
        r = self.client.post(f"{api}/aws/services", json={"q": DEV, "name": "Secure Access (mc-secureaccess)"})
        self.assertEqual(r.status_code, 200, r.text)
        slug = r.json()["slug"]
        s = self.client.get(f"{api}/services/{slug}").json()
        self.assertEqual(s["platform"], "aws")
        self.assertEqual([(p["profile"], p["account"], p["env"]) for p in s["places"]],
                         [("mc-secureaccess-dev", DEV, "dev"), ("mc-secureaccess-work", WORK, "work"),
                           ("mc-secureaccess-prod", PROD, "prod")])
        self.assertIn(f"mc-secureaccess-prod ({PROD})", s["location"])
        # The sidebar's list says the same: every profile the service page shows.
        listed = next(x for x in self.client.get(f"{api}/services").json()["services"] if x["slug"] == slug)
        self.assertEqual([x["profile"] for x in listed["profiles"]], ["mc-secureaccess-dev", "mc-secureaccess-work", "mc-secureaccess-prod"])
        # Found by the number, by the name, or by the environment word.
        for q in (WORK, "mc-secureaccess-prod", "secureaccess"):
            self.assertEqual([x["slug"] for x in self.client.get(f"{api}/search", params={"q": q}).json()["results"]], [slug], q)
        # Linked with AWS Inventory: dev is in it, the others are not yet.
        status = self.client.get(f"{api}/services/{slug}/aws-status").json()
        self.assertEqual({m["profile"]: m["in_inventory"] for m in status["members"]},
                         {"mc-secureaccess-dev": True, "mc-secureaccess-prod": False, "mc-secureaccess-work": False})

    def test_new_environments_are_added_when_the_config_gains_them(self):
        api = "/api/onprem-inventory"
        self.config.write_text(CONFIG.replace("[profile mc-secureaccess-work]", "[profile ignored]"), encoding="utf-8")
        slug = self.client.post(f"{api}/aws/services", json={"q": "mc-secureaccess"}).json()["slug"]
        self.assertEqual(slug, "mc-secureaccess")
        self.assertEqual(len(self.client.get(f"{api}/services/{slug}").json()["places"]), 2)
        self.config.write_text(CONFIG, encoding="utf-8")  # the work account gets created later
        self.assertEqual(self.client.post(f"{api}/services/{slug}/relink").status_code, 200)
        self.assertEqual(len(self.client.get(f"{api}/services/{slug}").json()["places"]), 3)
        self.assertEqual(len(self.client.get(f"{api}/services").json()["services"]), 1)  # same service, not a second one


if __name__ == "__main__":
    unittest.main()


class SessionExpiryTest(unittest.TestCase):
    def test_expiry_comes_from_the_sso_token_cache(self):
        import json
        from datetime import datetime, timedelta, timezone
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "config"
            config.write_text("[profile a-dev]\nsso_session = corp\nsso_account_id = 111111111111\n\n"
                              "[sso-session corp]\nsso_start_url = https://corp.awsapps.com/start\n\n[profile other]\nsso_start_url = https://x/start\n")
            cache = root / "cache"
            cache.mkdir()
            soon = datetime.now(timezone.utc) + timedelta(hours=5)
            (cache / "1.json").write_text(json.dumps({"startUrl": "https://corp.awsapps.com/start", "accessToken": "t",
                                                      "expiresAt": soon.strftime("%Y-%m-%dT%H:%M:%SZ")}))
            (cache / "2.json").write_text(json.dumps({"startUrl": "https://corp.awsapps.com/start", "accessToken": "old",
                                                      "expiresAt": "2020-01-01T00:00:00Z"}))
            (cache / "3.json").write_text(json.dumps({"clientId": "registration"}))
            with patch.dict(os.environ, {"OWL_AWS_SSO_CACHE": str(cache)}):
                end = aws_config.session_expiry("a-dev", config)
                self.assertAlmostEqual((end - datetime.now(timezone.utc)).total_seconds(), 5 * 3600, delta=5)
                self.assertIsNone(aws_config.session_expiry("other", config))
                self.assertIsNone(aws_config.session_expiry("nope", config))
