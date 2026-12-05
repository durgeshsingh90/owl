#!/usr/bin/env python3
"""Log in to every AWS account with your own aws_login.py, one after another, and close the browser
tabs those logins opened only at the end, after the last login.

AWS Inventory's "Log in to all" button runs this; it also works in a terminal:

    python3 scripts/aws_login_all.py --script ~/tools/aws_login.py payments-dev payments-prod

How it uses aws_login.py (the first that fits):
1. A function that logs in to many profiles at once: login_all(profiles) (or --function NAME taking a list).
2. A function that logs in to one profile: --function NAME, else login, login_profile, sso_login or main,
   called as f(profile). Whatever it returns that can be closed (a browser page or tab, or a list of
   them) is kept and closed at the end.
3. No such function: python3 aws_login.py <profile>, once per profile.
At the end, after every login: the tabs kept from step 2 are closed, then the script's own clean-up
if it has one: close_tabs(), close_all(), cleanup() or close().

Progress goes to --status (JSON), which the app reads: {state, profiles: {name: {status, at, message}}}.
"""

import argparse
import importlib.util
import json
import os
import subprocess
import sys
import time
import traceback
from pathlib import Path

ONE = ("login", "login_profile", "sso_login", "main")
MANY = ("login_all", "login_profiles")
CLOSE = ("close_tabs", "close_all", "cleanup", "close")


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class Status:
    def __init__(self, path, profiles):
        self.path = Path(path) if path else None
        self.data = {"state": "running", "pid": os.getpid(), "started": now(),
                     "profiles": {p: {"status": "waiting"} for p in profiles}}
        self.write()

    def set(self, profile, status, message=""):
        self.data["profiles"][profile] = {"status": status, "at": now(), "message": str(message)[:500]}
        self.write()
        print(f"{profile:40} {status} {message}".rstrip(), flush=True)

    def finish(self, state, message=""):
        self.data.update(state=state, finished=now(), message=str(message)[:500])
        self.write()

    def write(self):
        if not self.path:
            return
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)


def load(script):
    path = Path(script).expanduser().resolve()
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location("aws_login_user", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # a script that runs at import, with no __main__ guard, runs here
    return module


def closable(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return [v for item in value for v in closable(item)]
    return [value] if callable(getattr(value, "close", None)) else []


def close_everything(kept, module):
    """Close the tabs the logins returned, last opened first, then the script's own clean-up."""
    closed = failed = 0
    for tab in reversed(kept):
        try:
            tab.close()
            closed += 1
        except Exception:  # a tab the user closed already
            failed += 1
    hook = next((getattr(module, name) for name in CLOSE if module and callable(getattr(module, name, None))), None)
    if hook:
        hook()
    return closed, bool(hook)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--script", required=True, help="your aws_login.py")
    parser.add_argument("--function", default="", help="the function in it to call (default: the first that exists)")
    parser.add_argument("--status", default="", help="JSON file to write progress to")
    parser.add_argument("profiles", nargs="+")
    args = parser.parse_args()
    status = Status(args.status, args.profiles)
    try:
        module = load(args.script)
    except Exception as e:  # noqa: BLE001 — a script that can't be imported runs as a command instead
        print(f"Could not import {args.script} ({e}); running it once per profile.", flush=True)
        module = None

    names = [args.function] if args.function else list(MANY + ONE)
    chosen = next((n for n in names if module and callable(getattr(module, n, None))), None)
    function = getattr(module, chosen) if chosen else None
    kept, ok = [], 0
    try:
        if chosen in MANY:
            for p in args.profiles:
                status.set(p, "logging in")
            try:
                kept += closable(function(list(args.profiles)))
                for p in args.profiles:
                    status.set(p, "ok")
                ok = len(args.profiles)
            except Exception as e:  # noqa: BLE001
                for p in args.profiles:
                    status.set(p, "failed", e)
        else:
            for p in args.profiles:
                status.set(p, "logging in")
                try:
                    if function:
                        kept += closable(function(p))
                    else:
                        done = subprocess.run([sys.executable, str(Path(args.script).expanduser()), p],
                                              cwd=str(Path(args.script).expanduser().parent), stdin=subprocess.DEVNULL,
                                              capture_output=True, text=True, timeout=900)
                        if done.returncode != 0:
                            raise RuntimeError((done.stderr or done.stdout).strip().splitlines()[-1:] or f"exit {done.returncode}")
                    status.set(p, "ok")
                    ok += 1
                except Exception as e:  # noqa: BLE001 — one failed login does not stop the others
                    status.set(p, "failed", e if str(e) else traceback.format_exc(limit=1))
    finally:
        try:
            closed, hooked = close_everything(kept, module)
            note = f"closed {closed} tab(s)" + (" and ran the script's clean-up" if hooked else "") if kept or hooked else ""
        except Exception as e:  # noqa: BLE001
            note = f"closing the tabs failed: {e}"
        failed = len(args.profiles) - ok
        status.finish("done" if not failed else "failed",
                      f"{ok} of {len(args.profiles)} logged in" + (f", {failed} failed" if failed else "") + (f"; {note}" if note else ""))
    return 0 if ok == len(args.profiles) else 1


if __name__ == "__main__":
    sys.exit(main())
