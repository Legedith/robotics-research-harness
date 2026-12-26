# Robotics Harness for Intrinsic Core

**Clone this repo, open the folder in Codex, Antigravity, Claude Code or
another terminal-capable coding agent, and say:**

> Set up Intrinsic Core. Check that it works and show me the evidence.

Then try:

> Turn the simulated wrist by 0.045 radians toward zero. Return to the
> starting pose and show me how closely it tracked the request.

> A controller is registered, but can the robot use it? Reproduce the
> failure offline, test the repair and save what you learned.

The agent runs the tools. [Setup paths, permissions and recovery](docs/agent-lab.md)
explain what runs on your machine. A new managed lab needs Linux x86-64,
KVM, 10.5 GiB available RAM and 104 GiB free disk. You can also reuse a
dedicated Core machine over SSH or run offline examples with Python 3.11+.
**Simulation only.** This is an independent project, not an official installer.

## What has run

| Check | Result | What it establishes |
| --- | --- | --- |
| Commission an existing isolated Core + Gazebo UR5e lab | Measured 0.08 rad, returned to baseline; a second setup sampled without repeating motion | Live simulation, including repeat setup |
| Run a different wrist task from the installed wheel | Measured 0.045 rad; replay failed against the wrong 0.08 rad request | The check distinguishes two different requests |
| Drop aligned and offset pins in the disposable scene | 30 mm settled height difference and scene reset | Collision geometry, not robotic insertion |
| Reproduce an ICON compatibility mistake offline | Three false accepts reduced to zero across four synthetic cases | A regression test for named controller slots, not a measurement of agent productivity |

The installer for an empty guest or native host has offline stage tests.
An end-to-end fresh installation remains unverified. Existing-lab checks
use the pinned OMTS example, not an arbitrary industrial cell.

## Inspect a solution without running it

Use Codex or Claude Code to investigate an Intrinsic Core workcell. Start with
the solution declaration, compare required skills with the live registry, and
verify measured results separately from deployment and Executive status.

```sh
python3 -m robotics_harness workflow core
python3 -m robotics_harness core-lab ./my-core-lab
python3 -m robotics_harness core --snapshot examples/intrinsic-core/sleeping.json --require ai.intrinsic.move_robot
```

The final command intentionally exits **1**: both services are sleeping and
the motion skill is missing. No robot or installation is needed for this check.
[Connect a local lab, inspect a Flowstate export and install agent guidance](docs/intrinsic-core.md).
The underlying investigation tools remain usable without Core.

## Try a recorded Core experiment

Did a simulated UR5e encounter a pad or just finish its motion? Give your
agent this task: **Compare the two traces, run a negative control, and
explain what you can and cannot conclude. Do not command the robot.**

```sh
d=examples/intrinsic-core
python3 -m robotics_harness core --contact-pair "$d/free.json" "$d/pad.json"
python3 -m robotics_harness core --contact-pair "$d/free.json" "$d/free.json"
```

The first replay finds 0.94 mm less travel and a 1.38 N change in sensor Z.
The second exits 1: replaying the free trial twice must not pass.
[Experiment, failure modes and evaluation rubric](docs/intrinsic-core.md#recorded-admittance-experiment).

**Find what explains a robotics failure. Test it, review it, and leave enough evidence for someone else to pick up.**

Robotics Harness gives your coding agent an investigation workspace, five specialist roles, offline diagnostics, a reproducible experiment runner, and an interactive evidence console. It works with one agent or a team, using local project records and your choice of simulator.

![Evidence console showing matched mobile localization holdouts, observed metrics, attempt history, and verification status](docs/images/evidence-console.png)

## Run an investigation in one command

From this checkout with Python 3.11 or newer on Linux or macOS:

```sh
python3 -m robotics_harness demo ./mobile-lab --case mobile
```

Open `mobile-lab/evidence.html` in your browser. Two turning routes discriminate clock offset from translation error. A straight-motion control leaves the entire clock-offset range plausible. Try `--case contact` in another workspace for frame bias and outcome evidence, or install the dynamics extra for a headless MuJoCo bench.

| Showcase | Question | Evidence |
| --- | --- | --- |
| [Mobile localization](examples/mobile/README.md) | Do timing, translation, or noise explain the disagreement? | Matched holdouts, an ambiguity control, and a four-pair study. |
| [Contact replay](examples/contact/README.md) | Will more observations fix a frame bias? Which event proves the simulated outcome? | Held-out fiducials, repeat comparisons, and observer events with run and target identity. |
| [MuJoCo dynamics](examples/dynamics/README.md) | Does flywheel lag come from joint drag or reduced motor torque? | Independent reference traces, fixed model fits, and an unpowered coast that discriminates the faults. |

## Connect your coding agent

Install the CLI in your environment, or prefix checkout commands with `python3 -m robotics_harness`.

```sh
uv tool install .
robotics-harness setup ./your-workspace
robotics-harness setup ./your-workspace --apply
robotics-harness team profiles
```

`setup` previews the exact workspace files and their digests. Codex setup installs a project skill and five native roles for planning, experiment design, diagnosis, independent evidence review, and safety scoping. Use `--client claude` to install the same roles and skill for Claude Code, or `--client generic` for the portable skill alone. The optional MCP server exposes typed read-only tools for a single project. [Installation and MCP](docs/integrations.md) · [Specialist workflow](docs/specialists.md)

> Use the robotics harness on this project. The odometry and position fixes agree on straight segments and disagree during turns. Write down what would distinguish timestamp error from calibration error. Propose the cheapest controlled check, route the useful work, and bring me the verified observations and next unresolved question.

## Bring your own problem

| Start here | Use it to |
| --- | --- |
| `workflow` and `workflow frames` | Discover investigation recipes and the roles and checks they call for. |
| `discover` | Map sources, terminology and unknowns in an unfamiliar domain before proposing a decisive test. |
| `artifact` | Inspect expanded URDF topology and rosbag2 indexes or metadata offline. |
| `init` and `inspect` | Record the success criterion, inspect transform closure, and find timestamp defects or candidate stalls in offline logs. |
| `prepare`, `run`, and `verify` | Freeze input bytes, run a reviewed adapter within its budget, and verify the result and its scope. |
| `study` | Register baseline and candidate arms with matching seeds, resume bounded batches, and assess effect only with verified, comparable pairs. |
| `capability` | Turn a verified engineering failure into a tested, reusable workflow improvement. |
| `team` and `note` | Route tasks with leases and evidence references, independently review claims, and supersede outdated conclusions. |
| `report` | Open a self-contained audit of a project in the browser, with an explicit share-safe view. |

[Operator guide](docs/operator-guide.md) · [Execution controls](docs/execution-controls.md) · [Capability improvement](docs/capability-improvement.md) · [Domain discovery](docs/domain-discovery.md) · [Benchmarks](docs/benchmarking.md) · [Diagnostics and studies](docs/diagnostics-and-studies.md) · [Evidence console](docs/evidence-console.md) · [Architecture](docs/architecture.md) · [Comparison with REA](docs/comparison.md)

Execution covers reviewed offline and simulation adapters with OS-limited permissions. Hardware evidence can be recorded with its source and operator attestation. Physical actuation and safety authority remain with the operator's system. See the [validation record](docs/validation-v1.md) for measured coverage and open items.

The harness is available under the [MIT License](LICENSE). Examples use synthetic inputs and recorded simulation traces. Keep your own project records, hardware traces, and operator evidence in an access-controlled workspace.
