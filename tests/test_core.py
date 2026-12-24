import argparse
import importlib.util
import json
import runpy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from robotics_harness import core, product


class CoreTest(unittest.TestCase):
    def test_recorded_contact_and_negative_controls(self):
        product.export_core_lab(self.path)
        lab = self.path / "examples/intrinsic-core"
        free, pad = lab / "free.json", lab / "pad.json"
        result, code = self.check("--contact-pair", str(free), str(pad))
        self.assertEqual(code, 0)
        self.assertAlmostEqual(result["contact"]["depth_difference_mm"], .94, places=2)
        self.assertEqual(result["task_outcome"], "unverified")
        self.assertFalse(result["motion_authorized"])
        for other in ((free, free), (pad, free)):
            self.assertEqual(self.check("--contact-pair", *map(str, other))[1], 1)
        rows = json.loads(pad.read_text())
        for row in rows:
            row[6] = -3.56
        rows[-1][6] = 80
        pad.write_text(json.dumps(rows))
        self.assertEqual(self.check("--contact-pair", str(free), str(pad))[1], 1)
        for row in rows:
            row[6] = -2
            row[3] += .001
        pad.write_text(json.dumps(rows))
        self.assertEqual(self.check("--contact-pair", str(free), str(pad))[1], 1)
        rows[1][0] = rows[0][0]
        pad.write_text(json.dumps(rows))
        self.assertEqual(self.check("--contact-pair", str(free), str(pad))[1], 2)

    def test_registered_action_is_not_enough(self):
        product.export_core_lab(self.path)
        probe = self.path / "examples/intrinsic-core/controller_probe.py"
        assess = runpy.run_path(str(probe))["assess"]
        slots = {"arm": [1, 2], "ft_sensor": [3]}
        parts = {"arm": [1], "ft_sensor": [3]}
        report = assess(slots, parts, list(parts))
        self.assertEqual(report["missing_features"]["arm"], [2])
        self.assertFalse(report["interfaces_match"])
        self.assertFalse(assess(slots, slots, ["ft_sensor"])["interfaces_match"])
        self.assertTrue(assess(slots, slots, list(parts))["interfaces_match"])

    def test_contact_controls_require_both_outcomes(self):
        product.export_core_lab(self.path)
        probe = self.path / "examples/intrinsic-core/contact_probe.py"
        check = runpy.run_path(str(probe))["check"]
        positions = dict(socket_aligned=[1.8, .6, .4], socket_offset=[1.8, -.6, .4],
                         pin_aligned=[1.8, .6, .42], pin_offset=[1.84, -.6, .45])
        self.assertTrue(check(positions))
        for key in positions:
            self.assertFalse(check({k: v for k, v in positions.items() if k != key}))
        for z in (.42, .49, float("nan")):
            self.assertFalse(check(dict(positions, pin_offset=[1.84, -.6, z])))
        self.assertFalse(check(dict(positions, pin_aligned=[1.8, .6, .45])))
        self.assertFalse(check(dict(positions, pin_offset=[1.8, -.6, .45])))

    def test_starter_kit_never_overwrites(self):
        result = product.export_core_lab(self.path)
        self.assertFalse(result["deployed"])
        self.assertTrue(Path(result["guide"]).is_file())
        lab = self.path / "examples/intrinsic-core"
        self.assertEqual(core.solutions(lab / "world_sim.bazel"), {"lab_world_sim": "sim"})
        with self.assertRaises(FileExistsError):
            product.export_core_lab(self.path)

    def test_contracts_compare_slots_and_types_not_only_names(self):
        process = {"signatures": {"move": [{"slots": {"robot": "handle"}, "parameter_type": "Move"}]}}
        self.assertEqual(len(core.compare_contracts(process, {})), 1)
        bad = {"move": {"slots": [], "parameter_type": "Other"}}
        self.assertEqual(len(core.compare_contracts(process, bad)), 2)
        matching = {"move": {"slots": ["robot"], "parameter_type": "Move"}}
        self.assertEqual(core.compare_contracts(process, matching), [])

    def test_wrist_observations(self):
        rows = [{"phase": phase, "monotonic_ns": i * 250_000_000,
                 "measured_rad": [0] * 5 + [0.92 if phase == "turn" else 1]}
                for i, phase in enumerate(["baseline"] * 2 + ["turn"] * 3 + ["return"] * 3)]
        for row in rows:
            row["icon_ns"] = row["monotonic_ns"]
            row["world_rad"] = row["measured_rad"].copy()
        self.assertTrue(core.check_wrist(rows)["matched"])
        stale = json.loads(json.dumps(rows))
        stale[2]["icon_ns"] = stale[1]["icon_ns"]
        with self.assertRaises(ValueError):
            core.check_wrist(stale)
        divergent = json.loads(json.dumps(rows))
        divergent[3]["world_rad"][5] = 1
        self.assertFalse(core.check_wrist(divergent)["matched"])
        for index, joint, value in [(2, 5, 1), (3, 5, 1.08), (4, 2, 0.1), (7, 5, 0.92)]:
            bad = json.loads(json.dumps(rows))
            bad[index]["measured_rad"][joint] = value
            bad[index]["world_rad"][joint] = value
            self.assertFalse(core.check_wrist(bad)["matched"])
        with self.assertRaises(ValueError):
            core.check_wrist(rows[:-1])
        rows[1]["monotonic_ns"] = 0
        with self.assertRaises(ValueError):
            core.check_wrist(rows)

    @unittest.skipUnless(importlib.util.find_spec("google"), "optional protobuf")
    def test_static_process_inventory(self):
        try:
            import google.protobuf
        except ImportError:
            self.skipTest("optional protobuf")
        from robotics_harness.core_process import tree_type
        tree = tree_type()()
        children = tree.f2.f1.f1
        call = children.add().f3.f3
        call.f1 = "example.move"
        call.f3.f1 = "type.googleapis.com/example.MoveParams"
        slot = call.f5.add()
        slot.f1 = "robot"
        slot.f2.f1 = "PRIVATE"
        call.f4.add()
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
        self.assertNotIn("call_sites", report["process"])
        mapped, _ = self.check("--process", str(self.path), "--paths")
        sites = mapped["process"]["call_sites"]
        self.assertEqual([s["skill"] for s in sites], ["example.move", "example.recover"])
        self.assertIn("/sequence/Children.1[1]/retry/Retry.5/", sites[1]["path"])
        self.assertEqual(report["process"]["signatures"]["example.move"], [
            {"count": 1, "slots": {"robot": "handle"}, "parameter_type": "example.MoveParams",
             "has_assignments": True}])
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
        resource = {"metadata": {"name": "simulator"}, "status": {"containerStatuses": [{
            "restartCount": 1, "name": "sim", "lastState": {"terminated": {
                "reason": "OOMKilled", "message": "PRIVATE"}}}]}}
        query.side_effect = [config, {"items": [pod]}, {"items": [resource]}, {"skills": []}]
        result, code = self.check("--live", "lab", "--require", "move")
        self.assertEqual(code, 1)
        self.assertIn("executive: sleep_flag", result["issues"])
        self.assertIn("gzserver: missing", result["issues"])
        self.assertIn("empty skill registry", result["issues"])
        self.assertTrue(result["warnings"])
        self.assertEqual(result["inventory"]["resource_restarts"][0]["reason"], "OOMKilled")
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertEqual(result["missing_skills"], ["move"])

    @patch.object(core, "query")
    def test_remote_cluster_rejected_before_contact(self, query):
        query.return_value = {"contexts": [{"name": "lab", "context": {"cluster": "test"}}],
                              "clusters": [{"name": "test", "cluster": {"server": "https://remote"}}]}
        self.assertEqual(self.check("--live", "lab")[1], 2)
        self.assertEqual(query.call_count, 1)
