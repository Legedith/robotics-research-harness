# Intrinsic Core agent workflow

From a checkout, use Python 3.11+ and preview the workspace changes before
adding `--apply`. Replace `codex` with `claude` for Claude Code.

```bash
python3 -m robotics_harness setup /path/to/workspace --client codex
python3 -m robotics_harness workflow core
python3 -m robotics_harness core --build /path/to/BUILD --target minimal_sim
```

Ask your agent: "Inspect this simulated Core solution and the required skills.
Report declarations, observed runtime state, unresolved dependencies and the
smallest next test. Do not deploy, execute a process or move hardware."

On the **authorized local Core machine** inspect `kubectl config get-contexts`.
Use the context name, not a node name. Confirm both endpoints belong to the
same lab. The probe requires loopback Kubernetes and inctl localhost:17080.
It queries app-intrinsic-app-chart and the skill registry. It cannot prove
the endpoints share an identity. Use trusted CLI tools and kubeconfig only.

```bash
python3 -m robotics_harness core --live default --require ai.intrinsic.move_robot > inventory.json
python3 -m robotics_harness core --snapshot inventory.json --require ai.intrinsic.move_robot
```

When Core runs inside a VM, the probe needs only Python on the guest plus
the two native CLIs. Keep the export on the host:

```bash
ssh lab 'python3 - --live default' < robotics_harness/core.py > inventory.json
python3 -m robotics_harness core --snapshot inventory.json --process private.binpb
```

Install the optional `.[core]` extra in a dedicated environment for binary
inspection. Input is a serialized BehaviorTree, not a process asset bundle.
Static call sites include alternatives and recovery branches; one loop body
counts once. Identical Python bodies are grouped by exact content, never run.
Static import names are reported, not checked for availability. Review every
call site's parameters even when bodies match. Embedded code, resources, parameter compatibility, dynamic calls
and runtime-selected paths require separate review. IDs are not version checks.
Do not publish snapshots, exports or private skill names without approval.

Exit 0 means no issue in the requested checks, 1 means findings, 2 means an
input or probe failure. Preserve JSON even on exit 1. A BUILD file is parsed
as syntax, not evaluated: only top-level literal intrinsic_solution declarations
are visible. Use a target name to check its default. A replay is historical.
None of these checks proves deployment, simulation mode, motion or task success.

When a service is sleeping, inspect deployment before tuning controllers.
If a required skill is absent, compare its manifest ID to the loaded registry.
If the probe itself failed, fix its context, connectivity or schema first.
For a new experiment, initialize a private project, retain reports with
`evidence`, and compare independent observations before and after one change.

## Development plan

Goal: take a developer from an unfamiliar Core checkout to a verified simulated
task. Use Core's version-matched native skills for authoring; add evidence and
decision-making where a successful command is not proof of a working robot.

1. Inventory native capabilities and establish a reproducible baseline.
2. Inspect a solution and runtime without deploying. Distinguish a healthy
   cluster from sleeping services, missing skills and unknown runtime mode.
3. Expose the workflow in the installed agent skill, with an offline control
   and a live test against the minimal simulated workcell.
4. Build the minimal solution, verify simulation configuration separately,
   then validate motion from independent joint observations. Do not infer
   motion from Executive success.
5. Inventory a Flowstate process and map required skills, resources, frames,
   controller interfaces and private dependencies. Reproduce one handoff
   before attempting cable insertion. Keep private exports outside this repo.
6. Benchmark fresh agents with and without the harness on matched failures.
   Record time, interventions and unsupported conclusions, including losses.

The pinned Core checkout already supplies guidance for concepts, APIs, Bazel,
debugging, robot motion, service and skill authoring, and solution building.
Do not copy those skills, install another agent runtime or grant hardware access.
Use the existing roles, experiment store, evidence reports and capability loop.
