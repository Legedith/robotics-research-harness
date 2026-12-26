"""Offline geometric verifier for measured simulated peg-and-socket poses."""

import argparse
import json
import math
from pathlib import Path


def _number(value, label):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{label} must be a finite number")
    return float(value)


def _pose(value, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return tuple(_number(value.get(key), f"{label}.{key}") for key in ("x", "y", "z", "yaw_rad"))


def verify(evidence, trial_id, target_id):
    """Return a verdict from independently measured poses; never infer from commands."""
    if (not isinstance(trial_id, str) or not trial_id.strip()
            or not isinstance(target_id, str) or not target_id.strip()):
        raise ValueError("Trial and target IDs must be nonempty strings")
    if not isinstance(evidence, dict) or evidence.get("schema") != 1:
        raise ValueError("Expected seating evidence schema 1")
    if evidence.get("trial_id") != trial_id or evidence.get("target_id") != target_id:
        raise ValueError("Evidence trial or target does not match the requested binding")
    if evidence.get("pose_status") != "measured" or evidence.get("frame_id") != "world":
        raise ValueError("Fresh measured poses in one world frame are required")
    geometry = evidence.get("geometry")
    if not isinstance(geometry, dict):
        raise ValueError("Missing peg/socket geometry")
    pw = _number(geometry.get("peg_width_m"), "peg_width_m")
    pd = _number(geometry.get("peg_depth_m"), "peg_depth_m")
    aw = _number(geometry.get("aperture_width_m"), "aperture_width_m")
    ad = _number(geometry.get("aperture_depth_m"), "aperture_depth_m")
    rim_offset = _number(geometry.get("rim_offset_m"), "rim_offset_m")
    floor_offset = _number(geometry.get("floor_offset_m"), "floor_offset_m")
    seat = _number(geometry.get("minimum_seat_depth_m", 0.01), "minimum_seat_depth_m")
    max_step = _number(geometry.get("maximum_depth_step_m", 0.015), "maximum_depth_step_m")
    if min(pw, pd, aw, ad, seat, max_step) <= 0 or pw >= aw or pd >= ad or floor_offset >= rim_offset:
        raise ValueError("Geometry must have a smaller positive peg and positive seat depth")
    rows = evidence.get("samples")
    if not isinstance(rows, list) or len(rows) < 5:
        raise ValueError("Need at least five measured poses, including three retained-seat readings")
    times, depths, offsets, clearances, socket_poses = [], [], [], [], []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Each sample must be an object")
        stamp = row.get("timestamp_ns")
        if type(stamp) is not int or stamp <= 0:
            raise ValueError("Each sample needs a positive measurement timestamp")
        times.append(stamp)
        peg = _pose(row.get("peg_tip_world_pose"), "peg_tip_world_pose")
        socket = _pose(row.get("socket_world_pose"), "socket_world_pose")
        socket_poses.append(socket)
        angle = peg[3] - socket[3]
        dx, dy = peg[0] - socket[0], peg[1] - socket[1]
        c, s = math.cos(socket[3]), math.sin(socket[3])
        x, y = c * dx + s * dy, -s * dx + c * dy
        ca, sa = abs(math.cos(angle)), abs(math.sin(angle))
        fit_x, fit_y = pw * ca + pd * sa, pw * sa + pd * ca
        if fit_x > aw or fit_y > ad:
            raise ValueError("Peg cannot fit through the measured aperture at its orientation")
        offsets.append((x, y))
        clearances.append(((aw - fit_x) / 2, (ad - fit_y) / 2))
        depth = socket[2] + rim_offset - peg[2]
        if depth > rim_offset - floor_offset:
            raise ValueError("Peg tip is below the specified physical socket floor")
        depths.append(depth)
    if any(b <= a for a, b in zip(times, times[1:])):
        raise ValueError("Pose timestamps must advance strictly")
    if any(b - a < 100_000_000 for a, b in zip(times, times[1:])):
        raise ValueError("Pose samples are too closely spaced to establish progression")
    if any(abs(b - a) > max_step for a, b in zip(depths, depths[1:])):
        raise ValueError("Implausible tip-depth jump; possible teleport or dropped sample")
    if any(math.dist(socket_poses[0][:3], pose[:3]) > 0.001 or
           abs(math.atan2(math.sin(pose[3] - socket_poses[0][3]),
                          math.cos(pose[3] - socket_poses[0][3]))) > 0.01
           for pose in socket_poses[1:]):
        raise ValueError("Socket moved during the trial; target frame is not fixed")
    if depths[0] > -0.01:
        raise ValueError("Trial must start at least 10 mm above the rim, not pre-seated")
    if depths[-1] < seat or depths[-1] - depths[0] < seat + 0.01:
        raise ValueError("Measured motion did not progress from approach to below-rim seating")
    if any(depth > 0 and (abs(x) > cx or abs(y) > cy)
           for depth, (x, y), (cx, cy) in zip(depths, offsets, clearances)):
        raise ValueError("Penetrating peg pose is on or beyond the aperture rim")
    # Require centered clearance and retained depth in the last three independent reads.
    tail = list(zip(depths[-3:], offsets[-3:]))
    if any(depth < seat or abs(x) > cx or abs(y) > cy
           for depth, (x, y), (cx, cy) in zip(depths[-3:], offsets[-3:], clearances[-3:])):
        raise ValueError("Final peg pose is on or beyond the aperture rim")
    if max(d for d, _ in tail) - min(d for d, _ in tail) > 0.001:
        raise ValueError("Final poses do not show retained, settled seating")
    return {"verdict": "geometric_seating_observed", "trial_id": trial_id,
            "target_id": target_id, "samples": len(rows), "seat_depth_m": depths[-1],
            "evidence_limits": ["Pose evidence is not authenticated; verify sensor provenance.",
                                "Geometric seating does not prove contact, retention force, latch, or task completion.",
                                "This oracle does not establish robot control or assembly from gravity."]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--trial-id", required=True)
    parser.add_argument("--target-id", required=True)
    args = parser.parse_args(argv)
    try:
        result = verify(json.loads(args.evidence.read_text(encoding="utf-8")),
                        args.trial_id, args.target_id)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(json.dumps({"verdict": "rejected", "reason": str(exc),
                          "evidence_limits": ["No task outcome is inferred from commands or gravity-only motion."]}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
