"""Fill a Smart IT change form from a Change Pilot job, read every field back, and wait for the user to save.

Started by OWL (Change Pilot › Raise change) as: python scripts/changepilot_smartit.py <job-folder>
The folder holds job.json (written by OWL); this script writes status.json as it goes, plus
screenshots. It NEVER clicks Save or Submit. After the user saves in the browser, it captures the
new CRQ number from the page and finishes. A file named "stop" in the folder stops it.

job.json: {"url", "channel" (chrome|msedge|chromium), "profile_dir", "wait_minutes",
           "fields": [{"key","label","kind","locator":{...},"value","readback","optional"}]}
"""

import json
import os
import re
import signal
import sys
import time
from pathlib import Path

CRQ = re.compile(r"\bCRQ\d{6,20}\b")
LOGIN_MINUTES = 10


class Stopped(Exception):
    pass


class Job:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.spec = json.loads((self.folder / "job.json").read_text(encoding="utf-8"))
        self.status = {"phase": "starting", "message": "Starting the browser", "fields": [], "crq": "", "url": "",
                       "screenshots": [], "pid": os.getpid(), "updated": time.time()}

    def write(self, **changes):
        self.status.update(changes, updated=time.time())
        tmp = self.folder / "status.tmp"
        tmp.write_text(json.dumps(self.status, indent=2), encoding="utf-8")
        tmp.replace(self.folder / "status.json")

    def check_stop(self):
        if (self.folder / "stop").exists():
            raise Stopped()

    def shot(self, page, name):
        path = self.folder / f"{len(self.status['screenshots']) + 1:02d}-{name}.png"
        try:
            page.screenshot(path=str(path), full_page=True)
            self.status["screenshots"].append(path.name)
        except Exception:  # noqa: BLE001 - a missing screenshot must not stop the job
            pass


def locate(page, locator):
    """One element, found the way the field map says. Ambiguous matches are an error, never a guess."""
    if locator.get("css"):
        loc = page.locator(locator["css"])
    elif locator.get("ng_model"):
        loc = page.locator(f'[ng-model="{locator["ng_model"]}"], [data-ng-model="{locator["ng_model"]}"]')
    elif locator.get("placeholder"):
        loc = page.get_by_placeholder(locator["placeholder"], exact=bool(locator.get("exact")))
    elif locator.get("role"):
        loc = page.get_by_role(locator["role"], name=locator.get("name"), exact=bool(locator.get("exact")))
    elif locator.get("label"):
        loc = page.get_by_label(locator["label"], exact=bool(locator.get("exact")))
    else:
        raise ValueError("The field has no locator (css, ng_model, placeholder, role or label).")
    if "nth" in locator:
        return loc.nth(int(locator["nth"]))
    count = loc.count()
    if count == 0:
        raise LookupError("Not found on the page")
    if count > 1:
        raise LookupError(f"{count} elements match; make the locator more specific or set nth")
    return loc


def option(page, field, value):
    css = field.get("option_css")
    if css:
        candidates = page.locator(css).filter(has_text=re.compile(rf"^\s*{re.escape(value)}\s*$"))
    else:
        candidates = page.get_by_role("option", name=value, exact=True)
    candidates.first.wait_for(state="visible", timeout=8000)
    if candidates.count() > 1 and not field.get("first_option"):
        raise LookupError(f"{candidates.count()} options named '{value}'")
    candidates.first.click()


def fill(page, field, value):
    el = locate(page, field["locator"])
    kind = field.get("kind", "text")
    el.scroll_into_view_if_needed(timeout=5000)
    if kind in ("text", "textarea"):
        el.fill(value)
    elif kind == "date":
        el.fill(value)
        el.press("Tab")
    elif kind == "select":
        el.select_option(label=value)
    elif kind == "dropdown":
        el.click()
        option(page, field, value)
    elif kind == "typeahead":
        el.fill("")
        el.press_sequentially(value[: int(field.get("type_chars", len(value)))], delay=40)
        option(page, field, value)
    elif kind == "checkbox":
        el.set_checked(value.strip().lower() in ("1", "true", "yes", "on", "y"))
    elif kind == "attachment":
        if not value or not Path(value).exists():
            raise FileNotFoundError("The Excel file to attach is missing")
        if el.evaluate("e => e.tagName === 'INPUT' && e.type === 'file'"):
            el.set_input_files(value)
        else:
            with page.expect_file_chooser(timeout=8000) as chooser:
                el.click()
            chooser.value.set_files(value)
    else:
        raise ValueError(f"Unknown field kind {kind}")
    page.wait_for_timeout(int(field.get("wait_ms", 250)))


def read(page, field, value):
    kind = field.get("kind", "text")
    if kind == "attachment":
        name = Path(value).name
        return name if name and page.get_by_text(name, exact=False).count() else ""
    el = locate(page, field["locator"])
    if kind == "checkbox":
        return "true" if el.is_checked() else "false"
    if kind == "select":
        return el.evaluate("e => e.selectedOptions && e.selectedOptions[0] ? e.selectedOptions[0].text : e.value")
    if field.get("display_css"):
        return page.locator(field["display_css"]).first.inner_text()
    return el.evaluate("e => ('value' in e && e.tagName !== 'BUTTON') ? e.value : e.innerText")


def same(field, intended, actual):
    mode = field.get("readback", "exact")
    if mode == "none":
        return True
    norm = lambda s: re.sub(r"\s+", " ", str(s or "")).strip()
    if field.get("kind") == "checkbox":
        return (intended.strip().lower() in ("1", "true", "yes", "on", "y")) == (actual == "true")
    if mode == "contains":
        return norm(intended).lower() in norm(actual).lower() if field.get("kind") != "attachment" else bool(actual)
    return norm(intended) == norm(actual)


def crqs(context):
    found = set()
    for page in context.pages:
        try:
            found.update(CRQ.findall(page.url))
            found.update(CRQ.findall(page.evaluate("() => document.body ? document.body.innerText : ''")))
        except Exception:  # noqa: BLE001 - a page that is navigating is checked next round
            pass
    return found


def main(folder):
    job = Job(folder)
    signal.signal(signal.SIGTERM, lambda *_: (job.folder / "stop").write_text("stop"))
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        job.write(phase="failed", message="Playwright is not installed for OWL's Python. Run: backend/.venv/bin/pip install playwright")
        return 2
    spec = job.spec
    fields = spec["fields"]
    required = [f for f in fields if not f.get("optional") and f.get("kind") != "attachment"]
    try:
        with sync_playwright() as pw:
            channel = spec.get("channel") or "chrome"
            context = pw.chromium.launch_persistent_context(
                spec["profile_dir"], channel=None if channel == "chromium" else channel,
                headless=bool(spec.get("headless")), viewport={"width": 1500, "height": 950})
            page = context.pages[0] if context.pages else context.new_page()
            job.write(phase="waiting_login", message="Sign in to Smart IT in the browser window if it asks (SSO/MFA).")
            page.goto(spec["url"], wait_until="domcontentloaded", timeout=60000)
            # Ready when the first required field is on the page (after SSO, the form loads).
            probe = required[0] if required else fields[0]
            deadline = time.time() + LOGIN_MINUTES * 60
            while True:
                job.check_stop()
                try:
                    locate(page, probe["locator"])
                    break
                except Exception:  # noqa: BLE001 - not there yet
                    if time.time() > deadline:
                        raise TimeoutError(f"The form did not appear within {LOGIN_MINUTES} minutes (looked for '{probe['label']}').")
                    page.wait_for_timeout(1500)
            job.write(phase="filling", message="Filling the form")
            results = []
            for field in fields:
                job.check_stop()
                entry = {"key": field["key"], "label": field.get("label", field["key"]), "intended": field["value"],
                         "actual": "", "match": False, "error": "", "optional": bool(field.get("optional"))}
                if field["value"] == "" and field.get("optional"):
                    entry.update(match=True, error="Skipped: no value")
                    results.append(entry)
                    continue
                try:
                    fill(page, field, field["value"])
                except Exception as error:  # noqa: BLE001 - report per field and carry on
                    entry["error"] = str(error).splitlines()[0][:300]
                results.append(entry)
                job.write(fields=results)
            job.shot(page, "filled")
            # Read everything back after all fields are filled: a later field can reset an earlier one.
            job.write(phase="verifying", message="Reading every field back")
            for entry, field in zip(results, fields):
                if entry["error"].startswith("Skipped"):
                    continue
                try:
                    entry["actual"] = read(page, field, field["value"])
                    entry["match"] = not entry["error"] and same(field, field["value"], entry["actual"])
                except Exception as error:  # noqa: BLE001
                    entry["error"] = entry["error"] or str(error).splitlines()[0][:300]
                    entry["match"] = False
            bad = [e for e in results if not e["match"] and not (e["optional"] and e["error"])]
            job.write(fields=results)
            job.shot(page, "verified")
            baseline = crqs(context)
            minutes = int(spec.get("wait_minutes", 20))
            job.write(phase="waiting_save",
                      message=(f"{len(bad)} field(s) need attention. Fix them in Smart IT, then click Save yourself." if bad
                               else "All fields match. Review in Smart IT and click Save yourself.") + f" Waiting up to {minutes} minutes.")
            deadline = time.time() + minutes * 60
            while time.time() < deadline:
                job.check_stop()
                new = sorted(crqs(context) - baseline)
                if new:
                    url = next((p.url for p in context.pages if new[0] in p.url), page.url)
                    job.shot(page, "saved")
                    job.write(phase="done", crq=new[0], url=url, message=f"Captured {new[0]}.")
                    page.wait_for_timeout(1500)
                    context.close()
                    return 0
                page.wait_for_timeout(2000)
            job.write(phase="timeout", message=f"No new change number appeared within {minutes} minutes. Record it by hand if you saved.")
            context.close()
            return 1
    except Stopped:
        job.write(phase="stopped", message="Stopped. Nothing was saved by Change Pilot.")
        return 130
    except Exception as error:  # noqa: BLE001 - the UI shows the reason
        job.write(phase="failed", message=str(error).splitlines()[0][:500])
        return 1


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
