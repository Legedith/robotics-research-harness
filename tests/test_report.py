"""Evidence report checks with real project records and captured artifacts."""

import argparse
from html.parser import HTMLParser
import json
from pathlib import Path
import stat
import tempfile
import unittest

from robotics_harness import study, team
from robotics_harness.records import HarnessError
from robotics_harness.report import dispatch, register, write_report
from robotics_harness.runner import execute
from robotics_harness.store import Project, init_project


REPO = Path(__file__).resolve().parents[1]
INJECTED = '</style><script src="https://example.invalid/private.js"></script><img src=x>'


class ReportMarkup(HTMLParser):
    def __init__(self, document):
        super().__init__()
        self.tags = []
        self.feed(document)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.project_path = self.root / "private-project"
        init_project(self.project_path, f"Private intake {INJECTED}", "Private acceptance criterion")
        self.project = self.enterContext(Project(self.project_path))

    def export(self, name="console.html", **options):
        output = self.root / name
        summary = write_report(self.project, output, **options)
        return output.read_text(), summary

    def test_empty_file_permissions_invocation_and_existing_target(self):
        parser = argparse.ArgumentParser()
        register(parser.add_subparsers(dest="command", required=True))
        output = self.root / "export.html"
        args = parser.parse_args(["report", str(self.project_path), "--output", str(output)])
        summary, code = dispatch(args)
        self.assertEqual(code, 0)
        self.assertEqual(summary["runs"], 0)
        self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600)
        original = output.read_bytes()
        for missing in (b"No experiments prepared.", b"No research notes recorded.",
                        b"No external evidence recorded."):
            self.assertIn(missing, original)
        self.assertNotIn(b"Investigation progress", original)
        self.assertFalse((self.project.state / "team.sqlite3").exists())
        with self.assertRaisesRegex(HarnessError, "already exists"):
            dispatch(args)
        self.assertEqual(output.read_bytes(), original)
        self.assertEqual(list(self.root.glob(".evidence-*")), [])
        with self.assertRaisesRegex(HarnessError, "either a share summary or"):
            self.export(share=True, include_content=True)

    def test_operator_content_is_explicit_and_escaped_share_strips_private_values(self):
        spec = REPO / "examples/contact/experiment.json"
        run_id = self.project.prepare(spec)["run_id"]
        attempt = execute(self.project, run_id)
        self.assertEqual(attempt["verdict"], "met")
        first = self.project.note("conclusion", f"Private original note {INJECTED}", run_id, None)
        self.project.note("conclusion", "Private corrected note", run_id, first["id"])
        trace = self.root / "private-operator-file.txt"
        trace.write_text("No hardware data in this test")
        record = self.project.evidence("outcome", "hardware", trace, f"Private operator scope {INJECTED}", run_id)

        local, _ = self.export()
        for text in ("Held-out target RMSE", "Recorded observer cases", "failed_checks", "Expectation met",
                     "Integrity checked", "Superseded", "Revises note 1", "Operator attestation",
                     "Bytes verified", "Hardware", run_id, record["sha256"]):
            self.assertIn(text, local)
        for text in (str(self.root), trace.name, "Private intake", "Private original note",
                     "Private operator scope", "No motion was executed."):
            self.assertNotIn(text, local)

        detailed, summary = self.export("content.html", include_content=True)
        self.assertTrue(summary["includes_content"])
        for text in ("Private intake", "Private original note", "Private corrected note",
                     "Private operator scope", "No motion was executed.", "&lt;script"):
            self.assertIn(text, detailed)
        self.assertNotIn(INJECTED, detailed)
        tags = ReportMarkup(detailed).tags
        self.assertEqual([attrs for name, attrs in tags if name == "script"], [{}])
        self.assertFalse(any("src" in attrs for _, attrs in tags))

        shared, summary = self.export("share.html", share=True)
        self.assertEqual(summary["mode"], "share")
        for text in (str(self.root), trace.name, run_id, record["id"], record["sha256"],
                     attempt["started"], "failed_checks", "Held-out target RMSE", "Private",
                     "Other recorded metrics", "Run provenance", "Artifact identity"):
            self.assertNotIn(text, shared)
        for text in ("Share summary", "Expectation met", "Operator attestation", "Bytes verified", "Superseded"):
            self.assertIn(text, shared)

    def test_issues_suppress_comparisons_and_unattached_files_can_be_checked(self):
        good = self.project.prepare(REPO / "examples/mobile/experiment.json")["run_id"]
        attempt = execute(self.project, good)
        project_artifact = self.root / "record.txt"
        project_artifact.write_text("artifact")
        unattached = self.project.evidence("source", "offline", project_artifact, "Local source", None)

        present, _ = self.export("present.html")
        self.assertIn("shared route scale", present)
        self.assertIn("Bytes verified", present)
        self.assertIn("Project evidence", present)

        (Path(attempt["directory"]) / "result.json").write_text('{"metrics":{"failed_checks":0}}')
        (self.project.state / unattached["file"]).write_text("modified")
        broken, _ = self.export("broken.html")
        self.assertIn("Integrity issue", broken)
        self.assertIn("Measurements are unavailable", broken)
        self.assertIn("Bytes unavailable or altered", broken)
        self.assertNotIn("shared route scale", broken)
        self.assertNotIn("failed_checks", broken)

    def test_custom_metric_locators_are_withheld_unless_selected(self):
        name = "/private/path/temperature"
        adapter = "from pathlib import Path; Path('result.json').write_text(" + repr(
            json.dumps({"metrics": {name: 12}})
        ) + ")"
        spec = {
            "schema": 1, "environment": "offline", "question": "Q", "hypothesis": "H",
            "comparison": "C", "stop": "S", "argv": ["{python}", "-c", adapter],
            "inputs": [], "timeout_seconds": 3, "max_attempts": 1,
            "expect": {"metric": name, "operator": "==", "threshold": 12},
        }
        spec_path = self.root / "custom.json"
        spec_path.write_text(json.dumps(spec))
        run_id = self.project.prepare(spec_path)["run_id"]
        execute(self.project, run_id)
        plain, _ = self.export()
        content, _ = self.export("with-content.html", include_content=True)
        self.assertNotIn(name, plain)
        self.assertIn("Predeclared measure", plain)
        self.assertIn(name, content)

    def test_missed_expectations_and_failed_attempts_have_distinct_states(self):
        spec_path = self.root / "cases.json"
        spec = {
            "schema": 1, "environment": "offline", "question": "Q", "hypothesis": "H",
            "comparison": "C", "stop": "S", "argv": ["{python}", "-c", "raise SystemExit(8)"],
            "inputs": [], "timeout_seconds": 3, "max_attempts": 1,
            "expect": {"metric": "score", "operator": "==", "threshold": 1},
        }
        spec_path.write_text(json.dumps(spec))
        failed = self.project.prepare(spec_path)["run_id"]
        self.assertIsNone(execute(self.project, failed)["verdict"])
        value = json.dumps({"metrics": {"score": 0}})
        spec["argv"][-1] = f"from pathlib import Path; Path('result.json').write_text({value!r})"
        spec_path.write_text(json.dumps(spec))
        missed = self.project.prepare(spec_path)["run_id"]
        self.assertEqual(execute(self.project, missed)["verdict"], "not_met")
        spec["replicate"] = "pending"
        spec_path.write_text(json.dumps(spec))
        self.project.prepare(spec_path)
        document, _ = self.export()
        for text in ('data-filter="no_result"', 'data-filter="not_met"', 'data-filter="prepared"',
                     "Process failed", "Exit 8", "Expectation missed", "No attempts recorded."):
            self.assertIn(text, document)

    def test_coordination_and_study_progress_respect_report_disclosure(self):
        parser = argparse.ArgumentParser()
        team.register(parser.add_subparsers(dest="command", required=True))

        def command(name, *arguments):
            args = parser.parse_args(["team", name, str(self.project_path), *map(str, arguments)])
            result, code = team.dispatch(args)
            self.assertEqual(code, 0)
            return result

        findings = [
            {"claim": "observation", "summary": f"Private finding {INJECTED}",
             "limitations": "Private scope", "references": [{"type": "intake"}]},
            {"decision": "supported", "summary": "Private review", "limitations": "Private review scope",
             "references": [{"type": "intake"}]},
        ]
        role = command("route", "--kind", "plan", "--objective", "Completed objective")
        for assignee, report in zip(("HiddenAuthor", "HiddenReviewer"), findings, strict=True):
            lease = command("claim", role["id"], "--assignee", assignee)
            record_path = self.root / "review.json"
            record_path.write_text(json.dumps(report))
            submitted = command("submit", role["id"], "--lease", lease["lease_token"], "--report", record_path)
            if assignee == "HiddenAuthor":
                role = command("route", "--kind", "review", "--objective", "Review objective",
                               "--finding", submitted["id"])
        command("route", "--kind", "diagnosis", "--objective", "Private pending objective")

        registered = study.prepare(self.project, REPO / "examples/mobile/study.json")
        arm = registered["pairs"][0]["arms"]["baseline"]
        self.assertIsNotNone(execute(self.project, arm["run_id"])["verdict"])
        local, _ = self.export()
        shared, _ = self.export("share.html", share=True)
        content, _ = self.export("with-content.html", include_content=True)

        for document in (local, shared, content):
            for value in ("Investigation progress", "1 queued", "1 of 1", "Supported",
                          "1 of 8 arms evaluated and verified", "7 prepared"):
                self.assertIn(value, document)
            for value in ("HiddenAuthor", "HiddenReviewer", "robotics-diagnosis", registered["study_id"]):
                self.assertNotIn(value, document)
        selected = ["Private finding", "Private review", "Private pending objective", registered["protocol"]["name"]]
        for value in selected:
            self.assertIn(value, content)
            self.assertNotIn(value, local)
            self.assertNotIn(value, shared)
        self.assertNotIn(INJECTED, content)
