"""Exercise the CLI through subprocesses and disposable projects."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from textwrap import dedent
import time
import unittest


REPO = Path(__file__).resolve().parents[1]
CLI = [sys.executable, "-B", "-m", "robotics_harness"]
WRITE_RESULT = """
from pathlib import Path
Path('result.json').write_text('{"metrics":{"score":1}}', encoding='utf-8')
"""


class CliTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "project"
        self.fixture = self.root / "fixture"
        self.fixture.mkdir()
        self.command("init", "--task", "Distinguish synthetic conditions",
                     "--success", "Register the expected metric outcome")

    def invoke(self, command, *args):
        return subprocess.run(
            [*CLI, command, str(self.project), *map(str, args)],
            cwd=REPO, text=True, capture_output=True, timeout=10,
        )

    def command(self, command, *args, code=0):
        completed = self.invoke(command, *args)
        self.assertEqual(completed.returncode, code, completed.stderr or completed.stdout)
        if code == 2:
            self.assertFalse(completed.stdout)
            return completed.stderr
        return json.loads(completed.stdout)

    def adapter_spec(self, source=WRITE_RESULT, **overrides):
        (self.fixture / "adapter.py").write_text(dedent(source), encoding="utf-8")
        spec_data = {
            "schema": 1,
            "environment": "offline",
            "question": "Does the fixture produce usable evidence?",
            "hypothesis": "The report contains the expected metric.",
            "comparison": "Compare the score to a predeclared threshold.",
            "stop": "Stop at the exit of the bounded fixture.",
            "argv": ["{python}", "adapter.py"],
            "inputs": ["adapter.py"],
            "timeout_seconds": 3,
            "max_attempts": 2,
            "expect": {"metric": "score", "operator": "==", "threshold": 1},
            **overrides,
        }
        spec = self.fixture / "experiment.json"
        spec.write_text(json.dumps(spec_data), encoding="utf-8")
        return spec

    def prepare(self, spec):
        return self.command("prepare", spec)["run_id"]

    def run_directory(self, run_id):
        return self.project / ".harness" / "runs" / run_id

    def test_included_examples(self):
        for example, environment in (("contact", "offline"), ("mobile", "simulation")):
            with self.subTest(example=example):
                spec = REPO / "examples" / example / "experiment.json"
                run_id = self.prepare(spec)
                report = self.command("run", run_id)
                self.assertEqual((report["environment"], report["verdict"]), (environment, "met"))
                self.assertEqual(report["metrics"]["failed_checks"], 0)
                self.assertIsNotNone(report["executable"]["sha256"])
                result = json.loads((Path(report["directory"]) / "result.json").read_text())
                self.assertTrue(all(result["observations"]["checks"].values()))
                verified = self.command("verify", run_id)
                self.assertTrue(verified["integrity"] and verified["settled"])
                self.assertEqual(verified["attempts"], [report])

    def test_preparation_reuses_identity_and_detects_altered_snapshot(self):
        spec = self.adapter_spec()
        prepared = self.command("prepare", spec)
        run_id = prepared["run_id"]
        duplicate = self.command("prepare", spec)
        self.assertFalse(prepared["reused"])
        self.assertEqual(duplicate, {**prepared, "reused": True})

        self.adapter_spec("raise SystemExit(3)")
        self.assertNotEqual(self.prepare(spec), run_id)
        report = self.command("run", run_id)
        self.assertEqual(report["metrics"]["score"], 1)

        snapshot = self.run_directory(run_id) / "inputs" / "adapter.py"
        snapshot.write_text("raise SystemExit(9)", encoding="utf-8")
        verified = self.command("verify", run_id, code=1)
        self.assertFalse(verified["integrity"])
        self.assertIn("frozen input digest mismatch", verified["errors"][0])
        self.assertIn("frozen input digest mismatch", self.command("run", run_id, code=2))
        self.assertIn("frozen input digest mismatch", self.command("prepare", self.adapter_spec(), code=2))

    def test_result_from_failed_attempt_is_never_reused(self):
        spec = self.adapter_spec("""
            from pathlib import Path
            if Path.cwd().parent.name == '1':
                Path('result.json').write_text('{"metrics":{"score":1}}', encoding='utf-8')
                raise SystemExit(6)
        """)
        run_id = self.prepare(spec)
        first = self.command("run", run_id, code=1)
        second = self.command("run", run_id, code=1)
        self.assertEqual((first["status"], first["exit_code"]), ("process_failed", 6))
        self.assertEqual((second["status"], second["attempt"]), ("invalid_result", 2))
        self.assertTrue((Path(first["directory"]) / "work" / "result.json").is_file())
        self.assertFalse((Path(second["directory"]) / "work" / "result.json").exists())
        for attempt in (first, second):
            self.assertIsNone(attempt["verdict"])
            self.assertNotIn("result.json", attempt["files"])
        verification = self.command("verify", run_id)
        self.assertTrue(verification["integrity"])
        self.assertEqual(verification["attempts"], [first, second])
        self.assertIn("attempt budget exhausted", self.command("run", run_id, code=2))

    def test_process_timeout_and_unavailable_executable(self):
        with self.subTest(status="timed_out"):
            spec = self.adapter_spec("import time\ntime.sleep(2)\n", timeout_seconds=0.15)
            report = self.command("run", self.prepare(spec), code=1)
            self.assertEqual(report["status"], "timed_out")
            self.assertIn("adapter exceeded", report["error"])
            self.assertIsNone(report["verdict"])
        with self.subTest(status="launch_failed"):
            absent = self.fixture / "absent-executable"
            spec = self.adapter_spec(argv=[str(absent)])
            report = self.command("run", self.prepare(spec), code=1)
            self.assertEqual(report["status"], "launch_failed")
            self.assertIn("trusted executable unavailable", report["error"])
            self.assertIsNone(report["verdict"])

    def test_abandoned_attempt_holds_lock_until_adapter_exits(self):
        spec = self.adapter_spec("""
            from pathlib import Path
            import time

            if Path.cwd().parent.name == '1':
                Path('ready').touch()
                deadline = time.monotonic() + 6
                while not Path('release').exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
            Path('result.json').write_text('{"metrics":{"score":1}}', encoding='utf-8')
        """, timeout_seconds=8)
        run_id = self.prepare(spec)
        work = self.run_directory(run_id) / "attempts" / "1" / "work"
        args = [*CLI, "run", str(self.project), run_id]
        with subprocess.Popen(args, cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as runner:
            try:
                deadline = time.monotonic() + 3
                while not (work / "ready").exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue((work / "ready").exists())
                runner.kill()
                runner.communicate(timeout=2)
                self.assertIn("project busy", self.command("recover", run_id, code=2))
                pending = self.command("verify", run_id, code=1)
                self.assertFalse(pending["settled"])
                (work / "release").touch()

                deadline = time.monotonic() + 3
                while True:
                    blocked_run = self.command("run", run_id, code=2)
                    if "project busy" not in blocked_run or time.monotonic() >= deadline:
                        break
                    time.sleep(0.02)
                self.assertIn("unreconciled attempt", blocked_run)
                self.assertTrue((work / "result.json").is_file())
            finally:
                if runner.poll() is None:
                    runner.terminate()
                    runner.communicate(timeout=3)
                if work.is_dir():
                    (work / "release").touch(exist_ok=True)

        recovered = self.command("recover", run_id)
        self.assertTrue(recovered["reconciled"])
        self.assertEqual(recovered["last_attempt"]["status"], "interrupted")
        self.assertIsNone(recovered["last_attempt"]["verdict"])
        self.assertNotIn("result.json", recovered["last_attempt"]["files"])
        self.assertFalse(self.command("recover", run_id)["reconciled"])
        resumed = self.command("run", run_id)
        self.assertEqual((resumed["attempt"], resumed["verdict"]), (2, "met"))
        verification = self.command("verify", run_id)
        self.assertEqual(verification["attempts"], [recovered["last_attempt"], resumed])

    def test_hardware_execution_spec_is_rejected_before_preparation(self):
        spec = self.adapter_spec(environment="hardware")
        error = self.command("prepare", spec, code=2)
        self.assertIn("execution supports offline and simulation only", error)
        self.assertEqual(self.command("status")["runs"], [])

    def test_evidence_attachment_does_not_promote_verdict_and_tampering_is_detected(self):
        spec = self.adapter_spec(expect={"metric": "score", "operator": ">", "threshold": 1})
        run_id = self.prepare(spec)
        report = self.command("run", run_id, code=1)
        self.assertEqual(report["verdict"], "not_met")

        trace = self.fixture / "mock-operator-trace.txt"
        trace.write_text("Synthetic test fixture. No physical observation.\n", encoding="utf-8")
        attached = self.command(
            "evidence", "--stage", "outcome", "--environment", "hardware",
            "--artifact", trace, "--summary", "Synthetic fixture for the hardware evidence label",
            "--run", run_id,
        )
        self.assertEqual(attached["assessment"], "operator_attestation")
        trace.write_text("Changed source file.\n", encoding="utf-8")
        verified = self.command("verify", run_id)
        self.assertTrue(verified["integrity"])
        self.assertEqual(verified["environment"], "offline")
        self.assertEqual(verified["external_evidence"], [attached])
        self.assertEqual(verified["attempts"][0]["verdict"], "not_met")

        copied_trace = self.project / ".harness" / attached["file"]
        copied_trace.write_text("Changed retained evidence.\n", encoding="utf-8")
        captured_result = Path(report["directory"]) / "result.json"
        captured_result.write_text('{"metrics":{"score":2}}', encoding="utf-8")
        altered = self.command("verify", run_id, code=1)
        self.assertFalse(altered["integrity"])
        self.assertTrue(any("captured evidence digest mismatch" in error for error in altered["errors"]))
        self.assertTrue(any(f"external evidence {attached['id']}" in error for error in altered["errors"]))

    def test_contradictory_note_retains_its_superseded_history(self):
        run_id = self.prepare(self.adapter_spec())
        first = self.command("note", "--kind", "hypothesis", "--text", "Noise explains the gap",
                             "--run", run_id)
        correction = self.command(
            "note", "--kind", "hypothesis", "--text", "Noise alone cannot explain the gap",
            "--run", run_id, "--supersedes", first["id"],
        )
        notes = self.command("status")["notes"]
        self.assertEqual(notes, [{**first, "superseded_by": correction["id"]},
                                 {**correction, "superseded_by": None}])
        rejected = self.command("note", "--kind", "hypothesis", "--text", "Obsolete branch",
                                "--supersedes", first["id"], code=2)
        self.assertIn("already superseded", rejected)
        self.assertEqual(self.command("status")["notes"], notes)

    def test_relocated_project_has_current_evidence_paths(self):
        run_id = self.prepare(self.adapter_spec())
        report = self.command("run", run_id)
        self.command("note", "--kind", "decision", "--text", "Probe clock drift next", "--run", run_id)
        self.command("note", "--kind", "hypothesis", "--text", "Noise explains the gap")
        destination = self.root / "relocated"
        self.project.rename(destination)
        self.project = destination

        status = self.command("status", "--run", run_id, "--query", "CLOCK")
        self.assertEqual(status["runs"][0]["run_id"], run_id)
        self.assertEqual([note["text"] for note in status["notes"]], ["Probe clock drift next"])
        verified = self.command("verify", run_id)
        self.assertTrue(verified["integrity"] and verified["settled"])
        self.assertTrue(Path(verified["plan_file"]).is_file())
        self.assertTrue((Path(verified["attempts"][0]["directory"]) / "result.json").is_file())
        self.assertFalse(Path(report["directory"]).exists())


if __name__ == "__main__":
    unittest.main()
