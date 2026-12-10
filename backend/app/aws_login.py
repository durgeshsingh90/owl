"""Logs in to AWS accounts the way the user's own aws_login.py does, built into OWL.

Same logic, same commands: find the profile of an account in ~/.aws/config (the section whose sso_account_id is
the account number), drop old credentials and CA bundle from the environment, then run

    aws sts get-caller-identity --profile <profile> --no-verify-ssl   (already signed in? then done)
    aws sso login --profile <profile> --no-verify-ssl
    aws sts get-caller-identity --profile <profile> --no-verify-ssl

through the shell. An account that already answers the get-caller-identity check is not logged in again.
Nothing is asked and no window of its own is needed: the accounts are on the command line, the browser opens for
the SSO sign-in, and everything printed goes to OWL's login log.
A profile name works as well as an account number.

    python aws_login.py [--result result.json] ACCOUNT_OR_PROFILE [ACCOUNT_OR_PROFILE ...]

It is standalone on purpose (standard library only), so it also runs by hand from a command prompt.
Exit code 0 when every account logged in, 1 when one did not.
"""
import configparser
import json
import os
import subprocess
import sys
from pathlib import Path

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


def run(cmd):
    """Runs one command through the shell, its output into this process's output (OWL's login log). No window."""
    print("\n" + "=" * 120)
    print(cmd)
    print("=" * 120, flush=True)
    result = subprocess.run(cmd, shell=True, capture_output=True)
    text = ((result.stdout or b"") + b"\n" + (result.stderr or b"")).decode("utf-8", "replace").strip()
    if text:
        print(text, flush=True)
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    LAST["said"] = lines[-1][:300] if lines else f"exit code {result.returncode}"
    return result.returncode == 0


CA_VARS = ("AWS_CA_BUNDLE", "REQUESTS_CA_BUNDLE", "SSL_CERT_FILE", "CURL_CA_BUNDLE", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "AWS_CONFIG_FILE")


def diagnostics():
    """Which aws this process runs and which certificate or proxy settings it has: the usual difference between a login
    that works in a terminal and one that fails here."""
    import shutil
    where = shutil.which("aws") or "not found on PATH"
    try:
        version = subprocess.run("aws --version", shell=True, capture_output=True, timeout=30).stdout.decode("utf-8", "replace").strip()
    except (OSError, subprocess.SubprocessError):
        version = "unknown"
    names = [v for v in CA_VARS if os.environ.get(v)]
    return f"aws: {where} ({version[:80]}); set here: {', '.join(names) or 'none of ' + ', '.join(CA_VARS[:4])}"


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

    # Prevent old credentials or CA bundle from interfering
    os.environ.pop("AWS_ACCESS_KEY_ID", None)
    os.environ.pop("AWS_SECRET_ACCESS_KEY", None)
    os.environ.pop("AWS_SESSION_TOKEN", None)
    os.environ.pop("AWS_CA_BUNDLE", None)

    check = f"aws sts get-caller-identity --profile {profile} --no-verify-ssl"
    if run(check):  # a live session already: nothing to log in
        print(f"\nALREADY SIGNED IN: {account_id}")
        return True, profile

    for cmd in (f"aws sso login --profile {profile} --no-verify-ssl", check):
        if not run(cmd):
            print(f"\nFAILED: {cmd}")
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
