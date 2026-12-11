"""OWL's boto3 layer (scripts/aws_boto.py): the CLI-style command list runs with boto3, the SSO token and credentials work."""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import aws_boto  # noqa: E402
import boto3  # noqa: E402


def fake_client(service):
    return boto3.client(service, region_name="us-east-1", aws_access_key_id="a", aws_secret_access_key="b")


class CommandsTest(unittest.TestCase):
    def test_every_command_of_aws_commands_json_maps_to_a_boto3_call(self):
        import re
        data = json.loads((SCRIPTS / "aws_commands.json").read_text())
        found = []

        def walk(o):
            if isinstance(o, dict):
                for k, v in o.items():
                    found.append(v) if k == "command" and isinstance(v, list) else walk(v)
            elif isinstance(o, list):
                for x in o:
                    walk(x)
        walk(data)
        self.assertGreater(len(found), 200)
        problems = []
        for c in found:
            if c[0] in ("nslookup", "configure"):
                continue
            try:
                cl = fake_client(aws_boto.SERVICE_ALIASES.get(c[0], c[0]))
                method = c[1].replace("-", "_")
                model = cl.meta.service_model.operation_model(cl.meta.method_to_api_mapping[method])
                aws_boto.parse_args(model, [re.sub(r"\{[^}]*\}", "x", a) for a in c[2:]], c[0])
            except Exception as e:  # noqa: BLE001
                problems.append((c, repr(e)))
        self.assertEqual(problems, [])

    def test_options_become_parameters_the_way_the_cli_reads_them(self):
        ec2 = fake_client("ec2").meta.service_model.operation_model("SearchTransitGatewayRoutes")
        self.assertEqual(aws_boto.parse_args(ec2, ["--transit-gateway-route-table-id", "tgw-1", "--filters", "Name=state,Values=active,blackhole"]),
                         {"TransitGatewayRouteTableId": "tgw-1", "Filters": [{"Name": "state", "Values": ["active", "blackhole"]}]})
        cache = fake_client("elasticache").meta.service_model.operation_model("DescribeCacheClusters")
        self.assertEqual(aws_boto.parse_args(cache, ["--show-cache-node-info"]), {"ShowCacheNodeInfo": True})
        trail = fake_client("cloudtrail").meta.service_model.operation_model("DescribeTrails")
        self.assertEqual(aws_boto.parse_args(trail, ["--no-include-shadow-trails"]), {"includeShadowTrails": False})
        pools = fake_client("cognito-idp").meta.service_model.operation_model("ListUserPools")
        self.assertEqual(aws_boto.parse_args(pools, ["--max-results", "60"]), {"MaxResults": 60})

    def test_call_follows_pages_applies_the_query_and_wraps_errors(self):
        class Paginator:
            def paginate(self, **kw):
                return [{"Vpcs": [{"VpcId": "vpc-1"}], "ResponseMetadata": {}}, {"Vpcs": [{"VpcId": "vpc-2"}]}]

        class Ec2:
            meta = fake_client("ec2").meta
            def can_paginate(self, m):
                return True
            def get_paginator(self, m):
                return Paginator()
        with patch.object(aws_boto, "client", return_value=Ec2()):
            self.assertEqual(aws_boto.call("p", ["ec2", "describe-vpcs"], "us-east-1", "Vpcs[].VpcId"), ["vpc-1", "vpc-2"])
            merged = aws_boto.call("p", ["ec2", "describe-vpcs"], "us-east-1")
            self.assertEqual([v["VpcId"] for v in merged["Vpcs"]], ["vpc-1", "vpc-2"])
            self.assertNotIn("ResponseMetadata", merged)
        from botocore.exceptions import ClientError
        boom = ClientError({"Error": {"Code": "AccessDenied", "Message": "no"}}, "DescribeVpcs")
        self.assertEqual(aws_boto._wrap(boom).code, "AccessDenied")
        self.assertIn("An error occurred (AccessDenied)", aws_boto._wrap(boom).message)


class SignInTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "config").write_text("[profile a-dev]\nsso_account_id = 111111111111\nsso_role_name = ReadOnly\nsso_start_url = https://x.awsapps.com/start\nsso_region = us-east-1\n")
        self.env = patch.dict(os.environ, {"OWL_AWS_CONFIG": str(root / "config"), "OWL_AWS_SSO_CACHE": str(root / "cache"),
                                           "OWL_AWS_CLIENT_FILE": str(root / "client.json")})
        self.env.start()
        aws_boto.forget()
        aws_boto._clients.clear()
        self.root = root

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def token(self, minutes):
        info = aws_boto.profile_info("a-dev")
        aws_boto._write_token(info, {"accessToken": "tok", "expiresAt": aws_boto._iso(datetime.now(timezone.utc) + timedelta(minutes=minutes))})

    def test_no_token_means_not_signed_in(self):
        ok, why = aws_boto.signed_in("a-dev")
        self.assertFalse(ok)
        self.assertIn("log in", why)
        self.assertFalse(aws_boto.signed_in("nope")[0])

    def test_a_valid_token_gives_role_credentials_and_an_identity(self):
        self.token(120)
        calls = []

        class Sso:
            def get_role_credentials(self, **kw):
                calls.append(kw)
                return {"roleCredentials": {"accessKeyId": "AK", "secretAccessKey": "SK", "sessionToken": "ST",
                                            "expiration": (datetime.now().timestamp() + 3600) * 1000}}

        class Sts:
            def get_caller_identity(self):
                return {"Account": "111111111111", "Arn": "arn:x"}
        real = aws_boto._client
        with patch.object(aws_boto, "_client", lambda service, *a, **k: Sso() if service == "sso" else Sts() if service == "sts" else real(service, *a, **k)), \
                patch.object(aws_boto.boto3, "client", lambda service, **k: Sts()):
            self.assertEqual(aws_boto.signed_in("a-dev"), (True, ""))
            aws_boto.credentials("a-dev")  # cached: no second call
        self.assertEqual(calls, [{"roleName": "ReadOnly", "accountId": "111111111111", "accessToken": "tok"}])

    def test_an_expired_token_is_not_signed_in_and_a_second_login_waits_for_the_first(self):
        self.token(-5)
        self.assertFalse(aws_boto.signed_in("a-dev")[0])
        self.token(120)  # another sign-in finished: login() returns without a browser
        said = []
        self.assertTrue(aws_boto.login("a-dev", say=said.append, open_browser=False))

    def test_device_login_saves_the_token_like_the_cli_does(self):
        class Oidc:
            def register_client(self, **kw):
                return {"clientId": "c", "clientSecret": "s", "clientSecretExpiresAt": datetime.now().timestamp() + 90 * 86400}

            def start_device_authorization(self, **kw):
                return {"deviceCode": "d", "userCode": "ABCD", "verificationUri": "https://v", "verificationUriComplete": "https://v?c=ABCD", "interval": 1, "expiresIn": 60}

            def create_token(self, **kw):
                return {"accessToken": "newtok", "expiresIn": 3600, "refreshToken": "r"}
        said = []
        with patch.object(aws_boto, "_client", lambda *a, **k: Oidc()), patch.object(aws_boto.time, "sleep", lambda s: None):
            self.assertTrue(aws_boto.login("a-dev", say=said.append, open_browser=False))
        saved = json.loads(aws_boto.token_file(aws_boto.profile_info("a-dev")).read_text())
        self.assertEqual(saved["accessToken"], "newtok")
        self.assertEqual(saved["startUrl"], "https://x.awsapps.com/start")
        self.assertTrue(any("ABCD" in line for line in said))
        self.assertTrue(aws_boto.session_ends("a-dev") > datetime.now(timezone.utc))


if __name__ == "__main__":
    unittest.main()


class SharedTokenFileTest(SignInTest):
    def test_many_threads_renewing_one_shared_token_file_do_not_collide(self):
        import threading
        info = aws_boto.profile_info("a-dev")
        errors, renewed = [], []

        def refresh(i, token, verify):
            renewed.append(i)
            fresh = {**(token or {}), "accessToken": "new", "expiresAt": aws_boto._iso(datetime.now(timezone.utc) + timedelta(hours=8))}
            aws_boto._write_token(info, fresh)
            return fresh
        self.token(-5)
        with patch.object(aws_boto, "_refresh", refresh):
            def work(i):
                try:
                    assert aws_boto.access_token(info) == "new"
                except Exception as e:  # noqa: BLE001
                    errors.append(e)
            threads = [threading.Thread(target=work, args=(i,)) for i in range(20)]
            [t.start() for t in threads]
            [t.join() for t in threads]
        self.assertEqual(errors, [])
        self.assertEqual(len(renewed), 1)  # one renewal for all of them

    def test_a_cache_file_that_cannot_be_replaced_does_not_fail_the_sign_in(self):
        info = aws_boto.profile_info("a-dev")
        token = {"accessToken": "mem", "expiresAt": aws_boto._iso(datetime.now(timezone.utc) + timedelta(hours=1))}
        with patch.object(aws_boto.os, "replace", side_effect=PermissionError(32, "in use")), patch.object(aws_boto.time, "sleep", lambda s: None):
            aws_boto._write_token(info, token)  # no exception
        self.assertEqual(aws_boto._read_token(info)["accessToken"] if not aws_boto.token_file(info).exists() else "mem", "mem")
