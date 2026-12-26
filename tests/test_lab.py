"""Offline integration: real CLI parsing, export, evidence records and recovery journal."""
import argparse
import ast
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from robotics_harness import core, core_target as target, lab
from robotics_harness.records import HarnessError


def trace(excursion=.08):
    result = []
    for i, phase in enumerate(["baseline"] * 2 + ["turn"] * 3 + ["return"] * 3):
        joints = [-1.45, -1.18, -2.15, -1.35, 1.57, -.5 + (excursion if phase == "turn" else 0)]
        result.append(dict(phase=phase, icon_ns=100+i, monotonic_ns=i*250_000_000,
                           measured_rad=joints, world_rad=joints))
    return result


class LabTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "work"
        self.base = self.root / ".harness/core"
        self.parser = argparse.ArgumentParser()
        commands = self.parser.add_subparsers(dest="command")
        lab.register(commands)
        core.register(commands)
        self.host = {"vm_missing": [], "available_gib": 12, "disk_gib": 140,
                     "local_tools": {"inctl": False, "kubectl": True}}
        self.enterContext(patch.object(lab, "host_info", return_value=self.host))
        self.vm = self.enterContext(patch.object(lab.core_vm, "ensure_vm", return_value=["ssh", "guest"]))
        self.enterContext(patch.object(lab, "run_python", side_effect=self.transport))
        self.calls = []
        self.steps = []
        self.pause = None
        self.uid = "pod-1"
        self.unready = 0
        self.pressed = 0
        self.live = ["--backend", "existing", "--dedicated-sim"]
        self.moving = True

    def transport(self, prefix, source, args, log, timeout=0):
        if args:
            self.assertEqual(args, ["--live", "default"])
            if self.unready:
                self.unready -= 1
                return {"issues": ["executive not ready"]}
            return {"inventory": {"skills": ["ai.intrinsic.move_robot"]}}
        request = ast.literal_eval(source.splitlines()[0].split(" = ", 1)[1])
        action = request["action"]
        self.calls.append(action)
        if action == "inspect":
            return dict(machine="one", os="ubuntu", arch="x86_64", version="26.04",
                        managed=False, cluster=False, kubectl=False, inctl=False, free_gib=80)
        if action == "verify":
            return dict(cluster="lab", pods={"ur": {"image": "sim", "uid": self.uid}})
        if action == "install":
            self.assertIn("dependencies()", request["files"]["provision.sh"])
            return {}
        if action == "provision":
            self.steps.append(request["stage"])
            if self.pause == request["stage"]:
                raise HarnessError("out of space")
            return {}
        if action == "ack":
            return {"released": True}
        self.assertEqual(action, "sample")
        if request.get("controller"):
            return {"rows": [{"advancing": self.moving, "actions": {}}]}
        if not request["exercise"]:
            return {"rows": trace()[:2]}
        self.pressed += 1
        if self.pause == "turn":
            raise KeyboardInterrupt
        if request.get("fixture"):
            p = dict(pin_offset=[0, 0, .04], pin_aligned=[0, 0, .01])
            return {"rows": [dict(cleanup=self.pause != "cleanup", positions_m=[p] * 3, geometry_matched=True)]}
        return {"rows": trace(.045 if "EXCURSION_RAD = 0.045" in request["source"] else .08)}

    def cli(self, op, *options, code=0):
        args = self.parser.parse_args(["lab", op, "--project", str(self.root), *options])
        state, actual = lab.dispatch(args)
        self.assertEqual(actual, code, state.get("issues"))
        return state

    def test_agent_can_work_offline_without_touching_target(self):
        self.host.update(available_gib=5, disk_gib=20)
        self.assertEqual(self.cli("doctor", code=1)["backend"], "offline")
        self.assertFalse(self.root.exists())
        state = self.cli("setup", code=1)
        self.assertEqual(state["status"], "offline")
        self.assertNotIn("radians", state)
        self.assertTrue(state["contact"]["contrast_matched"])
        self.assertIn("offline", Path(state["report"]).read_text())
        self.assertFalse(self.cli("status")["motion_verified"])
        self.assertEqual(self.cli("replay")["status"], "offline")
        authored = self.cli("author", "--radians", ".045")
        task = Path(authored["task_directory"])
        report = Path(authored["report"]).read_text()
        self.assertIn("0.045 rad", report)
        self.assertIn(str(task), report)
        self.assertNotIn("Contact comparison", report)
        self.assertIn("EXCURSION_RAD = 0.045", (task / "joint_probe.py").read_text())
        self.assertTrue((task / "BUILD").exists())
        lesson = self.cli("learn")
        self.assertEqual((lesson["baseline"]["errors"], lesson["regression"]["errors"]), (3, 0))
        self.assertTrue(Path(lesson["report"]).exists())
        self.assertEqual(self.calls, [])
        self.vm.assert_not_called()

    def test_read_only_inspection_does_not_bind_or_invoke_sdk(self):
        for flags in (["--backend", "existing"], ["--ssh", "sim", "--check-only", "--dedicated-sim"]):
            self.assertEqual(self.cli("setup", *flags)["status"], "inspected")
        self.assertFalse((self.base / "binding.json").exists())
        self.assertEqual(self.calls, ["inspect", "inspect"])
        self.assertEqual(self.cli("fixture", "--backend", "existing", code=1)["status"], "blocked")
        self.assertEqual(self.calls, ["inspect", "inspect"])

    def test_repeated_setup_rechecks_without_replaying_motion(self):
        first = self.cli("setup", *self.live)
        self.assertTrue(first["motion_verified"])
        self.assertEqual(self.calls[-1], "ack")
        repeat = self.cli("setup", *self.live)
        self.assertEqual(repeat["prior_run"], first["run"])
        self.assertFalse(repeat["motion_verified"])
        self.assertEqual(self.pressed, 1)
        trial = self.cli("task", *self.live, "--radians", ".045")
        self.assertAlmostEqual(trial["metrics"]["wrist_delta_rad"], .045)
        replay = ["core", "--wrist-trace", str(self.base / trial["run"] / "wrist.jsonl")]
        self.assertEqual(core.dispatch(self.parser.parse_args(replay))[1], 1)
        self.assertEqual(core.dispatch(self.parser.parse_args(replay + ["--radians", ".045"]))[1], 0)
        self.uid = "replacement"
        self.assertTrue(self.cli("setup", *self.live)["motion_verified"])
        self.assertEqual(self.pressed, 3)
        self.cli("setup", "--backend", "vm", code=1)
        self.vm.assert_not_called()

    def test_manual_recovery_requires_exact_owner_and_no_motion(self):
        self.pause = "turn"
        first = self.cli("setup", *self.live, code=1)
        self.assertEqual(first["status"], "interrupted")
        self.assertEqual(first["pending_run"], first["run"])
        self.assertEqual(self.cli("status")["status"], "interrupted")
        self.pause = None
        self.cli("setup", *self.live, code=1)
        self.cli("recover", *self.live, "--run", "not-the-one", code=1)
        self.assertNotIn("ack", self.calls)
        self.assertEqual(self.cli("recover", *self.live, "--run", first["run"])["status"], "recovered")
        self.assertEqual(self.calls[-1], "ack")
        self.assertEqual(self.pressed, 1)
        self.assertTrue(self.cli("setup", *self.live)["motion_verified"])

    def test_fixture_cannot_hide_unconfirmed_cleanup(self):
        good = self.cli("fixture", *self.live)
        self.assertTrue(good["geometry_verified"])
        self.assertFalse(good["motion_verified"])
        self.assertAlmostEqual(good["height_difference_mm"], 30)
        self.pause = "cleanup"
        self.assertIn("pending_run", self.cli("fixture", *self.live, code=1))

    def test_stale_clock_blocks_motion(self):
        self.moving = False
        self.assertEqual(self.cli("setup", *self.live, code=1)["status"], "blocked")
        self.assertEqual(self.pressed, 0)

    def test_managed_resume_and_service_warmup(self):
        self.pause = "build"
        self.assertEqual(self.cli("setup", code=1)["status"], "blocked")
        self.assertEqual(self.steps, list(lab.PROVISION[:-1]))
        self.pause = None
        self.unready = 1
        with patch.object(lab.time, "sleep") as sleep:
            result = self.cli("setup")
        self.assertEqual(self.steps, ["dependencies", "runtime", "sources", "build", "build", "deploy"])
        sleep.assert_called_once_with(5)
        self.assertEqual(result["backend"], "vm")
        self.assertIn("readiness-1", result["evidence"])
        self.assertEqual(self.pressed, 1)
        with patch.object(lab.core_vm, "stop_vm") as stop:
            self.assertEqual(self.cli("stop")["status"], "stopped")
            stop.assert_called_once_with(self.base.resolve() / "vm")

    def test_bad_options_before_side_effects(self):
        for args in (("setup", "--context", "not trusted"), ("setup", "--radians", "nan"),
                     ("stop", "--check-only"), ("stop", "--ssh", "remote"), ("recover", "--run", "foo")):
            with self.assertRaises(HarnessError):
                self.cli(*args)
        self.assertFalse(self.root.exists())
        self.cli("setup", "--backend", "native", code=1)
        self.cli("setup", "--ssh=-bad", code=1)
        self.assertFalse(self.calls)
        self.vm.assert_not_called()


class TargetTest(unittest.TestCase):
    def test_expected_stub_must_be_primary_and_running(self):
        items = []
        for name, marker in target.RESOURCES.items():
            image = "localhost:17127/ai.intrinsic." + marker + "@sha256:" + "a" * 64
            primary = name.removesuffix("-0")
            items.append(dict(metadata=dict(name=name, uid=name),
                              spec=dict(containers=[dict(name=primary, image=image)]),
                              status=dict(conditions=[dict(type="Ready", status="True")],
                                          containerStatuses=[dict(name=primary, imageID=image, ready=True)])))
        self.assertEqual(len(target.check_resources(items)), 4)
        items[0]["spec"]["containers"][0]["name"] = "sidecar"
        with self.assertRaisesRegex(ValueError, "Unverified"):
            target.check_resources(items)

    def test_managed_guest_without_network_block_refused_before_deploy(self):
        with patch.object(target, "identity", return_value="test"), patch.object(target, "command", return_value="[]"):
            with self.assertRaisesRegex(ValueError, "VM block"):
                target.dispatch(dict(vm=True, action="provision", stage="deploy", machine="test"))

    def test_remote_pending_blocks_repeat_and_other_projects(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(target, "HOME", root))
        self.enterContext(patch.object(target, "LAB", root / "lab"))
        sdk = self.enterContext(patch.object(target, "sdk", side_effect=TimeoutError))
        runtime = {"cluster": "test"}
        request = dict(owner="first", run="id", machine="guest", context="default",
                       action="sample", exercise=True, source="")
        with self.assertRaises(TimeoutError):
            target.guarded_sample(request, runtime, root)
        with self.assertRaisesRegex(ValueError, "repeat"):
            target.guarded_sample(request, runtime, root)
        with self.assertRaisesRegex(ValueError, "another run"):
            target.guarded_sample(dict(request, owner="second"), runtime, root)
        sdk.assert_called_once()
        target.guarded_sample(dict(request, action="ack"), runtime, root)
        self.assertFalse((root / ".robotics-core-actions/pending.json").exists())
