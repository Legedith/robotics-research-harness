import argparse
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from robotics_harness import core


class CoreTest(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("google"), "optional protobuf")
    def test_static_process_inventory(self):
        try:
            import google.protobuf
        except ImportError:
            self.skipTest("optional protobuf")
        from robotics_harness.core_process import tree_type
        tree = tree_type()()
        children = tree.f2.f1.f1
        children.add().f3.f3.f1 = "example.move"
        children.add().f9.f5.f3.f3.f1 = "example.recover"
        for _ in range(2):
            children.add().f3.f5.f1.f1 = 'import nonexistent\nfrom demo import tool\nraise RuntimeError("PRIVATE")'
        children.add().f3.f5.f1.f1 = "not valid python!"
        self.path.write_bytes(tree.SerializeToString())
        snapshot = self.path.with_name("snapshot.json")
        snapshot.write_text(json.dumps({"inventory": {
            "services": {"executive": "ready", "gzserver": "ready"}, "skills": ["example.move"]}}))
        report, code = self.check("--process", str(self.path), "--snapshot", str(snapshot))
        self.assertEqual(code, 1)
        self.assertEqual(report["missing_skills"], ["example.recover"])
        self.assertEqual(report["process"]["opaque_code_tasks"], 3)
        self.assertEqual(report["process"]["python"], {
            "body_count": 3, "unique_bodies": 2, "unparsed_unique_bodies": 1,
            "static_imports": ["demo", "nonexistent"]})
        self.assertNotIn("PRIVATE", json.dumps(report))
        self.path.write_bytes(b"")
        self.assertEqual(self.check("--process", str(self.path))[1], 2)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "BUILD"
        self.parser = argparse.ArgumentParser()
        core.options(self.parser)

    def check(self, *args):
        return core.dispatch(self.parser.parse_args(list(args)))

    def test_declarations_never_execute_and_unknown_is_not_sim(self):
        self.path.write_text('raise RuntimeError()\n'
                             'intrinsic_solution(name="lab", default_operation_mode="sim")\n'
                             'intrinsic_solution(name="other", default_operation_mode=MODE)\n')
        with patch.object(core, "query") as query:
            for name, code in (("lab", 0), ("other", 1), ("absent", 1)):
                result, actual = self.check("--build", str(self.path), "--target", name)
                self.assertEqual(actual, code)
                self.assertFalse(result["motion_authorized"])
            query.assert_not_called()

    def test_replay_ignores_previous_verdict(self):
        snap = {"services": {"executive": "ready", "gzserver": "ready"}, "skills": ["move"]}
        self.path.write_text(json.dumps({"inventory": snap, "task_outcome": "success"}))
        for skill, code in (("move", 0), ("move_robot", 1)):
            result, actual = self.check("--snapshot", str(self.path), "--require", skill)
            self.assertEqual(actual, code)
            self.assertEqual(result["task_outcome"], "unverified")
            self.assertEqual(result["source"], "replay")

    def test_corrupt_snapshot(self):
        for data in ("{", "{}", '{"inventory":{"services":[],"skills":[]}}'):
            self.path.write_text(data)
            self.assertEqual(self.check("--snapshot", str(self.path))[1], 2)

    @patch.object(core, "query")
    def test_live_sleep_overrides_ready(self, query):
        config = {"contexts": [{"name": "lab", "context": {"cluster": "test"}}],
                  "clusters": [{"name": "test", "cluster": {"server": "https://localhost:6443"}}]}
        pod = {"metadata": {"name": "executive-123"},
               "spec": {"containers": [{"args": ["--sleep"], "env": ["PRIVATE"]}]},
               "status": {"conditions": [{"type": "Ready", "status": "True"}]}}
        query.side_effect = [config, {"items": [pod]}, {"skills": []}]
        result, code = self.check("--live", "lab", "--require", "move")
        self.assertEqual(code, 1)
        self.assertIn("executive: sleep_flag", result["issues"])
        self.assertIn("gzserver: missing", result["issues"])
        self.assertIn("empty skill registry", result["issues"])
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertEqual(result["missing_skills"], ["move"])

    @patch.object(core, "query")
    def test_remote_cluster_rejected_before_contact(self, query):
        query.return_value = {"contexts": [{"name": "lab", "context": {"cluster": "test"}}],
                              "clusters": [{"name": "test", "cluster": {"server": "https://remote"}}]}
        self.assertEqual(self.check("--live", "lab")[1], 2)
        self.assertEqual(query.call_count, 1)
