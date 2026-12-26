# An agent-operated Intrinsic Core lab

Open this repository in a terminal-capable coding agent. Give it a task, not
a list of Kubernetes commands:

> Set up Intrinsic Core. Show me a measured movement, return to the starting
> state, and tell me what you could not verify.

The agent chooses and operates the tools. The harness supplies versioned
recipes, checkpoints and checks on what actually happened. It does not call a
model API. A user without an agent can run the same commands. From a checkout
use Python 3.11+ on Linux or macOS; replace `python3 -B -m robotics_harness`
with `robotics-harness` for an installed wheel.

## 1. Choose a target before installing

```sh
python3 -B -m robotics_harness lab doctor
python3 -B -m robotics_harness lab setup
python3 -B -m robotics_harness lab status
```

Use the same `--project /private/persistent/path` everywhere (default:
`.core-lab` relative to the current directory). Doctor previews the local
environment, not network connectivity or target readiness. It does not create
a project. Never create a guest on a filesystem that cannot enforce Unix
ownership, locks and private modes. Use a trusted, empty project directory.
Do not copy an existing project's credentials or run someone else's lab state.

| Path | How to select | What setup does |
| --- | --- | --- |
| Existing Core | `--backend existing` or `--ssh lab` | Inspects the loopback cluster and registry. Never installs or replaces a solution. |
| Private guest | `--backend vm` | Starts or resumes this project's QEMU guest, installs the lab inside it, deploys in simulation and verifies a wrist turn. |
| Fresh dedicated host | `--backend native --dedicated-sim` with optional `--ssh lab` | Installs on that host. This is a system change, **not** for a personal machine. |
| No runtime | `--backend offline` or `lab replay` | Checks recorded free and contact traces and rejects a duplicate trace. Does not install or contact Core. |

Auto reuses a bound local target. Supply the trusted SSH alias again for
a remote project; specify `--backend native` again for a managed remote host.
Otherwise it selects existing for an SSH destination or local `inctl`,
then a VM if feasible. An unrelated kubectl installation is not proof of Core.
Insufficient VM resources in auto mode produce an offline report with blockers
and a nonzero exit. An explicit VM request reports the blockers instead of
replaying. A failed installation never silently switches to another machine.

### Existing lab

```sh
python3 -B -m robotics_harness lab setup --ssh lab --check-only
python3 -B -m robotics_harness lab setup --ssh lab --dedicated-sim
```

The second command **moves a simulated wrist**. Only run it on an authorized,
dedicated, physically disconnected lab. Without that designation, stop at
inspection. Omit `--ssh lab` for a local Linux target. Use an already verified
SSH alias and noninteractive authentication. Optionally specify a trusted
`--ssh-config /path/to/config`. No host key enrollment or agent forwarding.
Supply `--context NAME` if the existing loopback cluster is not named default.
Use one dedicated lab account and one operator at a time.

Inspection needs Linux, Python 3.11+, kubectl and inctl on the target.
Motion needs the pinned UR5e OMTS lab, including `~/omts/bazel-bin`, its
`lab_world_sim` manifest, the built `lab_probe/joint_probe` SDK runfiles and
the empty two-world scene. See [manual build and checks](intrinsic-core.md).
This is deliberately not a generic runner for unreviewed workcells.

### New lab

A managed guest needs Linux x86-64, KVM access, 10.5 GiB available RAM,
104 GiB free on the project volume, QEMU, qemu-img, genisoimage, OpenSSH,
curl, gpgv and either the Ubuntu cloud image keyring or gpg. Doctor reports
missing prerequisites. On Ubuntu, with operator permission, typical packages
are `qemu-system-x86 qemu-utils genisoimage openssh-client curl gpgv gpg`.
KVM access may require a group change and a new session. Do not change the
host's groups, drivers, network or packages without permission.

The guest uses a signed Ubuntu 26.04 amd64 image, 6 vCPUs, 9 GiB RAM, a
96 GiB sparse disk, SSH on a loopback port and a pinned generated host key.
No physical devices or source tree are shared. Networking is **not air-gapped**:
the build needs outbound Internet. A guest service override blocks the example's
real robot address before k3s starts. The harness checks this route before
deployment and SDK access. This is not general network isolation.

Native setup requires an explicitly disposable Ubuntu 26.04 x86-64 machine
with no prior Kubernetes/Core installation, noninteractive sudo for its own
lab account, physically disconnected robot routes and ample disk (at least
60 GiB free in home, additional space for the runtime). It installs packages,
CLIs, a compatibility symlink, user Git LFS filters, K3s, group memberships and
Core services. It is not an uninstallable overlay on a workstation.

Both installation paths fetch external dependencies. The five stages are
dependencies, runtime, sources, build and deploy. The installer pins the Core
and OMTS revisions, checks downloaded tool and base archive digests, stages
the simulation target, builds with one Bazel job, checks the simulation
manifest and deploys explicitly with `--operation_mode=sim`. Allow hours for a
cold build. A passed test with stubbed installers is not a live cold build.

## 2. Verify the outcome

The service inventory is only a first gate. Before executing a trial we check
the cluster and four expected ready resources, primary image identities, Gazebo
stub logs, the simulator manifest, ICON clocks and named controller interfaces.
An action can be registered but incompatible with the arm. The report
distinguishes that from failure of an unrelated wrist task.

For the wrist, two fresh joint readings must be stable. The native probe checks
both worlds, the starting configuration and sensed positions against the
world. It runs a joint-space turn toward zero and a return. A separate checker
requires three samples per phase, forward timestamps, baseline drift at most
0.002 rad and turn, return and world errors at most 0.01 rad across the joint
vector. A successful Executive response alone does not pass.

- `inspected`: inventory only. `offline`: no live verification.
- `verified`: check **which** outcome. `motion_verified` and `geometry_verified`
  are different. Neither proves insertion or hardware readiness.
- `ready`: current baseline and runtime match a previously verified setup.
  The prior run ID is recorded. No fresh turn was made.
- `blocked` or `interrupted`: read issues, stage logs and next action.
  Exit 1 indicates findings; invalid arguments or CLI errors can return 2.
  `status` only reads the latest snapshot; its exit code does not certify readiness.

## 3. Try specific tasks

For an existing remote lab append the same `--ssh lab --dedicated-sim`
to **task** and **fixture**. For a native target repeat the native options.
The following live examples assume an already commissioned managed VM.

```sh
python3 -B -m robotics_harness lab author --radians 0.045
python3 -B -m robotics_harness lab task --radians 0.045
python3 -B -m robotics_harness lab fixture
python3 -B -m robotics_harness lab replay
python3 -B -m robotics_harness lab learn
```

- **Author:** exports editable Python and BUILD files under `task_directory`;
  no runtime needed. The recipe permits 0.025 through 0.08 rad.
- **Task:** generates the audited recipe again, not an arbitrary edited file.
  It requests a fresh trial even on a ready lab. Compare the measured delta
  and return error to the target, not just the exit code.
  Replay the run's raw joint rows independently with
  `python3 -B -m robotics_harness core --wrist-trace PATH_TO_RUN/wrist.jsonl --radians 0.045`.
  Use the requested angle, not an angle inferred from the measurements.
- **Fixture:** in the empty simulator only, spawns an aligned pin and an
  offset control over separate openings. Measures settled heights and resets
  the disposable scene. No arm command. A roughly 30 mm gap is a **gravity**
  comparison, not evidence that the wrist placed a connector.
- **Replay:** checks recorded depth and sensor contrast without Core.
- **Learn:** reproduces three false accepts in four synthetic controller
  cases, applies the real slot checker to the same inputs, verifies both runs
  and retains a scoped capability only if the regression passes. Its separate
  report lives under `.harness/lessons`. This scripted test is not a benchmark
  of agent productivity. See `docs/benchmarking.md` in the source checkout.

For a different task, `--goal` labels records; it does **not** translate text
to behavior. Ask the agent to inspect the matching Core APIs, generate native
sources in a separate working directory, and define positive and negative
controls. Use `workflow core`, `core-lab NEW_DIRECTORY`, and the
[Flowstate contract checks](intrinsic-core.md) before any supervised simulation.
A missing skill, missing controller interface and unsupported imported dependency
are different problems. Do not substitute a successful demo for the requested task.

## 4. Resume without duplicating an action

Use `lab status` in another terminal. Look in
`PROJECT/.harness/core/RUN_ID/` for state, stage logs, evidence, sources and
the final self-contained HTML report. These files and the guest keys are
private. The state includes paths and may contain environment details.
Keep them out of Git and never post raw logs containing credentials.

1. For an interrupted build, fix the cause and repeat the original setup
   command. Completed stages are checkpointed against the machine, target
   and installer identity. Only service inventory is polled during warmup.
   An ambiguous partial cluster install requires inspection, not a blind reinstall.
2. A motion or scene change is marked pending locally and on the target
   account. After an interruption, inspect the simulator, logs, world objects
   and any active tasks. Wait for or independently resolve any ongoing action.
   Never delete the markers to bypass recovery.
3. Only after that review, use `lab recover --run EXACT_PENDING_ID` with the
   same project and target flags. It checks runtime identity, clocks and a
   stable baseline before clearing the pending marker. It does not return
   the arm home, undo actions or execute the task again. Unexpected scenes,
   changed deployments or poses require operator review.
4. `lab stop` requests ACPI shutdown only of this project's identified VM.
   It keeps the disk and checkpoints. It never shuts down an existing lab
   or native host. Resume the guest with `lab setup`.
