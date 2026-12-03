"""Fill Smart IT's create-change form in a real browser window.

    python -m app.changeraise.runner RUN_FOLDER      (from backend/)

The run folder holds what the backend prepared: run.json (mode), request.json, fields.json and
settings.json, copied when the run started so a later edit cannot change a run in progress.
The runner writes status.json there (replaced whole on every change), one screenshot per
checkpoint and, when enabled, trace.zip (open it with: python -m playwright show-trace trace.zip).

It never submits a change for approval. "fill" stops with the form filled for you to check and
save; "save" also presses Save and reads the change id. A file named "stop" in the run folder,
or Ctrl+C, stops it between steps.
"""

from __future__ import annotations

import re
import signal
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from app.changeraise.model import ChangeRequest, FieldMap, Locator, Step
from app.changeraise.store import Settings, read_json, write_json


class Stopped(Exception):
    pass


class StepFailed(Exception):
    pass


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def log(message):
    print(time.strftime("%H:%M:%S"), message, flush=True)


def normal(text):
    return re.sub(r"\s+", " ", (text or "").replace(" ", " ")).strip().lower()


def matches(option, wanted, how):
    option, wanted = normal(option), normal(wanted)
    if how == "prefix":
        return option.startswith(wanted)
    if how == "contains":
        return wanted in option
    return option == wanted


class Run:
    def __init__(self, folder: Path):
        self.folder = folder
        self.started = time.monotonic()
        meta = read_json(folder / "run.json", {})
        self.mode = meta.get("mode", "fill")
        self.request = ChangeRequest.model_validate(read_json(folder / "request.json"))
        self.map = FieldMap.model_validate(read_json(folder / "fields.json"))
        self.settings = Settings.model_validate(read_json(folder / "settings.json", {}) or {})
        self.steps = self.plan()
        self.status = {
            "phase": "starting", "mode": self.mode, "started": meta.get("started") or now_iso(),
            "message": "Starting the browser…", "crq": None, "error": None,
            "step": None, "total": len(self.steps),
            "steps": [{"title": s.label(), "state": "pending", "detail": ""} for s in self.steps],
            "screenshots": [],
        }
        self.shot = 0

    # -------------------------------------------------------------------- status

    def update(self, **changes):
        self.status.update(changes)
        self.status["elapsed_s"] = round(time.monotonic() - self.started, 1)
        write_json(self.folder / "status.json", self.status)

    def mark(self, index, state, detail=""):
        self.status["steps"][index].update(state=state, detail=detail)
        self.update(step=index)

    def check_stop(self):
        if (self.folder / "stop").exists():
            raise Stopped()

    def pause(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.check_stop()
            time.sleep(min(0.25, max(0, end - time.monotonic())))

    # ---------------------------------------------------------------------- plan

    def plan(self):
        """The map's steps that have something to do, then the extra fields by label."""
        values = self.request.values()
        steps = [s for s in self.map.steps if s.action != "fill" or s.field in values]
        for extra in self.request.extra:
            if extra.value == "" and extra.kind != "checkbox":
                continue
            steps.append(Step(field="extra", kind=extra.kind, title=extra.label,
                              locator=Locator(label=extra.label, exact=False), match="exact"))
        return steps

    def value_for(self, index, step):
        if step.field == "extra":
            extras = [e for e in self.request.extra if e.value != "" or e.kind == "checkbox"]
            position = index - sum(1 for s in self.steps if s.field != "extra")
            return extras[position].value
        return self.request.values()[step.field]

    # -------------------------------------------------------------------- browser

    def launch(self, playwright):
        s = self.settings
        options = dict(headless=s.headless, slow_mo=s.slow_mo_ms, viewport=None if not s.headless else {"width": 1440, "height": 1000},
                       accept_downloads=False, args=["--start-maximized"] if not s.headless else [])
        if s.executable_path:
            options["executable_path"] = s.executable_path
        elif s.browser != "chromium":
            options["channel"] = s.browser
        profile = self.folder.parent.parent / "browser-profile"
        profile.mkdir(parents=True, exist_ok=True)
        try:
            context = playwright.chromium.launch_persistent_context(str(profile), **options)
        except Exception as error:
            text = str(error)
            if "Executable doesn't exist" in text or "is not found" in text or "distribution" in text:
                hint = ("Install Google Chrome, or choose Playwright's Chromium in settings and run "
                        "`backend/.venv/bin/python -m playwright install chromium`.")
                raise StepFailed(f"Could not start the browser ({s.browser}). {hint}") from None
            if "ProcessSingleton" in text or "profile" in text.lower() and "use" in text.lower():
                raise StepFailed("The Change Raise browser profile is in use: close the window of the "
                                 "previous run first.") from None
            raise
        context.set_default_timeout(s.step_timeout_s * 1000)
        if s.trace:
            context.tracing.start(screenshots=True, snapshots=True)
        return context

    def screenshot(self, page, name):
        self.shot += 1
        file = f"{self.shot:02d}-{re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')[:40]}.png"
        try:
            page.screenshot(path=str(self.folder / file), full_page=True, timeout=15000)
        except Exception as error:  # a screenshot never fails the run
            log(f"Screenshot {name} failed: {error}")
            return
        self.status["screenshots"].append(file)
        self.update()

    def locate(self, page, spec: Locator):
        root = page.locator(spec.within) if spec.within else page
        if spec.label:
            found = root.get_by_label(spec.label, exact=spec.exact)
        elif spec.placeholder:
            found = root.get_by_placeholder(spec.placeholder, exact=spec.exact)
        elif spec.role:
            found = root.get_by_role(spec.role, name=spec.name, exact=spec.exact) if spec.name else root.get_by_role(spec.role)
        elif spec.text:
            found = root.get_by_text(spec.text, exact=spec.exact)
        elif spec.testid:
            found = root.get_by_test_id(spec.testid)
        else:
            found = root.locator(spec.css)
        return found.nth(spec.nth)

    def open_form(self, page):
        """Go to the create-change page; wait while you sign in, however the SSO flow goes."""
        target = self.map.url
        host = urlsplit(target).hostname
        page.goto(target, wait_until="domcontentloaded")
        ready = self.locate(page, self.map.ready)
        deadline = time.monotonic() + self.settings.login_timeout_s
        last_goto = time.monotonic()
        signing_in = False
        while True:
            self.check_stop()
            try:
                if ready.is_visible():
                    break
            except Exception:
                pass  # the page is navigating
            on_app = urlsplit(page.url).hostname == host
            if not on_app and not signing_in:
                signing_in = True
                log("Waiting for sign-in in the browser window.")
                self.update(phase="sign-in", message="Sign in to Smart IT in the browser window. "
                            "The run continues by itself once the form opens.")
            # After SSO, Smart IT often lands on its home page: open the form again.
            if on_app and "#/create" not in page.url and time.monotonic() - last_goto > 8:
                last_goto = time.monotonic()
                page.goto(target, wait_until="domcontentloaded")
            if time.monotonic() > deadline:
                raise StepFailed(f"The create-change form did not open within {self.settings.login_timeout_s} s "
                                 "(sign-in not finished, or the map's 'ready' element is wrong).")
            time.sleep(0.5)
        if signing_in:
            log("Signed in.")

    # ----------------------------------------------------------------------- fill

    def fill(self, page, index, step: Step):
        value = self.value_for(index, step)
        target = self.locate(page, step.locator)
        target.wait_for(state="visible")
        target.scroll_into_view_if_needed()
        kind = step.kind
        if kind in ("text", "textarea"):
            target.fill(str(value))
            self.verify_text(target, str(value), step)
        elif kind == "date":
            text = self.date_text(value, step)
            target.click()
            target.fill(text)
            target.press("Tab")
            self.verify_text(target, text, step)
            value = text
        elif kind == "checkbox":
            target.set_checked(str(value).strip().lower() in ("1", "true", "yes", "on", "y"))
        elif kind == "select":
            self.choose(page, target, str(value), step)
        elif kind == "typeahead":
            for one in value if isinstance(value, list) else [value]:
                self.type_and_pick(page, target, str(one), step)
        if step.settle_ms:
            self.pause(step.settle_ms / 1000)
        shown = ", ".join(value) if isinstance(value, list) else str(value)
        return shown if len(shown) <= 80 else shown[:77] + "…"

    def date_text(self, value, step):
        moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
        return moment.strftime(step.date_format or self.map.date_format)

    def verify_text(self, target, expected, step):
        if not step.verify:
            return
        try:
            actual = target.input_value()
        except Exception:
            actual = target.inner_text()
        if normal(actual) != normal(expected):
            raise StepFailed(f"Shows {actual[:80]!r} after filling, not {expected[:80]!r}.")

    def options(self, page, step):
        return page.locator(step.options_css or self.map.options_css).filter(visible=True)

    def pick(self, page, wanted, step):
        """Click the one visible choice that matches. Two matches, or none, fail: guessing
        the wrong group or CI would raise a change against the wrong thing."""
        deadline = time.monotonic() + self.settings.step_timeout_s
        seen = None
        while time.monotonic() < deadline:
            self.check_stop()
            choices = self.options(page, step)
            texts = choices.all_inner_texts()
            # Act only on a list that has stopped changing: a search still answering the
            # earlier keys shows partial or repeated results for a moment.
            stable, seen = texts == seen, texts
            if not stable or not texts:
                time.sleep(0.3)
                continue
            hits = [i for i, t in enumerate(texts) if matches(t, wanted, step.match)]
            if len(hits) == 1:
                choices.nth(hits[0]).click()
                return
            if len(hits) > 1:
                exact = [i for i in hits if normal(texts[i]) == normal(wanted)]
                if len(exact) == 1:
                    choices.nth(exact[0]).click()
                    return
                listed = "; ".join(texts[i].strip() for i in hits[:5])
                raise StepFailed(f"{len(hits)} choices match {wanted!r}: {listed}. Make the value exact.")
            time.sleep(0.3)
        listed = "; ".join(t.strip() for t in (seen or [])[:6] if t.strip()) or "no choices appeared"
        raise StepFailed(f"No choice matches {wanted!r} ({listed}).")

    def choose(self, page, target, wanted, step):
        if target.evaluate("e => e.tagName") == "SELECT":
            labels = target.locator("option").all_inner_texts()
            hits = [t for t in labels if matches(t, wanted, step.match)]
            if len(hits) != 1:
                raise StepFailed(f"{len(hits)} options match {wanted!r} (options: {'; '.join(labels[:8])}).")
            target.select_option(label=hits[0])
            return
        target.click()
        self.pick(page, wanted, step)

    def type_and_pick(self, page, target, wanted, step):
        target.click()
        target.fill("")
        # Typed key by key: Smart IT searches on key events, which fill() does not send.
        target.press_sequentially(wanted, delay=40)
        self.pick(page, wanted, step)
        if step.verify and target.evaluate("e => 'value' in e"):
            shown = target.input_value()
            # A multi-value field clears its input after each pick; a single one shows the choice.
            if shown and not matches(shown, wanted, "contains") and not matches(wanted, shown, "contains"):
                raise StepFailed(f"Shows {shown[:80]!r} after picking {wanted!r}.")

    # ------------------------------------------------------------------------ run

    def find_crq(self, page):
        try:
            text = page.locator("body").inner_text(timeout=3000) + " " + page.url
        except Exception:
            return None
        found = re.search(self.map.saved_pattern, text)
        return found.group(0) if found else None

    def save(self, page):
        self.update(phase="saving", message="Saving the change…")
        before = self.find_crq(page)
        self.locate(page, self.map.save).click()
        deadline = time.monotonic() + self.settings.step_timeout_s * 3
        while time.monotonic() < deadline:
            self.check_stop()
            crq = self.find_crq(page)
            if crq and crq != before:
                return crq
            time.sleep(0.5)
        raise StepFailed("Saved, but no change id appeared. Check the window: Smart IT may show a "
                         "required field it wants, or the map's saved_pattern is wrong.")

    def review(self, page, context):
        """Leave the window to you until you close it; note the change id if you save it."""
        crq = self.status.get("crq")
        message = (f"Saved as {crq}. Close the browser window when you are done." if crq else
                   "Filled. Check every field in the browser window, then save it there yourself. "
                   "Close the window when you are done.")
        self.update(phase="review", message=message)
        closed = []
        context.on("close", lambda *_: closed.append(True))
        page.on("close", lambda *_: closed.append(True))
        while not closed:
            self.check_stop()
            if not self.status.get("crq") and not page.is_closed():
                crq = self.find_crq(page)
                if crq:
                    self.update(crq=crq, message=f"Saved as {crq}. Close the browser window when you are done.")
            time.sleep(1.5)

    def run(self):
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright

        self.update()
        context = page = None
        with sync_playwright() as playwright:
            try:
                context = self.launch(playwright)
                page = context.pages[0] if context.pages else context.new_page()
                self.update(phase="opening", message="Opening Smart IT…")
                self.open_form(page)
                self.update(phase="filling", message="Filling the form…")
                for index, step in enumerate(self.steps):
                    self.check_stop()
                    self.mark(index, "running")
                    try:
                        if step.action == "click":
                            self.locate(page, step.locator).click()
                            detail = "clicked"
                        elif step.action == "wait":
                            self.pause(step.settle_ms / 1000)
                            detail = f"waited {step.settle_ms} ms"
                        else:
                            detail = self.fill(page, index, step)
                    except (StepFailed, PlaywrightError) as error:
                        message = str(error).splitlines()[0][:400]
                        self.mark(index, "failed", message)
                        raise StepFailed(f"{step.label().capitalize()}: {message}") from None
                    self.mark(index, "done", detail)
                    log(f"{step.label()}: {detail}")
                    if step.screenshot:
                        self.screenshot(page, step.label())
                self.screenshot(page, "filled")
                if self.mode == "save":
                    crq = self.save(page)
                    log(f"Saved as {crq}.")
                    self.update(crq=crq)
                    self.screenshot(page, "saved")
                if self.settings.keep_open and not self.settings.headless:
                    self.review(page, context)
                self.finish(context, "done", f"Saved as {self.status['crq']}." if self.status.get("crq")
                            else "Filled; the window was closed.")
            except Stopped:
                self.finish(context, "stopped", "Stopped. Nothing was saved by this run unless you saved it yourself.")
            except KeyboardInterrupt:
                self.finish(context, "stopped", "Stopped. Nothing was saved by this run unless you saved it yourself.")
            except (StepFailed, PlaywrightError) as error:
                if page is not None and not page.is_closed():
                    self.screenshot(page, "failed")
                text = str(error).splitlines()[0][:600]
                if isinstance(error, PlaywrightError) and ("closed" in text.lower()):
                    text = "The browser window was closed before the run finished."
                log(f"Failed: {text}")
                self.finish(context, "failed", text, error=text)
            except Exception as error:  # report it rather than leave the run "running"
                log(traceback.format_exc())
                self.finish(context, "failed", f"Unexpected error: {error}", error=str(error))

    def finish(self, context, phase, message, error=None):
        if context is not None:
            try:
                if self.settings.trace:
                    context.tracing.stop(path=str(self.folder / "trace.zip"))
            except Exception:
                pass
            try:
                context.close()
            except Exception:
                pass
        self.update(phase=phase, message=message, error=error, finished=now_iso())


def main(argv):
    if len(argv) != 2:
        print(__doc__)
        return 2
    folder = Path(argv[1]).resolve()
    try:
        import playwright  # noqa: F401
    except ImportError:
        write_json(folder / "status.json", {
            "phase": "failed", "finished": now_iso(), "steps": [], "screenshots": [],
            "message": "Playwright is not installed: backend/.venv/bin/python -m pip install playwright",
            "error": "playwright missing"})
        return 1
    def interrupted(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupted)
    try:
        run = Run(folder)
    except Exception as error:  # a damaged run folder: say so instead of dying silently
        write_json(folder / "status.json", {
            "phase": "failed", "finished": now_iso(), "steps": [], "screenshots": [],
            "message": f"Could not read the run: {error}", "error": str(error)})
        return 1
    run.run()
    return 0 if run.status["phase"] in ("done", "stopped") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
