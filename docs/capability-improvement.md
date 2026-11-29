# Improve a capability after a failed investigation

Use the capability ledger when a failed run exposes a method, diagnostic, adapter, or fixture that is worth improving and reusing. Each record connects a failed attempt to a named gap, the exact files proposed as the change, and a controlled before-and-after comparison. Everything stays in the project until an operator exports a retained capability.

## Record the failure and the gap

Use the run ID of an evaluated failure or another settled failed attempt. The default selection is the last attempt. Add `--attempt N` to select a specific one. A previously passing result cannot be recorded as a failure.

```sh
robotics-harness capability failure "$PROJECT" --run "$BASELINE" \
  --summary "The offline replay compared millimeter samples to a meter reference"
robotics-harness capability gap "$PROJECT" "$FAILURE_ID" \
  --summary "The normalization step lacks a millimeters-to-meters conversion" \
  --scope "Distance samples known to be in millimeters in this offline replay"
```

Use the `id` returned by the first command as `FAILURE_ID`. The gap explains what capability would help with the specific failure and where it applies. The ledger records the original plan, attempt integrity, and observed result or process status separately from that explanation.

## Propose the change and run a regression

Develop the change in your fixture workspace. Use `--artifact INPUT_NAME FILE` for each proposed file. `INPUT_NAME` is the path by which the regression uses that file as a frozen input. The proposal captures those bytes before the regression executes.

```sh
robotics-harness capability propose "$PROJECT" "$GAP_ID" \
  --summary "Convert incoming millimeter samples to meters before comparison" \
  --artifact normalizer.py ./fixture/normalizer.py

robotics-harness prepare "$PROJECT" ./fixture/experiment.json
robotics-harness run "$PROJECT" "$REGRESSION"
robotics-harness capability verify "$PROJECT" "$PROPOSAL_ID" --run "$REGRESSION"
```

Use the IDs returned by `gap`, `propose`, and `prepare` for `GAP_ID`, `PROPOSAL_ID`, and `REGRESSION`. A prepared run may exist before the proposal. Its selected attempt must start afterwards. Keep the oracle, representative samples, and metric calculation independent of the proposed change. For the example, the same frozen evaluator reads the same sample and compares it to the same labeled reference. Only `normalizer.py` changes.

Verification compares two distinct frozen runs from the same project under the same intake, environment, executable, runtime context, and predeclared experiment controls. Changing a metric, comparison operator, threshold, command, time limit, or any unproposed input disqualifies the comparison. Each proposed artifact must match its captured bytes and represent an actual input change. A replicate label can distinguish repeat trials.

An improvement requires a baseline that missed its expectation or reproduced an adapter failure, followed by a captured result that meets the original expectation. A baseline that also passed without the change is inconclusive. Reproduce a launch, capture, or interruption failure under comparable controls before using it as improvement evidence. A verified regression that still fails is recorded as `not_improved` with exit status 1. Unsupported comparisons return exit status 2.

## Retain a reusable capability

Retain a candidate after reviewing the evidence and its scope. Then export its selected artifacts and comparison manifest to a local ZIP.

```sh
robotics-harness capability retain "$PROJECT" "$PROPOSAL_ID" \
  --name distance-normalization \
  --summary "Normalize millimeter position samples before comparing against meter references"
robotics-harness capability export "$PROJECT" "$RETAINED_ID" ./exports/distance-normalization.zip
robotics-harness capability status "$PROJECT"
```

Use the ID returned by `retain` as `RETAINED_ID`. Retention requires the latest recorded comparison to show an improvement. The harness rechecks the baseline, regression, and proposal artifacts at retention and again when exporting. The ZIP contains `capability.json` with the scope, proof records, and file identities, plus the proposed files under `artifacts/`. The original fixture and raw outputs remain in the project. An identical export can be repeated; existing different files are preserved.

The ZIP includes the operator's failure, gap, scope, change and reuse text as well as copies of the proposed files. Review that prose and the retained bytes before sharing. Export writes the archive for manual review and adoption. To reuse a capability, inspect the manifest and files, apply them within the relevant scope, and prepare a fresh test for the new project's own success condition. The artifact identity and benchmark result apply to the recorded offline or simulation comparison.

The ledger uses `.harness/capabilities.sqlite3` and stores proposed bytes under `.harness/capability-artifacts`. Reading status before the first failure creates neither. Read-only integrations can call `robotics_harness.capability.capability_status(project)` with an open `Project`.
