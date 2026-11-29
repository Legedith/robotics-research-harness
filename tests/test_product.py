"""Exercise the installable workflow, evidence tools and protocol boundary."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


ROOT = Path(__file__).resolve().parents[1]
CLI = [sys.executable, "-B", "-m", "robotics_harness"]


class ProductTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.project = self.root / "project"

    def command(self, *args, code=0):
        completed = subprocess.run([*CLI, *map(str, args)], cwd=ROOT, text=True,
                                   capture_output=True, timeout=20)
        self.assertEqual(completed.returncode, code, completed.stderr or completed.stdout)
        return json.loads(completed.stdout) if completed.stdout else completed.stderr

    def initialize(self):
        self.command("init", self.project, "--task", "private task for the protocol test",
                     "--success", "review expected observations")

    def test_setup_preview_conflict_and_reapply(self):
        preview = self.command("setup", self.root)
        self.assertTrue(all(item["status"] == "create" for item in preview["files"]))
        self.assertEqual(len(preview["files"]), 6)
        self.assertEqual(list(self.root.iterdir()), [])
        installed = self.command("setup", self.root, "--apply")
        self.assertTrue(all(item["status"] == "created" for item in installed["files"]))
        verified = self.command("setup", self.root, "--apply")
        self.assertTrue(all(item["status"] == "unchanged" for item in verified["files"]))

        custom = self.root / preview["files"][0]["path"]
        custom.write_text("workspace's custom instructions", encoding="utf-8")
        missing = self.root / preview["files"][1]["path"]
        missing.unlink()
        self.assertIn("setup conflict", self.command("setup", self.root, "--apply", code=2))
        self.assertEqual(custom.read_text(), "workspace's custom instructions")
        self.assertFalse(missing.exists())

    def test_setup_rejects_symlinked_workspace_paths(self):
        other = self.root / "unrelated"
        other.mkdir()
        (self.root / ".agents").symlink_to(other, target_is_directory=True)
        error = self.command("setup", self.root, "--apply", code=2)
        self.assertIn("symlink", error)
        self.assertEqual(list(other.iterdir()), [])

    def test_claude_setup_installs_native_skill_and_shared_roles(self):
        preview = self.command("setup", self.root, "--client", "claude")
        self.assertEqual(len(preview["files"]), 6)
        self.assertEqual(list(self.root.iterdir()), [])
        self.command("setup", self.root, "--client", "claude", "--apply")
        skill = self.root / ".claude/skills/robotics-harness/SKILL.md"
        self.assertIn("name: robotics-harness", skill.read_text())
        for profile in self.command("team", "profiles"):
            agent = self.root / ".claude/agents" / f"{profile['name']}.md"
            frontmatter, instructions = agent.read_text().split("---\n")[1:]
            self.assertIn(f"name: {profile['name']}\n", frontmatter)
            self.assertIn("model: inherit", frontmatter)
            self.assertIn(profile["developer_instructions"].strip(), instructions)
        self.assertFalse((self.root / ".codex").exists())
        repeated = self.command("setup", self.root, "--client", "claude", "--apply")
        self.assertTrue(all(item["status"] == "unchanged" for item in repeated["files"]))

    def test_preview_detects_non_directory_ancestor(self):
        (self.root / ".agents").write_text("pre-existing plain file", encoding="utf-8")
        plan = self.command("setup", self.root)
        self.assertEqual(plan["files"][0]["status"], "conflict")
        self.assertIn(".agents", plan["files"][0]["reason"])

    def test_demo_reuses_run_and_writes_fresh_reports(self):
        first = self.command("demo", self.project, "--case", "contact")
        second = self.command("demo", self.project, "--case", "contact")
        self.assertEqual(first["run_id"], second["run_id"])
        self.assertTrue(first["verification"]["integrity"])
        self.assertEqual(len(second["verification"]["attempts"]), 1)
        reports = list(self.project.glob("evidence*.html"))
        self.assertEqual(len(reports), 2)
        self.assertTrue(all("Evidence console" in path.read_text() for path in reports))

    def test_study_resume_conservative_verdict_and_tamper(self):
        self.initialize()
        protocol = ROOT / "examples/mobile/study.json"
        prepared = self.command("study", "prepare", self.project, protocol)
        study_id = prepared["study_id"]
        duplicate = self.command("study", "prepare", self.project, protocol)
        self.assertTrue(duplicate["reused"])
        self.assertEqual(study_id, duplicate["study_id"])
        first = self.command("study", "run", self.project, study_id, "--max-runs", 2)
        self.assertEqual(first["new_attempts"], 2)
        pending = self.command("study", "evaluate", self.project, study_id, code=1)
        self.assertEqual((pending["assessment"], pending["matched_pairs"]), ("inconclusive", 1))
        resumed = self.command("study", "run", self.project, study_id, "--max-runs", 6)
        self.assertEqual(resumed["new_attempts"], 6)
        complete = self.command("study", "evaluate", self.project, study_id)
        self.assertEqual((complete["assessment"], complete["matched_pairs"]), ("met", 4))
        self.assertTrue(complete["comparable_runtime"])
        candidate = complete["pairs"][0]["runs"]["candidate"]
        directory = self.project / ".harness" / "runs" / candidate["run_id"] / "attempts" / "1"
        (directory / "result.json").write_text('{"metrics": {"failed_checks": 0, "worst_holdout_rmse_m": 0}}')
        altered = self.command("study", "evaluate", self.project, study_id, code=1)
        self.assertEqual((altered["assessment"], altered["matched_pairs"]), ("inconclusive", 3))
        self.assertTrue(altered["excluded"])

    def test_diagnostics_distinguish_missing_coverage_and_inconsistent_data(self):
        frame_file = ROOT / "examples/diagnostics/frame-cycle.json"
        original = self.command("inspect", "frames", frame_file)
        check, = original["checks"]
        self.assertAlmostEqual(check["translation_residual_m"], 0.02)
        self.assertAlmostEqual(check["rotation_residual_deg"], 0)
        self.assertEqual(original["assessment"], "inconsistent")
        tree = json.loads(frame_file.read_text())
        tree["transforms"].pop()
        simple = self.root / "tree.json"
        simple.write_text(json.dumps(tree))
        self.assertEqual(self.command("inspect", "frames", simple)["assessment"], "unmeasured")

        trace_file = ROOT / "examples/diagnostics/stall.csv"
        result = self.command("inspect", "trace", trace_file, "--value", "travel_m", "--command", "command_m_s",
                              "--max-span", 0.002)
        self.assertEqual((result["duplicate_times"], result["large_gaps"]), (1, 1))
        stall, = result["stall_candidates"]
        self.assertEqual((stall["start_s"], stall["end_s"]), (0.5, 2.0))
        self.assertIsNone(self.command("inspect", "trace", trace_file, "--value", "travel_m")["stall_candidates"])

        boundary = self.root / "decimal.csv"
        boundary.write_text("time_s,x,v\n0.1,2,1\n0.2,2,1\n0.3,2,1\n0.4,2,1\n", encoding="utf-8")
        closed = self.command("inspect", "trace", boundary, "--value", "x", "--command", "v",
                              "--window", 0.3, "--max-gap", 0.1, "--max-span", 0)
        self.assertEqual(closed["large_gaps"], 0)
        self.assertEqual(len(closed["stall_candidates"]), 1)

    def test_mcp_exposes_typed_project_bound_read_only_tools(self):
        self.initialize()
        self.command("note", self.project, "--kind", "decision", "--text", "private note for the protocol test")
        commands = [
            {"id": 0, "method": "tools/list"},
            {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                                                            "clientInfo": {"name": "test", "version": "1"}}},
            {"method": "notifications/initialized"},
            {"id": 2, "method": "tools/list"},
            {"id": 3, "method": "tools/call", "params": {"name": "project_status", "arguments": {"limit": 1}}},
            {"id": 4, "method": "tools/call", "params": {"name": "team_state"}},
            {"id": 5, "method": "tools/call", "params": {"name": "project_status", "arguments": {"project": "/tmp"}}},
            {"id": 6, "method": "tools/call", "params": {"name": "run"}},
        ]
        payload = "\n".join(json.dumps({"jsonrpc": "2.0", **command}) for command in commands) + "\n"
        process = subprocess.run([*CLI, "mcp", self.project], input=payload, cwd=ROOT,
                                 text=True, capture_output=True, timeout=10, check=True)
        self.assertNotIn("private", process.stdout)
        messages = {item["id"]: item for item in map(json.loads, process.stdout.splitlines())}
        self.assertEqual(messages[0]["error"]["code"], -32002)
        self.assertEqual(messages[1]["result"]["protocolVersion"], "2025-11-25")
        self.assertTrue(all(tool["annotations"]["readOnlyHint"] for tool in messages[2]["result"]["tools"]))
        self.assertEqual(messages[3]["result"]["structuredContent"]["note_count"], 1)
        self.assertEqual(messages[4]["result"]["structuredContent"]["total_tasks"], 0)
        self.assertTrue(messages[5]["result"]["isError"])
        self.assertIn("error", messages[6])
        self.assertFalse((self.project / ".harness" / "team.sqlite3").exists())


if __name__ == "__main__":
    unittest.main()
