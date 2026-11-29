"""Verify the optional MuJoCo example and its independent reference fixture."""

import importlib.util
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


REPO = Path(__file__).resolve().parents[1]
EXAMPLE = REPO / "examples" / "dynamics"
SPEC = EXAMPLE / "experiment.json"


class DynamicsTests(unittest.TestCase):
    def invoke(self, *arguments, code=0):
        completed = subprocess.run(
            [sys.executable, "-B", *map(str, arguments)], cwd=REPO,
            capture_output=True, text=True, timeout=25, check=False,
        )
        self.assertEqual(completed.returncode, code, completed.stderr or completed.stdout)
        return completed.stdout

    def command(self, command, project, *arguments, code=0):
        return json.loads(self.invoke("-m", "robotics_harness", command, project, *arguments, code=code))

    def prepare(self, project, spec):
        self.command("init", project, "--task", "Distinguish flywheel fault hypotheses",
                     "--success", "Apply the registered simulation checks")
        return self.command("prepare", project, spec)["run_id"]

    def test_closed_form_generator_reproduces_frozen_readings(self):
        generated = self.invoke("-S", EXAMPLE / "make_traces.py")
        self.assertEqual(generated, (EXAMPLE / "encoder-traces.json").read_text(encoding="utf-8"))

    def test_missing_simulator_leaves_actionable_attempt_log(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = root / "fixture"
            fixture.mkdir()
            config = json.loads(SPEC.read_text(encoding="utf-8"))
            for name in config["inputs"]:
                shutil.copyfile(EXAMPLE / name, fixture / name)
            config["argv"].insert(1, "-S")  # Hide site packages even when MuJoCo is installed.
            spec = fixture / SPEC.name
            spec.write_text(json.dumps(config), encoding="utf-8")
            project = root / "project"
            run_id = self.prepare(project, spec)
            report = self.command("run", project, run_id, code=1)
            directory = Path(report["directory"])
            self.assertEqual(report["status"], "process_failed")
            self.assertIsNone(report["verdict"])
            self.assertFalse((directory / "result.json").exists())
            stderr = (directory / "stderr.log").read_text(encoding="utf-8")
            self.assertIn("MuJoCo is unavailable", stderr)
            self.assertIn("mujoco==3.3.7", stderr)

    @unittest.skipUnless(importlib.util.find_spec("mujoco"), "optional MuJoCo dependency is absent")
    def test_harness_matches_angle_series_and_diagnoses(self):
        with TemporaryDirectory() as temporary:
            project = Path(temporary) / "project"
            run_id = self.prepare(project, SPEC)
            report = self.command("run", project, run_id)
            self.assertEqual((report["environment"], report["status"], report["verdict"]),
                             ("simulation", "evaluated", "met"))
            self.assertEqual(report["metrics"]["failed_checks"], 0)
            directory = Path(report["directory"])
            self.assertIn("simulated flywheel diagnoses", (directory / "stdout.log").read_text(encoding="utf-8"))
            observations = json.loads((directory / "result.json").read_text(encoding="utf-8"))["observations"]
            self.assertTrue(all(observations["checks"].values()))
            self.assertEqual(observations["mujoco_runtime_version"], observations["mujoco_python_version"])
            cases = observations["cases"]
            self.assertEqual({name: case["diagnosis"] for name, case in cases.items()},
                             {"A": "extra_damping", "B": "nominal", "C": "reduced_torque"})
            self.assertAlmostEqual(cases["A"]["parameters"]["extra_damping"]["damping_nm_s_per_rad"], 0.085)
            self.assertAlmostEqual(cases["C"]["parameters"]["reduced_torque"]["torque_scale"], 0.55)

            coast = cases["A"]["trials"]["coast"]
            predictions = coast["predicted_rad"]
            self.assertEqual(predictions["nominal"], predictions["reduced_torque"])
            self.assertEqual(len(coast["time_s"]), 35)
            self.assertAlmostEqual(coast["time_s"][-1], 1.4)
            for hypothesis, angles in predictions.items():
                residuals = [(observed - predicted) ** 2
                             for observed, predicted in zip(coast["encoder_rad"], angles, strict=True)]
                self.assertAlmostEqual(coast["rmse_rad"][hypothesis], math.sqrt(sum(residuals) / len(angles)))
            self.assertLess(coast["rmse_rad"]["extra_damping"], 0.003)
            self.assertGreater(coast["rmse_rad"]["nominal"], 0.9)

            verified = self.command("verify", project, run_id)
            self.assertTrue(verified["integrity"] and verified["settled"])
            self.assertEqual(verified["attempts"], [report])
