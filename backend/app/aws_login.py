"""Logs in to AWS accounts, built into OWL, with boto3 (no `aws` CLI).

Find the profile of an account in ~/.aws/config (the section whose sso_account_id is the account number, or the profile
name itself), then

    1. is it signed in already?  sts get-caller-identity through the SSO token and role credentials  ->  done
    2. no: the IAM Identity Center device sign-in (the browser opens for the approval), the token is saved in
       ~/.aws/sso/cache, the same place the AWS CLI uses, so the CLI and OWL share one sign-in
    3. check again

An account that shares the SSO start URL of a signed-in one needs no browser at all. Several sign-ins at the same time
open one browser approval, not several. Everything is verified with verify=False, as the scripts always did.
A profile name works as well as an account number.

    python aws_login.py [--result result.json] ACCOUNT_OR_PROFILE [ACCOUNT_OR_PROFILE ...]

Exit code 0 when every account logged in, 1 when one did not. What is printed goes to OWL's login log.
"""
import configparser
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import aws_boto  # noqa: E402

AWS_CONFIG = Path(os.environ.get("OWL_AWS_CONFIG") or os.environ.get("AWS_CONFIG_FILE") or Path.home() / ".aws" / "config")


def find_profile(account_id):
    """The profile whose sso_account_id is account_id; a profile name is taken as it is."""
    config = configparser.RawConfigParser()
    config.read(AWS_CONFIG)
    for section in config.sections():
        if section.startswith("profile "):
            try:
                if config.get(section, "sso_account_id") == account_id:
                    return section.replace("profile ", "", 1)
            except Exception:
                pass
    for section in config.sections():  # not a number found in the file: maybe it is a profile name
        if section == f"profile {account_id}":
            return account_id
    return None


DIAG = [""]
LAST = {"said": ""}  # the last thing a failed command said: the reason shown in OWL


def diagnostics():
    """Which boto3 and which config this process uses, and the state of the SSO token: what differs when a login works
    in one place and not in another."""
    try:
        import boto3
        version = f"boto3 {boto3.__version__}"
    except ImportError:
        version = "boto3 not installed"
    names = [v for v in ("AWS_CA_BUNDLE", "REQUESTS_CA_BUNDLE", "SSL_CERT_FILE", "HTTPS_PROXY", "HTTP_PROXY", "AWS_PROFILE") if os.environ.get(v)]
    return f"{version}; config {aws_boto.config_path()}; set here: {', '.join(names) or 'none of the proxy or certificate variables'}"


def say_error(e):
    LAST["said"] = (getattr(e, "message", "") or str(e))[:300]
    print(LAST["said"], flush=True)


def check(profile):
    ok, why = aws_boto.signed_in(profile)
    if not ok:
        LAST["said"] = why or "not signed in"
    return ok, why


def process_account(account_id):
    print("\n")
    print("#" * 120)
    print(f"ACCOUNT: {account_id}")
    print("#" * 120)

    profile = find_profile(account_id)
    if not profile:
        print(f"Profile not found for account {account_id}")
        LAST["said"] = "No profile with that name or number in the AWS config."
        return False, ""

    print(f"Profile : {profile}")
    print(DIAG[0], flush=True)

    ok, why = check(profile)  # a live session already: nothing to log in
    if ok:
        print(f"\nALREADY SIGNED IN: {account_id}")
        return True, profile
    print(f"Not signed in yet: {why}", flush=True)

    try:
        aws_boto.login(profile, say=lambda line: print(line, flush=True))
    except aws_boto.AwsError as e:
        say_error(e)
        print(f"\nFAILED: sign in to {profile}")
        return False, profile
    ok, why = check(profile)
    if not ok:
        print(f"\nFAILED: signed in, but the check says: {why}")
        return False, profile

    print(f"\nSUCCESS: {account_id}")
    return True, profile


def main(argv):
    result_file = None
    if "--result" in argv:
        i = argv.index("--result")
        result_file = argv[i + 1]
        argv = argv[:i] + argv[i + 2:]
    accounts = [a.strip() for a in argv if a.strip()]
    if not accounts:
        print("Give account numbers or profile names.")
        return 1
    DIAG[0] = diagnostics()
    print(f"Logging in to {len(accounts)} account{'s' if len(accounts) != 1 else ''}:")
    for acc in accounts:
        print(acc)
    results = {}
    for account_id in accounts:
        try:
            ok, profile = process_account(account_id)
        except Exception as ex:
            print(ex)
            ok, profile = False, ""
            LAST["said"] = str(ex)[:300]
        why = LAST["said"] + (f"  [{DIAG[0]}]" if "SSL" in LAST["said"] or "certificate" in LAST["said"].lower() else "")
        results[account_id] = {"profile": profile, "ok": ok, **({} if ok else {"error": why[:600]})}
        if result_file:  # written as it goes, so OWL can show who is done while the rest still run
            Path(result_file).write_text(json.dumps(results), encoding="utf-8")
    failed = [a for a, r in results.items() if not r["ok"]]
    print("\nDone" if not failed else f"\nDone, but {len(failed)} did not log in: {', '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
