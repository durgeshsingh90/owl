"""Change Raise: the change is validated before any browser opens, templates are kept, and the
runner fills a stand-in for Smart IT's form end to end in a real (headless) Chromium."""

import importlib.util
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from app.changeraise import model, store
from fastapi.testclient import TestClient
from main import app

HERE = Path(__file__).resolve().parent

CHANGE = {
    "template": "Firewall rule change",
    "summary": "Open 443 from pgw-app to clearing",
    "notes": "Line one\nLine two",
    "change_class": "Emergency",
    "impact": "3-Moderate/Limited",
    "urgency": "2-High",
    "service": "Payments Gateway",
    "cis": ["pgw-app-01", "pgw-app-02"],
    "coordinator": "Jane Doe",
    "scheduled_start": "2026-12-10T22:00",
    "scheduled_end": "2026-12-10T23:30",
    "implementation_plan": "Apply rule 42.",
    "backout_plan": "Remove rule 42.",
    "extra": [{"label": "Vendor Ticket", "value": "VT-981", "kind": "text"}],
}


def fake_map(url):
    return {
        "url": url,
        "verified": True,
        "ready": {"label": "Summary", "exact": False},
        "steps": [
            {"field": "template", "kind": "typeahead", "locator": {"placeholder": "Search templates"}},
            {"field": "summary", "locator": {"label": "Summary", "exact": False}},
            {"field": "notes", "kind": "textarea", "locator": {"label": "Notes"}},
            {"field": "change_class", "kind": "select", "locator": {"label": "Class"}},
            {"field": "impact", "kind": "select", "locator": {"label": "Impact"}},
            {"field": "urgency", "kind": "select", "locator": {"label": "Urgency"}},
            {"field": "service", "kind": "typeahead", "locator": {"label": "Service"}},
            {"field": "cis", "kind": "typeahead", "locator": {"label": "Configuration Item"}, "screenshot": True},
            {"field": "coordinator", "kind": "typeahead", "match": "prefix", "locator": {"label": "Change Coordinator"}},
            {"field": "scheduled_start", "kind": "date", "locator": {"label": "Scheduled Start Date"}},
            {"field": "scheduled_end", "kind": "date", "locator": {"label": "Scheduled End Date"}},
            {"field": "implementation_plan", "kind": "textarea", "locator": {"label": "Implementation Plan"}},
            {"field": "backout_plan", "kind": "textarea", "locator": {"label": "Backout Plan"}},
        ],
        "save": {"role": "button", "name": "Save"},
        "date_format": "%d/%m/%Y %H:%M",
    }


class ModelTests(unittest.TestCase):
    def test_a_change_is_checked_before_any_browser(self):
        request = model.ChangeRequest.model_validate(CHANGE)
        self.assertEqual(request.values()["cis"], ["pgw-app-01", "pgw-app-02"])
        self.assertNotIn("risk_level", request.values())  # empty: left alone in Smart IT
        bad = [
            ({"summary": ""}, "summary"),
            ({"summary": "x" * 101}, "summary"),
            ({"impact": "Huge"}, "impact"),
            ({"scheduled_end": "2026-12-10T21:00"}, "after the scheduled start"),
            ({"scheduled_end": None}, "or neither"),
            ({"scheduled_start": "2026-12-10T22:00+01:00"}, "without a time zone"),
            ({"unknown": 1}, "unknown"),
        ]
        for change, expected in bad:
            with self.subTest(change=change), self.assertRaises(Exception) as caught:
                model.ChangeRequest.model_validate({**CHANGE, **change})
            self.assertIn(expected, str(caught.exception))

    def test_cis_are_trimmed_and_unique(self):
        request = model.ChangeRequest.model_validate({**CHANGE, "cis": [" a ", "A", "", "b"]})
        self.assertEqual(request.cis, ["a", "b"])

    def test_the_shipped_field_map_is_valid_and_maps_every_field(self):
        fields = model.load_field_map()
        self.assertFalse(fields.verified)  # until checked against the real form
        everything = {k: v for k, v in CHANGE.items() if k != "extra"} | {
            "risk_level": "Risk Level 2", "reason": "Upgrade", "coordinator_group": "g",
            "manager_group": "g", "manager": "m", "test_plan": "t"}
        self.assertEqual(fields.unmapped(model.ChangeRequest.model_validate(everything)), [])

    def test_a_value_without_a_step_is_reported(self):
        fields = model.FieldMap.model_validate(fake_map("https://example.test/"))
        request = model.ChangeRequest.model_validate({**CHANGE, "test_plan": "t", "risk_level": "Risk Level 1"})
        self.assertEqual(fields.unmapped(request), ["risk_level", "test_plan"])

    def test_field_map_mistakes_fail_when_saved(self):
        base = fake_map("https://example.test/")
        for steps, expected in (
            ([{"field": "nope", "locator": {"label": "x"}}], "Unknown request field"),
            ([{"field": "summary"}], "needs a locator"),
            ([{"field": "summary", "locator": {"label": "x", "css": "y"}}], "exactly one"),
            ([{"action": "click", "locator": {"role": "tab", "name": "Plans"}}], None),
        ):
            with self.subTest(steps=steps):
                if expected is None:
                    model.FieldMap.model_validate({**base, "steps": steps})
                    continue
                with self.assertRaises(Exception) as caught:
                    model.FieldMap.model_validate({**base, "steps": steps})
                self.assertIn(expected, str(caught.exception))


class Isolated(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.env = patch.dict(os.environ, {"OWL_DB_PATH": self.folder + "/owl.db",
                                           "OWL_CONFIG_DIR": self.folder + "/config"})
        self.env.start()
        self.client = TestClient(app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.env.stop()
        shutil.rmtree(self.folder, ignore_errors=True)


class ApiTests(Isolated):
    def test_templates_are_saved_used_and_deleted(self):
        c = self.client
        made = c.post("/api/change-raise/templates", json={"name": "FW rule", "payload": {"service": "Clearing"}})
        self.assertEqual(made.status_code, 200)
        self.assertEqual(c.post("/api/change-raise/templates", json={"name": "fw RULE", "payload": {}}).status_code, 409)
        self.assertEqual(c.post("/api/change-raise/templates", json={"name": "x", "payload": {"bogus": 1}}).status_code, 422)
        tid = made.json()["id"]
        c.put(f"/api/change-raise/templates/{tid}", json={"name": "FW rule", "payload": {"service": "Payments Gateway"}})
        c.post(f"/api/change-raise/templates/{tid}/used")
        listed = c.get("/api/change-raise/templates").json()["templates"]
        self.assertEqual([(t["name"], t["payload"], t["uses"]) for t in listed], [("FW rule", {"service": "Payments Gateway"}, 1)])
        self.assertEqual(c.delete(f"/api/change-raise/templates/{tid}").status_code, 200)
        self.assertEqual(c.delete(f"/api/change-raise/templates/{tid}").status_code, 404)

    def test_validate_names_the_fields_to_fix(self):
        bad = self.client.post("/api/change-raise/validate", json={"request": {**CHANGE, "summary": ""}}).json()
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["errors"][0]["field"], "summary")
        self.assertTrue(self.client.post("/api/change-raise/validate", json={"request": CHANGE}).json()["ok"])

    def test_field_map_edits_are_checked_and_can_be_reset(self):
        c = self.client
        self.assertEqual(c.put("/api/change-raise/fields", json={"text": "{"}).status_code, 422)
        broken = {**fake_map("https://example.test/"), "steps": [{"field": "summary"}]}
        self.assertEqual(c.put("/api/change-raise/fields", json={"text": json.dumps(broken)}).status_code, 422)
        good = fake_map("https://example.test/")
        self.assertTrue(c.put("/api/change-raise/fields", json={"text": json.dumps(good)}).json()["edited"])
        meta = c.get("/api/change-raise/meta").json()
        self.assertTrue(meta["field_map"]["verified"])
        self.assertEqual(meta["field_map"]["url"], "https://example.test/")
        # A value the edited map cannot place is refused before anything starts.
        refused = c.post("/api/change-raise/runs", json={"request": {**CHANGE, "test_plan": "t"}})
        if meta["playwright"]:
            self.assertEqual(refused.status_code, 422)
            self.assertIn("test_plan", json.dumps(refused.json()))
        self.assertFalse(c.delete("/api/change-raise/fields").json()["edited"])

    def test_settings_are_bounded(self):
        c = self.client
        self.assertEqual(c.put("/api/change-raise/settings", json={"slow_mo_ms": 99999}).status_code, 422)
        saved = c.put("/api/change-raise/settings", json={"browser": "chromium", "slow_mo_ms": 0}).json()
        self.assertEqual(c.get("/api/change-raise/meta").json()["settings"], saved)

    def test_run_files_cannot_escape_the_run_folder(self):
        c = self.client
        self.assertEqual(c.get("/api/change-raise/runs/../../etc").status_code, 404)
        self.assertEqual(c.get("/api/change-raise/runs/20260101-000000-abcd/files/x.png").status_code, 404)
        folder = store.runs_folder() / "20260101-000000-abcd"
        folder.mkdir(parents=True)
        store.write_json(folder / "run.json", {"mode": "fill", "pid": None})
        (folder / "secret.txt").write_text("x")
        self.assertEqual(c.get("/api/change-raise/runs/20260101-000000-abcd/files/secret.txt").status_code, 404)
        # Without a final status and without a process, it ended unreported.
        self.assertEqual(c.get("/api/change-raise/runs/20260101-000000-abcd").json()["phase"], "ended")
        self.assertEqual(c.delete("/api/change-raise/runs/20260101-000000-abcd").status_code, 200)


def chromium_path():
    for path in (os.environ.get("OWL_TEST_CHROMIUM"), "/opt/pw-browsers/chromium"):
        if path and os.path.exists(path):
            return path
    return ""


class FakeSmartIt(BaseHTTPRequestHandler):
    saved = []

    def do_GET(self):
        body = (HERE / "fake_smartit.html").read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        FakeSmartIt.saved.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):
        pass


@unittest.skipUnless(importlib.util.find_spec("playwright"), "Playwright is not installed")
class RunnerTests(Isolated):
    """The real runner, as the backend starts it, against the stand-in form."""

    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeSmartIt)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}/smartit/app/#/create/changePV"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        super().setUp()
        FakeSmartIt.saved.clear()
        settings = {"browser": "chromium", "executable_path": chromium_path(), "headless": True,
                    "slow_mo_ms": 0, "step_timeout_s": 5, "login_timeout_s": 15, "keep_open": False, "trace": False}
        self.assertEqual(self.client.put("/api/change-raise/settings", json=settings).status_code, 200)
        self.client.put("/api/change-raise/fields", json={"text": json.dumps(fake_map(self.url))})

    def wait(self, run_id, seconds=90):
        end = time.time() + seconds
        while time.time() < end:
            state = self.client.get(f"/api/change-raise/runs/{run_id}").json()
            if not state["running"] and state["phase"] in ("done", "failed", "stopped", "ended"):
                return state
            time.sleep(0.3)
        self.fail(f"The run did not finish: {state}")

    def test_fills_every_field_saves_and_reads_the_change_id(self):
        started = self.client.post("/api/change-raise/runs", json={"request": CHANGE, "mode": "save"})
        self.assertEqual(started.status_code, 200, started.text)
        state = self.wait(started.json()["id"])
        self.assertEqual(state["phase"], "done", (state["message"], state["log"]))
        self.assertEqual(state["crq"], "CRQ000000123456")
        self.assertTrue(all(step["state"] == "done" for step in state["steps"]), state["steps"])
        self.assertEqual(len(state["steps"]), 14)  # 13 mapped values and the extra field
        self.assertIn("filled", " ".join(state["screenshots"]))
        shot = self.client.get(f"/api/change-raise/runs/{state['id']}/files/{state['screenshots'][0]}")
        self.assertEqual(shot.headers["content-type"], "image/png")
        saved = FakeSmartIt.saved[-1]
        self.assertEqual(saved, {
            "template": "Firewall rule change",  # not "… - urgent": the exact choice
            "summary": CHANGE["summary"], "notes": "Line one\nLine two", "change_class": "Emergency",
            "impact": "3-Moderate/Limited", "urgency": "2-High",
            "service": "Payments Gateway",  # not "Payments Gateway EU"
            "cis": ["pgw-app-01", "pgw-app-02"], "coordinator": "Jane Doe (jdoe)",
            "scheduled_start": "10/12/2026 22:00", "scheduled_end": "10/12/2026 23:30",
            "implementation_plan": "Apply rule 42.", "backout_plan": "Remove rule 42.", "vendor_ticket": "VT-981",
        })

    def test_fill_mode_never_presses_save(self):
        started = self.client.post("/api/change-raise/runs", json={"request": CHANGE, "mode": "fill"})
        state = self.wait(started.json()["id"])
        self.assertEqual(state["phase"], "done", state["message"])
        self.assertIsNone(state["crq"])
        self.assertEqual(FakeSmartIt.saved, [])

    def test_a_value_with_no_matching_choice_fails_at_that_step(self):
        change = {**CHANGE, "service": "Payments"}  # only longer names exist: never guessed
        state = self.wait(self.client.post("/api/change-raise/runs", json={"request": change, "mode": "save"}).json()["id"])
        self.assertEqual(state["phase"], "failed")
        self.assertIn("Service", state["message"])
        self.assertIn("No choice matches 'Payments'", state["message"])
        failed = [s for s in state["steps"] if s["state"] == "failed"]
        self.assertEqual([s["title"] for s in failed], ["service"])
        self.assertTrue(all(s["state"] == "pending" for s in state["steps"][state["step"] + 1:]))
        self.assertEqual(FakeSmartIt.saved, [])
        self.assertTrue(any("failed" in name for name in state["screenshots"]))

    def test_one_run_at_a_time_and_stop(self):
        slow = {**fake_map(self.url), "steps": [{"action": "wait", "settle_ms": 20000}]
                + fake_map(self.url)["steps"]}
        self.client.put("/api/change-raise/fields", json={"text": json.dumps(slow)})
        first = self.client.post("/api/change-raise/runs", json={"request": CHANGE}).json()
        self.assertEqual(self.client.post("/api/change-raise/runs", json={"request": CHANGE}).status_code, 409)
        end = time.time() + 30
        while self.client.get(f"/api/change-raise/runs/{first['id']}").json()["phase"] != "filling":
            self.assertLess(time.time(), end)
            time.sleep(0.2)
        self.client.post(f"/api/change-raise/runs/{first['id']}/stop", json={})
        state = self.wait(first["id"], 30)
        self.assertEqual(state["phase"], "stopped")
        self.assertEqual(FakeSmartIt.saved, [])


if __name__ == "__main__":
    unittest.main()
