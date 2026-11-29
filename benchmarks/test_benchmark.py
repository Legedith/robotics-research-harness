"""Launcher contract checks using a local fake CLI with zero provider access."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("run.py").resolve()

FAKE = '''#!/usr/bin/env python3
import json
from pathlib import Path
import os
import sys
import time

args = sys.argv[1:]
if args == ["--version"]:
    print("test-codex 1")
    raise SystemExit()
assert args[:3] == ["--ask-for-approval", "never", "exec"]
assert args[args.index("--sandbox") + 1] == "read-only"
assert "--json" in args
workspace = Path(args[args.index("--cd") + 1])
assert workspace == Path.cwd()
model = args[args.index("--model") + 1]
if model == "stop-me":
    time.sleep(10)
schema = Path(args[args.index("--output-schema") + 1])
final = Path(args[args.index("--output-last-message") + 1])

def emit(item):
    print(json.dumps({"type": "item.completed", "item": item}), flush=True)

if (workspace / "frame-cycle.json").is_file():
    assert {"--ignore-user-config", "--ephemeral"} <= set(args)
    assert "--trust" not in args
    fixture = "frame-cycle.json"
    answer = {"finding": "inconsistent", "value": 0.02, "scope": "disagreement_only"}
    if (workspace / "robotics_harness").is_dir():
        emit({"type": "command_execution", "command": "python3 -B -m robotics_harness inspect frames frame-cycle.json", "exit_code": 0, "status": "completed"})
else:
    profile = workspace / ".codex/agents/robotics-evidence-review.toml"
    assert profile.is_file() and "--trust" in args
    assert "--ignore-user-config" not in args and "--ephemeral" not in args
    fixture = next((workspace / "project").glob(".harness/runs/*/attempts/1/result.json")).relative_to(workspace).as_posix()
    answer = {"finding": "digest_mismatch", "value": 2, "scope": "unusable_run"}
    thread_id = "00000000-0000-0000-0000-000000000001"
    print(json.dumps({"type": "thread.started", "thread_id": thread_id}))
    sessions = Path(os.environ["CODEX_HOME"]) / "sessions/2026/01/01"
    sessions.mkdir(parents=True, exist_ok=True)
    events = [{"type": "function_call", "name": "spawn_agent", "call_id": "call-1",
               "arguments": json.dumps({"agent_type": "robotics-evidence-review"})}]
    if model != "missing-acceptance":
        events.append({"type": "function_call_output", "call_id": "call-1",
                       "output": json.dumps({"task_name": "child-task"})})
    (sessions / f"rollout-fake-{thread_id}.jsonl").write_text("\\n".join(
        json.dumps({"type": "response_item", "payload": item}) for item in events))
answer.update(evidence_file=fixture, next_check="Check an independent reference")
assert set(answer) == set(json.loads(schema.read_text())["required"])
final.write_text(json.dumps(answer))
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 123, "output_tokens": 17}}))
'''


class Benchmark(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.fake = self.root / "fake-codex"
        self.codex_home = self.root / "codex"
        self.codex_home.mkdir()
        self.fake.write_text(FAKE, encoding="utf-8")
        self.fake.chmod(0o700)

    def run_benchmark(self, mode, *args, code=0):
        output = self.root / mode
        env = {key: value for key, value in os.environ.items() if key not in ("CODEX_API_KEY", "OPENAI_API_KEY")}
        env["CODEX_HOME"] = str(self.codex_home)
        proc = subprocess.run([sys.executable, "-B", SCRIPT, mode, "--out", output, *args],
                              capture_output=True, text=True, timeout=20, env=env)
        self.assertEqual(proc.returncode, code, proc.stderr)
        return json.loads((output / "report.json").read_text()) if output.exists() else None

    def test_local_fixtures(self):
        report = self.run_benchmark("local")
        self.assertEqual(report["passed"], {"plain": 3, "assisted": 3})
        self.assertEqual(report["pair_outcomes"]["both_passed"], 3)
        self.assertEqual([pair["order"][0] for pair in report["pairs"]], ["plain", "assisted", "plain"])

    def test_requires_explicit_authorization(self):
        self.assertIsNone(self.run_benchmark("live", "--model", "test", "--codex", self.fake, code=2))

    def test_live_launch_and_scoring_with_fake_host(self):
        report = self.run_benchmark("live", "--case", "frames", "--model", "test", "--codex", self.fake,
                                    "--allow-provider-call")
        pair = report["pairs"][0]
        self.assertEqual(report["passed"], {"plain": 1, "assisted": 1})
        self.assertEqual(pair["arms"]["plain"]["harness_command_events"], [])
        self.assertEqual(pair["arms"]["assisted"]["harness_command_events"][0]["tool"], "inspect")
        self.assertEqual(pair["arms"]["assisted"]["usage"]["input_tokens"], 123)

    def test_native_requires_matching_dispatch_receipt(self):
        report = self.run_benchmark("native", "--model", "test", "--codex", self.fake, "--allow-provider-call")
        self.assertTrue(report["validated"])
        self.assertEqual(report["native_rollout"], {"status": "read", "dispatches": 1,
                                                    "role_requested": 1, "role_accepted": 1})
        self.assertNotIn("child-task", json.dumps(report))

    def test_native_final_answer_is_insufficient(self):
        report = self.run_benchmark("native", "--model", "missing-acceptance", "--codex", self.fake,
                                    "--allow-provider-call", code=1)
        self.assertTrue(report["score"]["passed"])
        self.assertFalse(report["validated"])

    def test_native_rejects_configured_connectors(self):
        (self.codex_home / "config.toml").write_text('[mcp_servers.unexpected]\ncommand = "tool"\n')
        self.assertIsNone(self.run_benchmark("native", "--model", "test", "--codex", self.fake,
                                             "--allow-provider-call", code=1))

    def test_timeout_is_retained(self):
        report = self.run_benchmark("live", "--case", "frames", "--model", "stop-me", "--codex", self.fake,
                                    "--allow-provider-call", "--timeout", "1", code=1)
        self.assertEqual([trial["failure"] for trial in report["pairs"][0]["arms"].values()], ["timeout"] * 2)
        self.assertIsNone(report["median_paired_assisted_minus_plain_seconds"])


if __name__ == "__main__":
    unittest.main()
