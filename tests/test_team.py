"""Exercise durable specialist coordination and evidence checks."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from robotics_harness import team
from robotics_harness.records import HarnessError
from robotics_harness.runner import execute
from robotics_harness.store import Project, init_project


REPO = Path(__file__).resolve().parents[1]
SPEC = REPO / "examples" / "contact" / "experiment.json"
REFERENCE = {"type": "intake"}
FINDING = {"claim": "observation", "summary": "Intake specifies an explicit goal.",
           "limitations": "This records the declared goal only.", "references": [REFERENCE]}


class TeamTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "project"
        init_project(self.root, "Synthetic contact event", "Check fixture acceptance")
        self.parser = argparse.ArgumentParser()
        team.register(self.parser.add_subparsers(dest="command", required=True))
        self.report = self.root / "report.json"

    def command(self, name, *args):
        parsed = self.parser.parse_args(["team", name, str(self.root), *map(str, args)])
        result, code = team.dispatch(parsed)
        self.assertEqual(code, 0)
        return result

    def route(self, kind, *args):
        return self.command("route", "--kind", kind, "--objective", "Check the scoped observation", *args)

    def claim(self, task, assignee="sam", *args):
        return self.command("claim", task["id"], "--assignee", assignee, *args)

    def submit(self, lease, report):
        self.report.write_text(json.dumps(report), encoding="utf-8")
        return self.command("submit", lease["task"]["id"], "--lease", lease["lease_token"],
                            "--report", self.report)

    def test_profiles_install_without_overwriting(self):
        profiles = team.profiles()
        self.assertEqual([entry["kind"] for entry in profiles], ["plan", "experiment", "diagnosis", "review", "safety"])
        self.assertTrue(all(entry["description"] and entry["developer_instructions"] for entry in profiles))
        directory = self.root / ".codex" / "agents"
        installed = team.install_profiles(directory)
        self.assertEqual(len(installed["installed"]), 5)
        for entry in profiles:
            self.assertIn(str(directory.resolve() / (entry["name"] + ".toml")), installed["installed"])
        self.assertEqual(team.install_profiles(directory)["unchanged"], installed["installed"])
        first = Path(installed["installed"][0])
        first.write_text("operator-owned config\n", encoding="utf-8")
        with self.assertRaisesRegex(HarnessError, "different contents"):
            team.install_profiles(directory)
        self.assertEqual(first.read_text(encoding="utf-8"), "operator-owned config\n")

    def test_pause_reassignment_and_stale_tokens(self):
        self.assertEqual(self.command("status")["tasks"], [])
        self.assertFalse((self.root / ".harness" / "team.sqlite3").exists())
        task = self.route("plan")
        lease = self.claim(task)
        self.assertEqual(self.command("packet", task["id"]), lease["packet"])
        self.assertNotIn(lease["lease_token"], json.dumps(self.command("status")))
        self.assertTrue(self.command("pause", "--reason", "Operator checking scope")["paused"])
        with self.assertRaisesRegex(HarnessError, "coordination is paused"):
            self.submit(lease, FINDING)
        self.assertFalse(self.command("resume")["paused"])
        self.assertEqual(self.command("status")["tasks"][0]["state"], "queued")
        newer = self.claim(task, "mae")
        with self.assertRaisesRegex(HarnessError, "lease token"):
            self.submit(lease, FINDING)
        self.command("reassign", task["id"], "--reason", "Assignment needs another specialist")
        with self.assertRaisesRegex(HarnessError, "lease token"):
            self.submit(newer, FINDING)
        current = self.claim(task, "li")
        finding = self.submit(current, FINDING)
        self.assertEqual(self.submit(current, FINDING), finding)
        with self.assertRaisesRegex(HarnessError, "already completed"):
            self.submit(current, dict(FINDING, summary="Modified submission"))
        status = self.command("status")
        self.assertEqual(status["tasks"][0]["claim_count"], 3)
        self.assertEqual(status["findings"], [finding])
        self.assertIn("lease_revoked", [entry["action"] for entry in status["events"]])
        self.assertEqual(status["tasks"][0]["state"], "completed")

    def test_claims_are_exclusive_bounded_and_recover_after_expiry(self):
        task = self.route("safety")
        with patch("robotics_harness.team.time.time", return_value=1000):
            with ThreadPoolExecutor(max_workers=2) as executor:
                first = executor.submit(self.claim, task, "first", "--lease-seconds", 10)
                second = executor.submit(self.claim, task, "second", "--lease-seconds", 10)
                successes, failures = [], []
                for future in (first, second):
                    try:
                        successes.append(future.result())
                    except HarnessError as exc:
                        failures.append(str(exc))
            self.assertEqual(len(successes), 1)
            self.assertIn("only queued or expired", failures[0])
            lease = successes[0]
            for index in range(3):
                self.claim(self.route("diagnosis"), f"parallel-{index}")
            waiting = self.route("plan")
            with self.assertRaisesRegex(HarnessError, "4 active leases"):
                self.claim(waiting)
        with patch("robotics_harness.team.time.time", return_value=1011):
            with self.assertRaisesRegex(HarnessError, "lease has expired"):
                self.submit(lease, FINDING)
            self.assertEqual(self.command("status")["tasks"][0]["state"], "expired")
            self.assertEqual(self.claim(task, "recover")["task"]["claim_count"], 2)
            self.command("cancel", waiting["id"], "--reason", "Superseded by another analysis")
            with self.assertRaisesRegex(HarnessError, "only queued or expired"):
                self.claim(waiting)

    def test_metric_requires_matching_result_and_review_rechecks_it(self):
        with Project(self.root) as project:
            run_id = project.prepare(SPEC)["run_id"]
        task = self.route("experiment", "--run", run_id)
        lease = self.claim(task)
        self.assertEqual(lease["packet"]["attempts"], [])
        with Project(self.root) as project:
            result = execute(project, run_id)
        self.assertEqual(self.command("packet", task["id"])["attempts"], [])
        fresh = self.command("packet", task["id"], "--current")
        self.assertEqual(fresh["attempts"][0]["record"]["metrics"]["failed_checks"], 0)
        ref = {"type": "attempt", "run_id": run_id, "attempt": 1, "artifact": "result.json"}
        other = self.submit(self.claim(self.route("plan")), FINDING)
        with self.assertRaisesRegex(HarnessError, "captured result.json"):
            self.submit(lease, dict(FINDING, claim="met"))
        with self.assertRaisesRegex(HarnessError, "no cited captured result"):
            self.submit(lease, dict(FINDING, claim="not_met", references=[ref]))
        finding = self.submit(lease, dict(FINDING, claim="met", references=[ref]))
        self.assertEqual(finding["metric_proof"]["value"], 0)
        self.assertEqual(finding["metric_proof"]["environment"], "offline")
        review_task = self.route("review", "--finding", finding["id"])
        self.assertEqual(review_task["run_id"], run_id)
        with self.assertRaisesRegex(HarnessError, "finding author"):
            self.claim(review_task, "SAM")
        review_lease = self.claim(review_task, "independent")
        self.assertEqual(review_lease["packet"]["finding"], finding)
        supported = {"decision": "supported", "summary": "The frozen metric met its registered threshold.",
                     "limitations": "This is a synthetic offline fixture.", "references": [ref]}
        review = self.submit(review_lease, supported)
        self.assertEqual(review["metric_proof"], finding["metric_proof"])
        compare = self.command("compare", finding["id"], other["id"])
        self.assertEqual(compare["left"]["reviews"], [review])
        self.assertIsNone(compare["left"]["reference_error"])
        self.assertFalse(compare["same_claim"])

        Path(result["directory"], "result.json").write_text('{"metrics": {"failed_checks":42}}', encoding="utf-8")
        other_review = self.claim(self.route("review", "--finding", finding["id"]), "other-reviewer")
        with self.assertRaisesRegex(HarnessError, "artifact changed"):
            self.submit(other_review, supported)
        rejection = self.submit(other_review, dict(supported, decision="rejected", references=[]))
        self.assertNotIn("metric_proof", rejection)
        current = self.command("compare", finding["id"], other["id"])
        self.assertIn("artifact changed", current["left"]["reference_error"])
        self.assertEqual([row["decision"] for row in current["left"]["reviews"]], ["supported", "rejected"])

    def test_hardware_attestation_and_cross_scope_references_do_not_prove_a_metric(self):
        with Project(self.root) as project:
            run_id = project.prepare(SPEC)["run_id"]
            other_run = project.prepare(REPO / "examples" / "mobile" / "experiment.json")["run_id"]
            source = self.root / "hardware.log"
            source.write_text("Operator observed contact.", encoding="utf-8")
            evidence = project.evidence("outcome", "hardware", source, "Manual account", run_id)
            scoped_note = project.note("observation", "Different run.", other_run, None)
        lease = self.claim(self.route("experiment", "--run", run_id))
        evidence_ref = {"type": "evidence", "id": evidence["id"]}
        with self.assertRaisesRegex(HarnessError, "captured result.json"):
            self.submit(lease, dict(FINDING, claim="met", references=[evidence_ref]))
        with self.assertRaisesRegex(HarnessError, "out-of-scope note"):
            self.submit(lease, dict(FINDING, references=[{"type": "note", "id": scoped_note["id"]}]))
        finding = self.submit(lease, dict(FINDING, references=[evidence_ref]))
        self.assertEqual(finding["references"][0]["identity"]["assessment"], "operator_attestation")
        self.assertNotIn("metric_proof", finding)

    def test_invalid_or_unsubstantiated_reports_do_not_complete_tasks(self):
        lease = self.claim(self.route("plan"))
        for report, message in (
            (dict(FINDING, references=[]), "observation requires"),
            (dict(FINDING, references=[{"type": []}]), "object with a type"),
            (dict(FINDING, references=[REFERENCE, REFERENCE]), "duplicate"),
            (dict(FINDING, references=[{"type": "note", "id": 2 ** 90}]), "SQLite integer"),
            (dict(FINDING, verdict="met"), "report fields"),
        ):
            with self.subTest(report=report):
                with self.assertRaisesRegex(HarnessError, message):
                    self.submit(lease, report)
        self.assertEqual(self.command("status")["findings"], [])
        finding = self.submit(lease, dict(FINDING, claim="hypothesis", references=[]))
        reviewer = self.claim(self.route("review", "--finding", finding["id"]), "reviewer")
        proposal = {"decision": "supported", "summary": "Idea needs a real baseline.",
                    "limitations": "The evidence records an intake only.", "references": [REFERENCE]}
        with self.assertRaisesRegex(HarnessError, "hypothesis requires an observed finding"):
            self.submit(reviewer, proposal)
        assessment = self.submit(reviewer, dict(proposal, decision="needs_evidence", references=[]))
        self.assertEqual(assessment["decision"], "needs_evidence")


if __name__ == "__main__":
    unittest.main()
