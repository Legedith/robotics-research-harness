"""Synthetic regressions for the offline Core seating oracle."""

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from robotics_harness.core_seating import verify


def evidence(now=None):
    now = 10_000_000_000 if now is None else now
    depths = [-0.02, -0.008, 0.003, 0.012, 0.012, 0.012]
    return {
        "schema": 1, "trial_id": "trial-7", "target_id": "socket-A",
        "pose_status": "measured", "frame_id": "world",
        "geometry": {"peg_width_m": 0.02, "peg_depth_m": 0.02,
                     "aperture_width_m": 0.032, "aperture_depth_m": 0.032,
                     "rim_offset_m": 0.03, "floor_offset_m": -0.01,
                     "minimum_seat_depth_m": 0.01},
        "samples": [{"timestamp_ns": now - (len(depths) - i) * 150_000_000,
                     "peg_tip_world_pose": {"x": 1.8, "y": 0.6, "z": 0.4 + 0.03 - depth,
                                             "yaw_rad": 0.0},
                     "socket_world_pose": {"x": 1.8, "y": 0.6, "z": 0.4,
                                           "yaw_rad": 0.0}}
                    for i, depth in enumerate(depths)],
    }


class CoreSeatingTests(unittest.TestCase):
    def test_measured_progression_and_retention(self):
        result = verify(evidence(), "trial-7", "socket-A")
        self.assertEqual(result["verdict"], "geometric_seating_observed")
        self.assertIn("does not prove contact", " ".join(result["evidence_limits"]))

    def test_rejects_wrong_binding_and_command_only(self):
        with self.assertRaisesRegex(ValueError, "nonempty"):
            verify(evidence(), "", "socket-A")
        with self.assertRaisesRegex(ValueError, "trial or target"):
            verify(evidence(), "trial-7", "socket-B")
        data = evidence()
        data["pose_status"] = "commanded"
        with self.assertRaisesRegex(ValueError, "measured poses"):
            verify(data, "trial-7", "socket-A")

    def test_rejects_preseated_and_final_depth_must_all_meet_threshold(self):
        for depths in ([0.012] * 6, [-0.02, -0.005, 0.012, 0.012, 0.012, 0.009]):
            data = evidence()
            for row, depth in zip(data["samples"], depths):
                row["peg_tip_world_pose"]["z"] = row["socket_world_pose"]["z"] + data["geometry"]["rim_offset_m"] - depth
            with self.assertRaises(ValueError):
                verify(data, "trial-7", "socket-A")

    def test_historical_timeline_replays_and_repeated_timestamp_rejects(self):
        data = evidence()
        self.assertEqual(verify(data, "trial-7", "socket-A")["verdict"],
                         "geometric_seating_observed")
        data["samples"][-1]["timestamp_ns"] = data["samples"][-2]["timestamp_ns"]
        with self.assertRaisesRegex(ValueError, "advance"):
            verify(data, "trial-7", "socket-A")

    def test_rejects_wrong_orientation_fit_and_yaw_adjusted_off_center_rim(self):
        data = evidence()
        data["geometry"]["peg_width_m"] = 0.03
        data["geometry"]["peg_depth_m"] = 0.02
        for row in data["samples"]:
            row["peg_tip_world_pose"]["yaw_rad"] = 0.785
        with self.assertRaisesRegex(ValueError, "cannot fit"):
            verify(data, "trial-7", "socket-A")
        data = evidence()
        for row in data["samples"]:
            row["peg_tip_world_pose"]["yaw_rad"] = 0.785
        for row in data["samples"]:
            row["peg_tip_world_pose"]["x"] += 0.003
        with self.assertRaisesRegex(ValueError, "rim"):
            verify(data, "trial-7", "socket-A")

    def test_rejects_moving_socket_and_implausible_tip_depth(self):
        data = evidence()
        for row in data["samples"]:
            row["peg_tip_world_pose"]["z"] = 0.4 + 0.03
        for i, row in enumerate(data["samples"]):
            row["socket_world_pose"]["z"] += i * 0.005
        with self.assertRaisesRegex(ValueError, "Socket moved"):
            verify(data, "trial-7", "socket-A")
        data = evidence()
        data["samples"][-1]["peg_tip_world_pose"]["z"] = 0.4 - 0.02
        with self.assertRaisesRegex(ValueError, "physical socket floor"):
            verify(data, "trial-7", "socket-A")
        data = evidence()
        data["samples"][1]["peg_tip_world_pose"]["z"] = 0.4 + 0.03 - 0.02
        with self.assertRaisesRegex(ValueError, "teleport or dropped sample"):
            verify(data, "trial-7", "socket-A")

    def test_standalone_module_cli(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "evidence.json"
            path.write_text(json.dumps(evidence()), encoding="utf-8")
            result = subprocess.run([sys.executable, "-B", "-m", "robotics_harness.core_seating",
                                     str(path), "--trial-id", "trial-7", "--target-id", "socket-A"],
                                    capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("geometric_seating_observed", result.stdout)

    def test_documented_synthetic_evidence_is_runnable(self):
        docs = Path(__file__).resolve().parents[1] / "docs/core-seating.md"
        match = re.search(r"```json\n(.*?)\n```", docs.read_text(encoding="utf-8"), re.S)
        data = json.loads(match.group(1))
        self.assertEqual(len(data["samples"]), 6)
        self.assertTrue(all(row["label"].startswith("synthetic ") for row in data["samples"]))
        self.assertEqual(data["geometry"]["floor_offset_m"], 0)
        self.assertEqual(verify(data, "trial-7", "socket-A")["verdict"],
                         "geometric_seating_observed")


if __name__ == "__main__":
    unittest.main()
