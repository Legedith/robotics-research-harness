# Operator guide

## Set up the workspace

Use Linux or macOS, Python 3.11 or newer, and a writable project directory on a local filesystem. Check the CLI with `python3 -m robotics_harness doctor` and discover its commands with `python3 -m robotics_harness --help`. Run from the checkout or install it in a virtual environment using the [README](../README.md).

Use only an adapter whose source and dependencies you have reviewed. The runner launches the argument vector directly, with the permissions of the calling process, a minimal environment, and closed standard input. Use a dedicated account, isolated container, or equivalent OS controls where the adapter needs stricter access. Keep robot network routes, physical device access, and operational credentials outside the runner environment. A simulation adapter may need a simulator, assets, and additional libraries. Record their versions and run a small adapter smoke test after changing them.

Keep raw traces, local credentials, and restricted research outside shared workspaces where appropriate. Treat archived scripts or input-supplied commands as data until independently reviewed. Check the permissions on the project and any artifact before sharing it or handing a new agent access.

## Plan the next test

1. Record the task and success definition with `init`. Fill in relevant environment, platform, frames, sensors, constraints, assumptions, resources, and stop conditions in `project.json`. Keep the evidence for those decisions and unresolved questions in notes. Give the agent the project path and the approved tools and budget.
2. State what observation would distinguish the likely explanations. Choose a baseline, known reference, or controlled perturbation. Define the metric and threshold before execution and write down why the result would change the next decision.
3. Choose a stopping rule, wall time, and attempt budget appropriate to the decision. A cheap fixture, short replay, or reduced simulation can reveal missing inputs and systematic error before expensive trials. Use repeated trials when they inform variation rather than compensate for an invalid measurement.
4. Prepare the specification. Check the declared dependencies, executable, and environment before handing the run ID to the execution step.

Use [execution controls](execution-controls.md) to configure Linux isolation and project-wide budgets.

## Experiment specification

A specification is a JSON object. These fields are required.

| Field | Meaning |
| --- | --- |
| `schema` | Format version `1`. |
| `environment` | `offline` for analysis, fixtures, or isolated replay. `simulation` for simulator-dependent runs. |
| `question` and `hypothesis` | The uncertainty to resolve and the outcome you expect. |
| `comparison` | The baseline or control and what changes between the compared cases. |
| `stop` | The stopping rule to look for in the adapter and during operator review. |
| `argv` | Adapter command as an array of arguments. Use `{python}` for the harness’s Python executable when launching a Python adapter. |
| `inputs` | Regular files relative to the spec directory, up to 256 MiB per file. Include the adapter script, fixtures, configurations, and calibration files when they are needed for the run. Prepare again after changing any of them. |
| `timeout_seconds` and `max_attempts` | A positive wall-time limit of at most 86,400 seconds per attempt and an integer attempt budget from 1 to 100. |
| `expect` | An object with `metric`, `operator`, and a finite numeric `threshold`. Operators are `<=`, `>=`, `<`, `>`, and `==`. |

Use the optional `replicate` text field to name a distinct repeat with the same controlled conditions. Record any changed seed or fixture as part of the prepared inputs.

The documented `stop` rule describes the experiment. Implement domain-specific stop conditions in the adapter itself. The runner enforces the subprocess timeout and attempt budget. Record environment items outside the declared input files as explicit assumptions, especially simulator builds and mutable external data.

## Write or adapt an experiment adapter

Design an adapter to read prepared inputs using paths relative to its working directory. Receive its configuration through the declared argument vector or prepared input files. End a successful execution by writing `result.json` in the attempt working directory. It contains a `metrics` object with finite numeric values, including the declared metric. An optional `observations` object can hold structured context. Keep logs and relevant diagnostics separate from the metric. The following result supplies one numeric metric.

```json
{
  "metrics": {"progress_fraction": 0.83}
}
```

Use deterministic fixtures for smoke tests and record relevant seeds for stochastic runs. Use an independent evaluator or source observation where possible. An adapter that merely reports its preferred value cannot establish a credible conclusion. To analyze external run evidence, supply a reviewed log or capture as input and state the domain, time, and source of that evidence in the project record.

## Run, verify, and resume

| Command | Use |
| --- | --- |
| `doctor` | Inspect the local Python and CLI environment and discover executable paths. Use an adapter smoke test to check runtime readiness. |
| `init PROJECT --task TEXT --success TEXT` | Create a project and define what the investigation is trying to establish. |
| `status PROJECT [--run RUN_ID] [--query TEXT]` | Reload project history, notes, run IDs, and outcomes. Scope the report to a run or search note text. |
| `prepare PROJECT SPEC` | Freeze the canonical specification and declared inputs. Copy the returned `run_id` for the next commands. |
| `run PROJECT RUN_ID` | Execute a fresh attempt and capture its process status and metric verdict. Run serially within a project. |
| `verify PROJECT RUN_ID` | Check the recorded evidence against its identity and integrity. Read the verdict and environment before stating what the result supports. |
| `recover PROJECT RUN_ID` | Reconcile a run left active by an interrupted runner. Recheck status before deciding whether to spend another attempt. |
| `note PROJECT --kind KIND --text TEXT [--run RUN_ID] [--supersedes NOTE_ID]` | Add context and trace conclusions or corrections to their evidentiary source. |
| `evidence PROJECT --stage STAGE --environment ENV --artifact PATH --summary TEXT [--run RUN_ID]` | Retain an artifact from a separate observation and describe the source and scope of its claim. |

Prefix these commands with `python3 -m robotics_harness`, or use the installed `robotics-harness` command. Command results are JSON on stdout. Invocation errors use stderr and exit 2. `run` returns exit 1 when the attempt yields no valid result or the expectation fails. `verify` returns exit 0 when the attempt record is settled and its evidence passes the integrity checks, even for a recorded failure. It returns exit 1 if the record is unsettled or an integrity check fails. Check the reported attempt status and verdict separately.

A timeout or failed attempt uses the attempt budget. If the adapter yielded no valid evaluation, retry explicitly after reading the evidence and checking the remaining budget. Either valid verdict ends repeat attempts for that run. Preparing identical intake, specification, and inputs returns the same run ID, with its existing attempts. When one of those changes, prepare a new run and reference the previous run in a note. Use `replicate` to register an independent repeat under the same controlled conditions.

## Interpret findings and correct the record

Use `observation` for what a source directly shows. Use `hypothesis` for a proposed explanation. Use `decision` for what you chose and why. Use `failure` for a blocked or invalid attempt. Use `conclusion` for the claim supported by the experiment, including its environment, scope, and unresolved limitations. When evidence changes, add a new note of the same kind with `--supersedes` so the original reasoning remains inspectable.

Record the following details in a handoff or conclusion.

- The question, run ID, attempt number, and environment.
- The input configuration, clock, units, frames, and versions that affect interpretation.
- The control, metric, expected threshold, and observed output or failure.
- An artifact reference and, where possible, its digest and source locator.
- The competing explanations the test addressed and the next unresolved decision.

Distinguish a measurement that misses its expectation from an attempt that produces no measurement. Treat each mock, replay, simulation, or hardware observation in the context of where the underlying data was obtained. A review of a historical hardware capture can establish what the capture records. A fresh physical result requires a fresh authorized physical experiment with appropriate safety controls.

Use `evidence` to retain a reviewed regular file up to 256 MiB, with a summary that identifies the source, observation time, and scope. Choose a [stage](architecture.md#how-evidence-supports-a-claim) based on what the artifact shows. Allowed environment labels are `offline`, `simulation`, and `hardware`. The command stores the bytes and SHA-256 digest together with the operator’s attestation. A hardware label identifies where the observation came from. It leaves the software verdict scoped to the original run environment. `verify` checks the digests of evidence attached to that run.

Physical experiments take place outside this harness. They require a task-specific safety review, an authorized operator, manufacturer limits, guarding and emergency stop procedures, and validated motion, workspace, and force constraints. Keep those controls at the physical system so they remain effective if an agent, simulator, or workstation fails.

## Troubleshooting

| Symptom | What to inspect |
| --- | --- |
| CLI or project initialization fails | Confirm the Python version, checkout or install location, and project directory permissions. Review stderr and repeat `doctor`. |
| Preparation rejects an input | Check that every declared path exists relative to the specification directory. Keep the inputs explicit and inside the intended spec directory. |
| Adapter exits, times out, or reports no result | Inspect the attempt’s stdout, stderr, and status via the directory reported by the CLI. Each log is capped at 1 MiB. Check simulator availability, relative paths, timeout, and the location and contents of `result.json`. |
| Verification succeeds while the run fails | Read the attempt’s status and verdict. A `not_met` verdict records a measurement that misses the declared expectation. A null verdict means the attempt produced no valid evaluation. Inspect the evidence for the relevant case before revising the hypothesis. |
| Verification fails | Preserve the files and inspect the reported discrepancy. Use the original prepared and captured files when available. Record an invalid attempt and prepare again when the required evidence cannot be recovered. |
| A run still appears active after interruption | Use `status` and `recover`. Check the adapter’s process and any external resources before an explicit retry. |
| A new agent repeats an abandoned investigation | Record the failure, add the run and artifact references, and supersede any earlier assumption the evidence overturned. |

For backup or transfer, stop runs and copy the complete project, including hidden `.harness/` data and `project.json`. Verify important run IDs after transferring it.

Use `verify` to locate the frozen `plan_file` and the current attempt `directory`. Read the retained `result.json` in that directory for detailed observations. A typical evaluated attempt includes the following fields.

```json
{
  "attempt": 1,
  "environment": "offline",
  "status": "evaluated",
  "verdict": "met",
  "metrics": {"progress_fraction": 0.83}
}
```
