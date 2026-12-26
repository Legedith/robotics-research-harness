# Offline geometric seating oracle

`robotics_harness.core_seating` checks whether a peg's independently measured
tip poses progressed from above a socket rim to a centered, stable pose below
the rim. It is an offline geometry oracle, not a motion controller. In
particular, gravity-only falling in the existing Core fixture is not robot
manipulation and cannot establish robot control or assembly.

## Evidence contract

The input is UTF-8 JSON with schema 1. `trial_id` and `target_id` must match
the required CLI arguments. Use one fixed `frame_id` (`world`) for every
measurement, and set `pose_status` to `measured`; commanded poses are not
evidence. Each sample contains `timestamp_ns`, the measured world pose of the
peg tip, and the measured world pose of the socket. Pose `z` is in metres and
`yaw_rad` is rotation about world up; this version assumes a level socket and
upright peg. Timestamps must strictly advance and be at least 100 ms apart.
They are evidence-timeline values, not compared to the current wall clock, so
recorded timelines can be replayed.

Geometry dimensions and offsets are metres. `rim_offset_m` and
`floor_offset_m` are z offsets from the socket pose origin in its local frame;
the rim must be above the floor. The peg-tip pose is the lower-center tip
point, not the peg body center. The rectangular peg's width/depth are its
horizontal cross-section. Fit and centered clearance use the cross-section
projected at the measured relative yaw. A tip that has crossed the rim must
remain inside that clearance for every penetrating sample. The tip may not
pass below the specified floor. The socket is required to stay within 1 mm and
0.01 rad throughout the trial.

Complete synthetic example (six labelled rows):

```json
{
  "schema": 1,
  "trial_id": "trial-7",
  "target_id": "socket-A",
  "evidence_label": "synthetic demonstration only; not sensor evidence",
  "pose_status": "measured",
  "frame_id": "world",
  "geometry": {
    "peg_width_m": 0.02,
    "peg_depth_m": 0.02,
    "aperture_width_m": 0.032,
    "aperture_depth_m": 0.032,
    "rim_offset_m": 0.03,
    "floor_offset_m": 0,
    "minimum_seat_depth_m": 0.01
  },
  "samples": [
    {
      "label": "synthetic approach sample 1",
      "timestamp_ns": 10000000000,
      "peg_tip_world_pose": {"x": 1.8, "y": 0.6, "z": 0.45, "yaw_rad": 0},
      "socket_world_pose": {"x": 1.8, "y": 0.6, "z": 0.4, "yaw_rad": 0}
    },
    {
      "label": "synthetic approach sample 2",
      "timestamp_ns": 10150000000,
      "peg_tip_world_pose": {"x": 1.8, "y": 0.6, "z": 0.438, "yaw_rad": 0},
      "socket_world_pose": {"x": 1.8, "y": 0.6, "z": 0.4, "yaw_rad": 0}
    },
    {
      "label": "synthetic rim-crossing sample",
      "timestamp_ns": 10300000000,
      "peg_tip_world_pose": {"x": 1.8, "y": 0.6, "z": 0.427, "yaw_rad": 0},
      "socket_world_pose": {"x": 1.8, "y": 0.6, "z": 0.4, "yaw_rad": 0}
    },
    {
      "label": "synthetic seated sample 1",
      "timestamp_ns": 10450000000,
      "peg_tip_world_pose": {"x": 1.8, "y": 0.6, "z": 0.418, "yaw_rad": 0},
      "socket_world_pose": {"x": 1.8, "y": 0.6, "z": 0.4, "yaw_rad": 0}
    },
    {
      "label": "synthetic retained sample 2",
      "timestamp_ns": 10600000000,
      "peg_tip_world_pose": {"x": 1.8, "y": 0.6, "z": 0.418, "yaw_rad": 0},
      "socket_world_pose": {"x": 1.8, "y": 0.6, "z": 0.4, "yaw_rad": 0}
    },
    {
      "label": "synthetic retained sample 3",
      "timestamp_ns": 10750000000,
      "peg_tip_world_pose": {"x": 1.8, "y": 0.6, "z": 0.418, "yaw_rad": 0},
      "socket_world_pose": {"x": 1.8, "y": 0.6, "z": 0.4, "yaw_rad": 0}
    }
  ]
}
```

The example's values are fabricated and deliberately pass geometry checks;
`pose_status` only expresses the verifier input contract and does not turn
synthetic values into measurements.

Run from the harness checkout:

```bash
python3 -B -m robotics_harness.core_seating evidence.json \
  --trial-id trial-7 --target-id socket-A
```

The positive verdict requires at least five ordered readings, an initial tip
at least 10 mm above the rim, measured progression, and each of the last three
tips at or beyond the configured below-rim depth, within yaw-adjusted aperture
clearance, with at most 1 mm depth variation. Wrong trial/target bindings,
command-only evidence, pre-seated starts, moving sockets, rim strikes, floor
penetration, repeated/too-close timestamps, and unstable final poses are rejected.
The CLI prints JSON and exits 0 only for the geometric verdict; rejected
evidence exits 1.

## Future robot-driven use

In a disposable isolated simulation, first establish the socket's measured
pose and the peg tip's measured initial pose above the rim. Bind a unique trial
ID and intended socket ID before motion. Have the robot-driving process operate
separately from the verifier. Capture timestamped measured poses from an
independent simulator state/pose observation path during approach and after
the robot stops; do not populate the file from the motion target or success
response. Record the actual geometry, frame convention, sensor source and
mapping from tracked object pose to peg tip. Keep the timeline and source
metadata with the trial, then invoke the module against that file. A negative
control should include a rim-offset peg and/or a trial that never descends;
both must reject. The synthetic tests exercise those failures without a live
Core connection.

This module cannot authenticate JSON, sensor origin, clocks, target identity,
or measurement independence. Advancing recorded timestamps do not prove that
the source produced fresh observations. Replayed evidence is only as credible
as its recorded provenance. Pose geometry alone cannot prove contact, insertion
force, frictional retention, a latch, damage-free assembly, or task success.
Before claiming robot-driven assembly, the lab still needs a verified robot
motion path, reliable measured pose acquisition and frame calibration, a
robot-held/grasped peg and controlled insertion, collision/contact observables
appropriate to the connector, and independent post-motion retention or
functional evidence. The current gravity fixture has none of that manipulation
evidence; this oracle must not be used to relabel its free fall as assembly.
