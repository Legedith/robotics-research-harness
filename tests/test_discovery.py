"""Verify guided discovery records and their intake and integrity boundaries."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


ROOT = Path(__file__).resolve().parents[1]
CLI = [sys.executable, "-B", "-m", "robotics_harness"]


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "project"
        self.form = self.root / "discovery.json"
        self.invoke("init", self.project, "--task", "Diagnose an offset in an unfamiliar encoder trace",
                    "--success", "Observe independent positions at matched times")

    def invoke(self, *arguments, code=0):
        process = subprocess.run([*CLI, *map(str, arguments)], cwd=ROOT, capture_output=True,
                                 text=True, check=False, timeout=10)
        self.assertEqual(process.returncode, code, process.stderr or process.stdout)
        return json.loads(process.stdout) if code == 0 else process.stderr

    def command(self, action, *args, code=0):
        return self.invoke("discover", action, self.project, *args, code=code)

    def template(self):
        form = self.command("template")
        form.update(domain="Joint encoder timing", system_scope="Offline synthetic position and time data")
        return form

    def save(self, form, code=0):
        self.form.write_text(json.dumps(form), encoding="utf-8")
        return self.command("record", self.form, code=code)

    def test_template_and_frozen_history_hold_blockers_and_intake(self):
        self.assertEqual(self.command("status"), {"records": []})
        form = self.template()
        self.assertFalse((self.project / ".harness" / "discovery").exists())
        blockers = {entry["area"] for entry in form["unknowns"] if entry["blocks_experiment"]}
        self.assertEqual(blockers, {"task", "measurement", "authority"})
        first = self.save(form)
        self.assertEqual(first["state"], "blocked")
        self.assertFalse(first["reused"])
        self.assertTrue(self.save(form)["reused"])
        retained = self.command("status", first["discovery_id"])
        self.assertEqual(retained["record"], form)

        intake = self.project / "project.json"
        current = json.loads(intake.read_text(encoding="utf-8"))
        current["success"] = "Define a stop condition using independent positions"
        intake.write_text(json.dumps(current), encoding="utf-8")
        self.assertEqual(self.command("status", first["discovery_id"])["state"], "intake_changed")
        second = self.save(form)
        self.assertNotEqual(first["discovery_id"], second["discovery_id"])
        self.assertEqual({entry["state"] for entry in self.command("status")["records"]}, {"blocked", "intake_changed"})

    def test_proposed_offline_comparison_and_no_execution_side_effect(self):
        form = self.template()
        form["facts"] = [{"area": "measurement", "observation": "Reference timestamps are recorded by a second clock",
                          "source": "Encoder recorder documentation, clock behavior section"}]
        form["unknowns"] = []
        self.assertEqual(self.save(form)["state"], "needs_comparison")
        form["proposed_experiment"] = {
            "environment": "simulation", "question": "Can start offset explain measured encoder lag?",
            "hypothesis": "A fixed time correction reduces angle error during a varying-speed trial",
            "comparison": "Keep matched timestamp samples and compare a zero offset and a fitted offset",
            "observation": "Compare against encoder angle from the independent recorder",
            "stop_condition": "Score the frozen holdout once and report the matched error",
        }
        result = self.save(form)
        self.assertEqual(result["state"], "comparison_proposed")
        self.assertEqual(list((self.project / ".harness" / "runs").iterdir()), [])

    def test_rejects_unsupported_proposal_and_detects_modified_history(self):
        form = self.template()
        form["proposed_experiment"] = dict.fromkeys(
            ("environment", "question", "hypothesis", "comparison", "observation", "stop_condition"), "hardware"
        )
        self.assertIn("offline or simulation", self.save(form, code=2))
        form["proposed_experiment"] = None
        record = self.save(form)
        store = self.project / ".harness" / "discovery" / f"{record['discovery_id']}.json"
        altered = json.loads(store.read_text(encoding="utf-8"))
        altered["record"]["domain"] = "Unrecorded change"
        store.write_text(json.dumps(altered), encoding="utf-8")
        self.assertIn("digest mismatch", self.command("status", record["discovery_id"], code=2))
