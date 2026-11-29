# Investigating an unfamiliar robotics system

Start by identifying the system boundary, what counts as success, and which artifact or observer can establish it. A saved command shows intent. A controller log shows what that controller reported. An independent observation establishes what happened within its measurement scope.

## Record the state of discovery

Initialize an investigation if you don't already have one. Generate the form into a local file that you and your agent can edit.

```sh
robotics-harness init PROJECT \
  --task 'Explain why estimated and reference positions diverge' \
  --success 'Identify which explanation survives a matched offline comparison'
robotics-harness discover template PROJECT > discovery.json
```

- Fill in `domain` and `system_scope`. Name the specific mechanism, task phase, and artifacts under investigation.
- Add narrow statements to `facts` using `area`, `observation` and `source`. A source can be an artifact or run ID, a location in a manual, or a named operator observation. Cite the relevant part. Describe the artifact's declaration as a declaration when it supplies that level of evidence.
- Keep unresolved questions in `unknowns` with an `area`, concrete `question`, where to look in `resolve_with`, and whether the answer `blocks_experiment`. Remove a prompt when it is irrelevant or replace it with a supported observation when resolved. The template covers task outcome, mechanism, frames, timing, measurement, control, runtime and authority.
- Leave `proposed_experiment` null until there is a specific comparison. Supply `environment`, `question`, `hypothesis`, `comparison`, `observation` and `stop_condition` when you have one. The observation names the independent signal or held-out measurement. The comparison identifies the baseline and the conditions expected to separate explanations.

```sh
robotics-harness discover record PROJECT discovery.json
robotics-harness discover status PROJECT
robotics-harness discover status PROJECT DISCOVERY_ID
```

Use the printed `discovery_id` to resume. An identical record on the same intake reuses its ID. An intake change flags the older record and a new registration preserves the revised version. `blocked` identifies areas that still need answers. `needs_comparison` identifies an intake and record with no designated blocker and no comparison. `comparison_proposed` records a candidate for review. Use the separately reviewed experiment specification to prepare a run. Source statements in a discovery record are operator or agent assertions, portable through the handoff with their citations. [Experiment workflow](operator-guide.md)

## Inspect saved ROS 2 recordings

```sh
robotics-harness artifact rosbag /path/to/finished-part.db3
robotics-harness artifact rosbag /path/to/recording-directory
robotics-harness artifact rosbag /path/to/metadata.yaml --metadata-only
```

Direct SQLite inspection uses Python's standard library. Install `'.[rosbag]'` with `python -m pip install` in the harness environment to enable YAML metadata. A directory is read through its `metadata.yaml`. For split uncompressed SQLite recordings, the command confines the declared relative shard paths to the recording directory, hashes each inspected file, and reports differences between the declared and indexed totals, topic counts and recording times. Each SQLite file is copied to temporary storage for the analysis. Use finalized files with no SQLite WAL, shared-memory or journal sidecars. Inspection supports up to 64 shards, 256 MiB per shard, and 4,096 distinct topic definitions. [ROS 2 bag usage](https://github.com/ros2/rosbag2#analyzing-data) · [ROS 2 Jazzy SQLite schema](https://github.com/ros2/rosbag2/blob/jazzy/rosbag2_storage_sqlite3/src/rosbag2_storage_sqlite3/sqlite_storage.cpp) · [PyYAML release](https://pypi.org/project/PyYAML/6.0.3/)

An MCAP recording's ROS 2 `metadata.yaml` and file-compressed SQLite metadata return `metadata_only` coverage. Treat their counts and timestamps as declarations. For inspected SQLite files, use the recording index to locate topics such as `/tf`, `/tf_static`, `/clock`, a command topic and an independent outcome topic. The command reads storage timestamps and leaves message payloads opaque. Obtain message-level frame IDs, header timestamps, calibration and observations through the appropriate offline export and inspect those independently. [ROS 2 bag metadata schema](https://github.com/ros2/rosbag2/blob/jazzy/rosbag2_storage/include/rosbag2_storage/yaml.hpp)

## Inspect a declared robot model and compare measurements

```sh
robotics-harness artifact urdf /path/to/expanded-model.urdf
robotics-harness inspect frames /path/to/exported-frames.json
robotics-harness inspect trace /path/to/aligned-trace.csv --value position_m --command velocity_command_m_s
```

URDF inspection lists links, joint types, parent and child references, and root links. It flags duplicate IDs, missing links, multiple parent joints, and kinematic cycles. Use an already-expanded URDF if the producer uses xacro. The topology check reads the XML structure and leaves geometry, meshes, transforms, masses, and live TF unverified. Use independently exported frames and an external reference to investigate runtime calibration. The trace diagnostics can then test timing and locate intervals where commands continue while measured motion is small. [URDF parser](https://github.com/ros/urdfdom) · [Frame and trace formats](diagnostics-and-studies.md)
