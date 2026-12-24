"""Exercise budget enforcement and the Linux adapter sandbox."""

from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from robotics_harness.isolation import bubblewrap
from robotics_harness.records import HarnessError, read_json
from robotics_harness.runner import execute
from robotics_harness.store import Project, init_project


class ExecutionControlTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "project"
        init_project(self.path, "Inspect a controlled adapter", "Capture the expected metric")
        self.spec = {
            "schema": 1, "environment": "offline", "question": "Does the control work?",
            "hypothesis": "The expected metric is produced.", "comparison": "Use a fixed fixture.",
            "stop": "End when the fixture finishes.", "argv": ["{python}", "adapter.py"],
            "inputs": ["adapter.py"], "timeout_seconds": 2, "max_attempts": 1,
            "expect": {"metric": "score", "operator": "==", "threshold": 1},
        }

    def project_policy(self, **changes):
        import json
        intake = self.path / "project.json"
        intake.write_text(json.dumps({**read_json(intake), **changes}))

    def test_project_attempt_limit_covers_multiple_runs(self):
        self.project_policy(resources={"max_total_attempts": 1, "max_total_seconds": 10})
        (self.root / "adapter.py").write_text(
            "from pathlib import Path\nPath('result.json').write_text('{\"metrics\":{\"score\":1}}')\n"
        )
        with Project(self.path) as project:
            a = project.prepare_spec(self.spec, self.root)["run_id"]
            b = project.prepare_spec({**self.spec, "replicate": "second"}, self.root)["run_id"]
            self.assertEqual(execute(project, a)["verdict"], "met")
            self.assertEqual(project.status()["budget"]["remaining_attempts"], 0)
            with self.assertRaisesRegex(HarnessError, "attempt budget exhausted"):
                execute(project, b)
            self.assertEqual(project.attempts(b), [])

    def test_time_budget_rejects_timeout_before_starting(self):
        self.project_policy(resources={"max_total_seconds": 1})
        (self.root / "adapter.py").write_text("raise AssertionError('must not run')\n")
        with Project(self.path) as project:
            run = project.prepare_spec(self.spec, self.root)["run_id"]
            with self.assertRaisesRegex(HarnessError, "time budget"):
                execute(project, run)
            self.assertEqual(project.attempts(run), [])

    def test_missing_sandbox_does_not_fall_back(self):
        with patch("robotics_harness.isolation.shutil.which", return_value=None):
            with self.assertRaisesRegex(HarnessError, "requires Linux and bwrap"):
                bubblewrap([sys.executable], self.root)

    def test_sandbox_accepts_dedicated_python_installation_outside_usr(self):
        runtime = self.root.resolve() / "runtime"
        python = runtime / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.touch()
        work = self.root.resolve() / "work"
        work.mkdir()
        with (patch("robotics_harness.isolation.sys.platform", "linux"),
              patch("robotics_harness.isolation.sys.executable", str(python)),
              patch("robotics_harness.isolation.sys.prefix", str(runtime)),
              patch("robotics_harness.isolation.sys.base_prefix", str(runtime)),
              patch("robotics_harness.isolation.shutil.which", return_value="/usr/bin/bwrap")):
            command = bubblewrap([str(python), "adapter.py"], work)
            index = command.index(str(runtime))
            self.assertEqual(command[index - 1:index + 2], ["--ro-bind", str(runtime), str(runtime)])
            self.assertNotIn(str(self.root.resolve()), command)
            with self.assertRaisesRegex(HarnessError, "system binary or the harness Python"):
                bubblewrap([str(self.root / "unrelated")], work)

    @unittest.skipUnless(sys.platform == "linux" and shutil.which("bwrap"), "Bubblewrap unavailable")
    def test_sandbox_hides_host_project_and_uses_distinct_network_namespace(self):
        probe = subprocess.run(["bwrap", "--unshare-all", "--ro-bind", "/usr", "/usr",
                                "/usr/bin/true"], capture_output=True, timeout=10)
        if probe.returncode:
            # A merged-/usr host may need the ELF loader path for the probe.
            probe = subprocess.run(["bwrap", "--unshare-all", "--ro-bind", "/", "/",
                                    "/usr/bin/true"], capture_output=True, timeout=10)
            if probe.returncode:
                self.skipTest("Host disables Bubblewrap namespaces")
        self.project_policy(isolation="bubblewrap")
        sentinel = self.root / "host-only"
        sentinel.touch()
        network = str(Path("/proc/self/ns/net").readlink())
        (self.root / "adapter.py").write_text(
            "import json, os\nfrom pathlib import Path\n"
            f"assert not Path({str(sentinel)!r}).exists()\n"
            f"assert os.readlink('/proc/self/ns/net') != {network!r}\n"
            "assert Path.cwd() == Path('/work')\n"
            "Path('result.json').write_text(json.dumps({'metrics': {'score': 1}}))\n"
        )
        with Project(self.path) as project:
            run = project.prepare_spec(self.spec, self.root)["run_id"]
            report = execute(project, run)
            stderr = Path(report["directory"]) / "stderr.log"
            self.assertEqual(report["verdict"], "met",
                             f"{report!r}\n{stderr.read_text(errors='replace') if stderr.exists() else ''}")
            self.assertEqual(report["execution_context"]["isolation"], "bubblewrap")
