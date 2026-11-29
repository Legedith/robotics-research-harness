# Diagnostics and paired studies

Use a direct inspection when it can expose a bad assumption before running a simulator. Register a paired study when a single scenario cannot establish how a proposed change behaves under variation.

## Inspect frame closure

```sh
robotics-harness inspect frames examples/diagnostics/frame-cycle.json \
  --translation-tolerance 0.001 --rotation-tolerance 0.1
```

Provide a JSON object with a `transforms` array. Each edge names `parent` and `child`, a three-element `translation_m` vector, and a unit `quaternion_xyzw` vector. `parent_T_child` maps a point expressed in child coordinates into the parent frame. The diagnostic composes each connected component and checks all redundant edges against a deterministic reference tree. Quaternion signs that describe the same rotation are equivalent. The sample gives a 20 mm closure residual and zero rotational residual. An inconsistent closure bounds disagreement to alternative paths, while the listed edge need not be the faulty measurement. Use an independent fiducial or known geometry to identify a shared frame bias. A component with only a tree contributes no independent closure check. [Input fixture](../examples/diagnostics/frame-cycle.json)

## Inspect sampled telemetry

```sh
robotics-harness inspect trace examples/diagnostics/stall.csv \
  --value travel_m --command command_m_s --max-gap 0.25 \
  --window 1 --max-span 0.002 --min-command 0.10
```

The UTF-8 CSV uses a seconds column named `time_s` by default. Pass `--time` for a different header. Use robot-specific units for the measured span and demand threshold. The sample reports one repeated timestamp, one gap and a candidate stall spanning 0.5 to 2.0 s. Consecutive samples qualify only when timestamps increase, gaps fit the configured cadence, command magnitude stays above its threshold, and measured range stays within the limit. The diagnostic merges overlapping qualifying windows. Missing or invalid rows interrupt the window. A candidate calls for checking clock, actuator saturation, sensor validity, and the meaning of measured progress. [Trace fixture](../examples/diagnostics/stall.csv)

Inspection returns the SHA-256 and size of the bytes actually read. Save the JSON result as a local artifact and use `evidence` if the finding should survive with its source. An inspection exit code of zero indicates that the diagnostic ran. Read its assessment and coverage for the observed result.

## Register and resume a matched study

The mobile study compares repeated uncorrected fixes with joint clock and spatial fitting on four sets of seeds. Each pair uses the same routes, inputs, configuration, and seed offset in both arms. The registered threshold is a 0.20 m improvement in median paired worst-holdout RMSE.

```sh
robotics-harness init ./paired-lab --task 'Measure holdout benefit' \
  --success 'Verify the registered paired effect on all seeds'
robotics-harness study prepare ./paired-lab examples/mobile/study.json
```

Use the returned `study_id` in the next commands.

```sh
robotics-harness study run ./paired-lab STUDY_ID --max-runs 2
robotics-harness study status ./paired-lab STUDY_ID
robotics-harness study run ./paired-lab STUDY_ID --max-runs 6
robotics-harness study evaluate ./paired-lab STUDY_ID
```

`prepare` freezes a common input snapshot and derives explicit run plans. A study protocol names `base`, `metric`, `direction`, `min_effect`, two `arms` argument lists and 2–32 named `pairs` with distinct shared `args`. Read the [complete protocol](../examples/mobile/study.json) and confirm how the adapter parses the appended arguments. Each plan retains its own timeout and attempt limit. The `study run` budget caps new attempts for that invocation. Previously started arms stay in the ledger. Inspect failures via `verify`, reconcile interruptions with `recover`, and explicitly retry eligible arms with `run`.

Evaluation verifies plan and result identities for each arm. It checks the recorded environment, interpreter, installed Python distribution names and versions, and command digest before comparing results. A mixed runtime, missing value, invalid artifact, or incomplete pair makes the registered conclusion inconclusive. The report presents valid pairs for diagnosis. Native libraries, external data, and simulator configuration still need explicit frozen inputs or version evidence. The paired median estimates the effect in the registered conditions without asserting a population-wide confidence level.
