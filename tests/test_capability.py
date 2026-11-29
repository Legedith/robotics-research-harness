"""Exercise the complete capability improvement and reuse workflow."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from robotics_harness import capability
from robotics_harness.records import HarnessError, file_identity
from robotics_harness.runner import execute
from robotics_harness.store import Project, init_project


ADAPTER = """
import json
from pathlib import Path
from normalizer import normalize

value = normalize(float(Path("sample.txt").read_text()))
error = abs(value - 1.25)
Path("result.json").write_text(json.dumps({"metrics": {"position_error_m": error}}))
"""


class CapabilityTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "project"
        self.fixture = self.root / "fixture"
        self.fixture.mkdir()
        init_project(self.project, "Check distance normalization", "Resolve a unit mismatch")
        self.adapter = self.fixture / "adapter.py"
        self.adapter.write_text(ADAPTER, encoding="utf-8")
        self.normalizer = self.fixture / "normalizer.py"
        (self.fixture / "sample.txt").write_text("1250", encoding="utf-8")
        self.parser = argparse.ArgumentParser()
        capability.register(self.parser.add_subparsers(dest="command", required=True))

    def command(self, name, *args, exit_code=0):
        parsed = self.parser.parse_args(["capability", name, str(self.project), *map(str, args)])
        result, code = capability.dispatch(parsed)
        self.assertEqual(code, exit_code)
        return result

    def prepare(self, scale, **overrides):
        self.normalizer.write_text(f"def normalize(value):\n    return value * {scale}\n", encoding="utf-8")
        spec = {
            "schema": 1, "environment": "offline", "argv": ["{python}", "adapter.py"],
            "question": "Do normalized distances match the known spacing?",
            "hypothesis": "Normalization returns fixture distances in meters.",
            "comparison": "Compare to the labeled fixture distance.",
            "stop": "Stop after one evaluated attempt.",
            "inputs": ["adapter.py", "normalizer.py", "sample.txt"], "timeout_seconds": 3,
            "max_attempts": 2, "expect": {"metric": "position_error_m", "operator": "==", "threshold": 0},
            **overrides,
        }
        with Project(self.project) as project:
            return project.prepare_spec(spec, self.fixture)["run_id"]

    def execute(self, identifier):
        with Project(self.project) as project:
            return execute(project, identifier)

    def record_gap(self, baseline):
        failure = self.command("failure", "--run", baseline, "--summary", "Normalized distance used the wrong unit")
        return self.command("gap", failure["id"], "--summary", "Unit normalization omits conversion",
                            "--scope", "Offline fixture with input distances in millimeters")

    def propose(self, gap):
        return self.command("propose", gap["id"], "--summary", "Convert distance to meters",
                            "--artifact", "normalizer.py", self.normalizer)

    def start(self, candidate_scale=0.001):
        baseline = self.prepare(1)
        self.assertEqual(self.execute(baseline)["verdict"], "not_met")
        gap = self.record_gap(baseline)
        regression = self.prepare(candidate_scale)
        return baseline, regression, self.propose(gap)

    def retain(self, proposal):
        return self.command("retain", proposal["id"], "--name", "distance-normalization",
                            "--summary", "Normalize millimeter sensor positions before replay")

    def test_failed_attempt_to_reusable_validated_export(self):
        empty = self.command("status")
        self.assertEqual(empty["failures"], [])
        self.assertFalse((self.project / ".harness" / "capabilities.sqlite3").exists())
        baseline, regression, proposal = self.start()
        with self.assertRaisesRegex(HarnessError, "latest verification"):
            self.retain(proposal)

        self.assertEqual(self.execute(regression)["verdict"], "met")
        verification = self.command("verify", proposal["id"], "--run", regression)
        self.assertEqual(verification["status"], "improved")
        self.assertEqual(verification["changed_inputs"], ["normalizer.py"])
        self.assertEqual(verification["baseline"]["run_id"], baseline)
        self.assertEqual(verification["baseline"]["metric_value"], 1248.75)
        self.assertEqual(verification["regression"]["metric_value"], 0)
        self.assertEqual(verification["regression"]["expectation"],
                         {"metric": "position_error_m", "operator": "==", "threshold": 0})
        self.assertEqual(self.command("verify", proposal["id"], "--run", regression), verification)
        retained = self.retain(proposal)
        self.assertEqual(self.retain(proposal), retained)

        destination = self.root / "exports" / "normalization.zip"
        result = self.command("export", retained["id"], destination)
        self.assertFalse(result["reused"])
        self.assertEqual(result["sha256"], file_identity(destination)["sha256"])
        self.assertTrue(self.command("export", retained["id"], destination)["reused"])
        with ZipFile(destination) as bundle:
            self.assertEqual(bundle.namelist(), ["capability.json", "artifacts/normalizer.py"])
            manifest = json.loads(bundle.read("capability.json"))
            self.assertEqual(manifest["artifacts"], proposal["artifacts"])
            self.assertEqual(manifest["evidence"]["regression"], verification["regression"])
            self.assertEqual(bundle.read("artifacts/normalizer.py"), self.normalizer.read_bytes())
        ledger = self.command("status")
        self.assertEqual(ledger["retained"], [retained])
        self.assertEqual(ledger["verifications"], [verification])
        destination.write_bytes(b"existing user data")
        with self.assertRaisesRegex(HarnessError, "export already exists"):
            self.command("export", retained["id"], destination)
        self.assertEqual(destination.read_bytes(), b"existing user data")

    def test_honest_unsuccessful_regression_is_recorded_and_cannot_be_retained(self):
        _, regression, proposal = self.start(candidate_scale=0.002)
        self.assertEqual(self.execute(regression)["verdict"], "not_met")
        verification = self.command("verify", proposal["id"], "--run", regression, exit_code=1)
        self.assertEqual(verification["status"], "not_improved")
        self.assertEqual(verification["regression"]["metric_value"], 1.25)
        self.assertEqual(self.command("status")["verifications"], [verification])
        with self.assertRaisesRegex(HarnessError, "latest verification"):
            self.retain(proposal)

    def test_same_run_unsettled_changed_controls_and_uncontrolled_inputs_are_rejected(self):
        baseline, regression, proposal = self.start()
        with self.assertRaisesRegex(HarnessError, "separate frozen runs"):
            self.command("verify", proposal["id"], "--run", baseline)
        with self.assertRaisesRegex(HarnessError, "no settled attempt"):
            self.command("verify", proposal["id"], "--run", regression)
        easier = self.prepare(0.001, expect={"metric": "position_error_m", "operator": "<=", "threshold": 1})
        self.execute(easier)
        with self.assertRaisesRegex(HarnessError, "identical frozen intake and experiment controls"):
            self.command("verify", proposal["id"], "--run", easier)
        (self.fixture / "sample.txt").write_text("1000", encoding="utf-8")
        other_case = self.prepare(0.001)
        self.execute(other_case)
        with self.assertRaisesRegex(HarnessError, "exactly the proposed artifacts"):
            self.command("verify", proposal["id"], "--run", other_case)
        alternate_fix = self.prepare(0.002)
        self.execute(alternate_fix)
        with self.assertRaisesRegex(HarnessError, "exactly the proposed artifacts"):
            self.command("verify", proposal["id"], "--run", alternate_fix)
        self.assertEqual(self.command("status")["verifications"], [])

    def test_result_produced_before_proposal_cannot_establish_improvement(self):
        baseline = self.prepare(1)
        self.execute(baseline)
        gap = self.record_gap(baseline)
        run = self.prepare(0.001)
        self.execute(run)
        proposal = self.propose(gap)
        with self.assertRaisesRegex(HarnessError, "must execute after"):
            self.command("verify", proposal["id"], "--run", run)
        self.assertEqual(self.command("status")["verifications"], [])

    def test_modified_regression_and_proposal_artifacts_prevent_promotion(self):
        _, regression, proposal = self.start()
        report = self.execute(regression)
        verification = self.command("verify", proposal["id"], "--run", regression)
        retained = self.retain(proposal)
        result_path = Path(report["directory"]) / "result.json"
        original = result_path.read_bytes()
        result_path.write_text('{"metrics": {"position_error_m": 999}}', encoding="utf-8")
        with self.assertRaisesRegex(HarnessError, "failed evidence verification"):
            self.retain(proposal)
        with self.assertRaisesRegex(HarnessError, "failed evidence verification"):
            self.command("export", retained["id"], self.root / "tampered.zip")
        result_path.write_bytes(original)

        artifact = proposal["artifacts"]["normalizer.py"]
        artifact_path = self.project / ".harness" / "capability-artifacts" / artifact["sha256"]
        artifact_path.write_text("changed", encoding="utf-8")
        with self.assertRaisesRegex(HarnessError, "proposal artifact is missing or changed"):
            self.command("export", retained["id"], self.root / "tampered.zip")
        self.assertFalse((self.root / "tampered.zip").exists())
        self.assertEqual(self.command("status")["verifications"], [verification])

    def test_process_failure_is_valid_only_if_original_baseline_does_not_pass(self):
        self.adapter.write_text(
            ADAPTER.replace(
                "error = abs(value - 1.25)",
                'if Path.cwd().parent.name == "1" and value > 10:\n'
                '    raise SystemExit(9)\nerror = abs((value if value <= 10 else value / 1000) - 1.25)',
            ),
            encoding="utf-8",
        )
        baseline = self.prepare(1)
        self.assertEqual(self.execute(baseline)["status"], "process_failed")
        gap = self.record_gap(baseline)
        regression = self.prepare(0.001)
        proposal = self.propose(gap)
        self.assertEqual(self.execute(regression)["verdict"], "met")
        self.command("verify", proposal["id"], "--run", regression)
        self.assertEqual(self.execute(baseline)["verdict"], "met")
        with self.assertRaisesRegex(HarnessError, "baseline also passed"):
            self.retain(proposal)

    def test_proposal_cannot_archive_paths_outside_a_frozen_input(self):
        baseline = self.prepare(1)
        self.execute(baseline)
        gap = self.record_gap(baseline)
        for bad_name in ("../normalizer.py", "/tmp/normalizer.py", "C:normalizer.py", "data\\normalizer.py"):
            with self.subTest(bad_name=bad_name):
                with self.assertRaisesRegex(HarnessError, "safe relative frozen input path"):
                    self.command("propose", gap["id"], "--summary", "Add normalization",
                                 "--artifact", bad_name, self.normalizer)
        self.assertEqual(self.command("status")["proposals"], [])


if __name__ == "__main__":
    unittest.main()
