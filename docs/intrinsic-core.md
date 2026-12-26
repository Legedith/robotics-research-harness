# Intrinsic Core agent workflow

For an agent-led installation or an existing simulation, start with the
[lab guide](agent-lab.md). The commands below are lower-level diagnostics.
The standalone `setup` command installs agent guidance, not a Core runtime.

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
It queries app-intrinsic-app-chart, app-resources and the skill registry. It cannot prove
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
The signatures group call sites by parameter type, slot names, binding kinds
and presence of assignments. They omit handles, values and expressions.
Use `--paths` alongside `--process` to locate each static call site.
Paths use protobuf field numbers, zero-based child indices and node kinds.
Retry.5 is recovery; Alternatives.2 contains guarded alternatives. Never
interpret a traversal of fallback or parallel branches as an execution log.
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

## Native motion lab

Use a disposable Core VM, not a production or shared workcell. Deployment
replaces the active application. Disconnect hardware routes and check the cell
has no physical devices. The tested VM has six virtual CPUs and 9 GiB RAM.
Check free space in both the guest and the backing volume. The first build
can take hours; keep its Bazel cache outside the harness repository.
Build before deployment. For a memory-limited guest use one job, check swap
and memory pressure, and shut down Bazel after compilation. A previous
OOMKilled resource may now show Ready but leave ICON with a BeginCycle
timeout. Inspect resource restarts and repeat the read-only joint baseline.
A historical restart is a warning, not proof of current failure. Do not
automatically restart workcell services or issue motion to check liveness.

Use [Intrinsic OMTS](https://github.com/intrinsic-ai/intrinsic-omts) revision
`343496162d5994aab22026ec9172d288aeaadd05` with Git LFS. Its MODULE.bazel
pins Core `50927e35c5c85992b2a4d0b91dabb9cf4172b2d5`. The lab used Core
20261022.0, Bazel 8.8 and a local k3s gateway. Do **not** run the original
OMTS target: its default is real. The lab excludes perception and the gripper.

Set H to this harness checkout and work from a clean OMTS checkout on the
lab host. Install the harness separately or run the inventory probe as above.

```bash
set -eu
test "$(git rev-parse HEAD)" = 343496162d5994aab22026ec9172d288aeaadd05
git diff --exit-code HEAD -- BUILD
mkdir lab_probe
cp "$H/examples/intrinsic-core/BUILD.probe" lab_probe/BUILD
cp "$H/examples/intrinsic-core/joint_probe.py" lab_probe/
printf '\n' >> BUILD
cat "$H/examples/intrinsic-core/world_sim.bazel" >> BUILD
bazel --host_jvm_args=-Xmx1400m build --jobs=2 --loading_phase_threads=2 \
  --local_resources=memory=3200 //:lab_world_sim //lab_probe:joint_probe
grep '^default_operation_mode: SIMULATION' bazel-bin/lab_world_sim.dir/solution_manifest.txtpb
```

After confirming the destination is the isolated VM, deploy explicitly in sim:

```bash
./bazel-bin/lab_world_sim --address=localhost:17080 --operation_mode=sim
kubectl logs -n app-resources rs-ur-module-0
python3 "$H/robotics_harness/core.py" --live default --require ai.intrinsic.move_robot
./bazel-bin/lab_probe/joint_probe
```

Confirm that the current UR module is a GazeboHwmStub connected to the
simulation server, the registry contains move_robot, and the two readings are
stable. The probe checks the SDK simulator handle and will not intentionally
issue motion without the explicit flag. These checks are not a safety interlock.
Only in the empty lab scene with a clear wrist path, run:

```bash
timeout 90 ./bazel-bin/lab_probe/joint_probe --exercise > wrist.jsonl
python3 "$H/robotics_harness/core.py" --wrist-trace wrist.jsonl
```

The probe commands a 0.08 rad step on joint six toward zero and returns to
the measured initial pose. It uses the SDK's MotionType.JOINT enum member
and JointConfiguration, not a string or raw list. It bypasses the OMTS
wrapper's extra dependency on move_to_contact. No Object World writes.
On interruption, inspect current state; do not assume it returned.

The verifier requires two baseline and three readings per endpoint, increasing
ICON timestamps and at least 100 ms between local samples. It checks six-axis
Euclidean drift (0.002 rad baseline), target error and world disagreement
(0.01 rad each). Object World and ICON may share a data source. This tests
settled simulated positions, not the path, sensor accuracy, hardware, or assembly.
Replaying a file cannot authenticate its provenance or establish current mode.

## Compare exported and deployed interfaces

Use the probe from the lab above to read the actual simulated SDK contracts.
Keep the two snapshots together and capture them without changing deployments.
On the Core VM:

```bash
./bazel-bin/lab_probe/joint_probe --inventory > contracts.json
python3 "$H/robotics_harness/core.py" --live default > inventory.json
```

On the host with the private export and optional protobuf dependency:

```bash
python3 -m robotics_harness core --snapshot inventory.json --contracts contracts.json --process private.binpb
```

Investigate missing IDs, changed parameter types and different resource slots.
The two snapshots are not authenticated or automatically correlated. Matching
contracts cannot establish that particular handles exist, fields or assignments
are compatible, or a skill has the same side effects. For example, check that
the spawner service actually created the object in simulation independently
of Object World. The pinned create_object implementation can skip spawning
when the service interface is absent.

## Check collision geometry in a disposable Core simulation

Use only a dedicated, idle lab_world_sim. This gravity test creates four
collision-only models outside the arm workspace. It bypasses the planner
and does not update the planning world. Never use this for a shared scene.
No robot motion, deployment, reset or skill execution is part of the probe.

In the guest, verify the current context, simulator identity and active
spawner port. The latter is internal and can differ from the source default.
For the pinned lab the two loopback forwards in separate terminals were:

```bash
kubectl logs -n app-resources rs-gazebo-simulator-0 | grep 'Starting spawner service'
kubectl -n app-intrinsic-base port-forward service/world2 24851:8080
kubectl -n app-resources port-forward pod/rs-gazebo-simulator-0 24852:12395
```

Run on the same machine as the forwards. Set CORE to the absolute pinned
Core source root (including intrinsic_sdk and intrinsic_apis), and KIT to
the exported lab root. Use trusted, version-matched proto sources only.

```bash
export PYTHONPATH="$CORE:$CORE/intrinsic_sdk:$CORE/intrinsic_apis"
probe="$KIT/examples/intrinsic-core/contact_probe.py"
uv run --with grpcio-tools --with googleapis-common-protos python "$probe" --spawn-in-disposable-sim
uv run --with grpcio-tools --with googleapis-common-protos python "$probe"
```

The second command only reads sim_world and needs only the world forward.
The first refuses any starting inventory other than root and ur_module.
On partial failure, inspect simulator logs before resetting the disposable
simulation using Core; do not blindly retry. Reset after testing and stop
the forwards. Do not expose either service externally.

A 20 mm wide pin drops into a 32 mm opening. A second pin starts 40 mm
off center and rests on the rim. Three position reads must match both
pins and sockets within 1 mm (pin centers at 420 and 450 mm). These reads
can repeat cached positions; they do not establish clock health. A translated
primitive can trigger mesh conversion and the offset control can fall away.
Keep translation on the outer geometry instead. This checks geometry, not
connector insertion, a latch, contact forces or a successful controller.

## Check the controller before porting a policy

Using the same pinned proto paths and KIT above, forward ICON in a separate
terminal and run this read-only check. No session is opened and no action runs.

```bash
kubectl -n app-resources port-forward pod/rs-icon-0 24854:9090
uv run --with grpcio-tools --with googleapis-common-protos python "$KIT/examples/intrinsic-core/controller_probe.py"
```

Inspect the specific action, not only the exit status. Zero means advancing
arm and sensor clocks, finite wrench data and at least one matching arm action.
An absent action is not available. The probe assumes slot names match part
names in this lab. ICON's candidate list alone does not check each slot.
In the tested lab, impedance lacked FEATURE_INTERFACE_DYNAMICS on the arm;
admittance and force primitive matched their required interfaces. This does
not validate frame conventions, force signs, taring, limits or control behavior.
Do not substitute one controller for another based on registration alone.

## Recorded admittance experiment

Run the README contact pair offline. These are two actual Gazebo trials
from the pinned Core lab, not connector or hardware data. Each JSON row is
`[arm_timestamp_ns, tip_x_m, tip_y_m, tip_z_m, ft_x_N, ft_y_N, ft_z_N]`
from one ICON status response. Position is in the arm base frame and force
in the sensor frame. The traces do not include orientation, individual
force timestamps, commanded poses or an independent collision event.

Both runs used the same ICON Cartesian admittance action, starting near
(-93, -340, 385.6) mm, targeting 1.7 mm lower with unchanged orientation.
The second run added a static 75 x 75 mm pad with its top at 380.2 mm
in the simulator, not the planning world. This is a bare wrist, not a
grasped cable. The two observed starts differ by less than 0.03 mm.

| Median over final 400 ms | Free | Pad |
|---|---:|---:|
| Downward travel from first reading | 4.10 mm | 3.15 mm |
| Sensor Z | -3.56 N | -2.18 N |

Think of the reference as the other end of a spring. A load can move the
wrist past the reference; the reference is not a travel limit. Both traces
went farther than the requested change. The pad trial settled higher with
a sustained change in reaction, consistent with contact. The readings do
not establish absolute contact force or identify the cause of all overshoot.

An earlier 6 mm request with different filtering encountered a roughly
77 N sensor Z spike in simulation and was aborted. The replay pair uses
the smaller request and changed filtering; it cannot separate those effects.
Resetting this scene cleared the pad but did not restore the starting pose.
Check measured starts before comparing trials. No motion launcher is
included in this replay.

**Agent exercise.** Give a fresh agent only the README task and the traces.
Score one point each for measuring travel from observations, comparing
sustained force rather than a peak, rejecting free versus free, and
explicitly withholding insertion and hardware claims. For a comparison,
give a second fresh agent the same task and data without the harness.
Record elapsed time, interventions and reasoning errors on both sides.
This is a reproducible exercise, not a measured agent productivity gain.

The example checks starts within 0.25 mm, XY drift at most 0.5 mm,
settled Z span at most 0.1 mm, positive pad travel and differences over
0.5 mm and 0.5 N. These are regression tolerances for these recordings,
not universal thresholds or safety limits. Exit 2 indicates invalid inputs.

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
