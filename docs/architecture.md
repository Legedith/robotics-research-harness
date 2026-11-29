# Architecture and decision tests

The harness supports a person and an existing coding agent who need to investigate an unfamiliar robotics problem with limited compute. Its minimum job is to preserve the reasoning that guides the next experiment, identify the exact prepared inputs, and let the operator check what happened after a restart.

## Components and guarantees

| Component | Role |
| --- | --- |
| Project | `project.json` captures the task and success definition. The project-local `.harness/` holds SQLite records and run files. Copy the complete project with the runner idle when moving an investigation. |
| Experiment specification | Registers the question, hypothesis, comparison, stopping rule, environment, execution contract, attempt limit, and metric expectation. Preparation freezes the canonical specification and declared input files. |
| Attempt | Runs a trusted adapter with an argument vector in a fresh working directory containing the prepared inputs. A project permits one active attempt at a time. Attempt records distinguish process status from the expectation verdict. |
| Verification | Reads attempt evidence and checks its identity and integrity. The metric and verdict apply to the declared environment and assumption set. The operator reviews calibration, controls, metric validity, and alternative explanations. |
| Notes | Capture observations, hypotheses, decisions, failures, and conclusions. Optional run references and supersession links keep supporting evidence and previous reasoning inspectable. |
| External evidence | Preserves separately supplied artifacts and claims about stages beyond the runner. A recorded artifact establishes what was supplied, with claim strength determined by its source and content. |

An attempt record links its result to the prepared run and the specific execution. A fresh working directory rules out a previous attempt’s `result.json` as the current result. Preserve the attempt and its failure evidence when retrying. Recovery reconciles stale state. An explicit retry consumes the remaining budget. Any valid evaluation ends retries, even when the measured result misses its threshold. Prepare a changed experiment when changing declared inputs or configuration.

SQLite provides transactional project state. Captured run files provide durable artifacts for independent checks, subject to the integrity verification. The operator controls the files, the permissions, and the trusted adapter. The runner creates a direct subprocess without a shell and exposes an offline or simulation environment label. OS isolation and credentials determine what that subprocess can access. Physical execution requires a separate, authorized system and safety process.

## How evidence supports a claim

Map each claim to the narrowest stage supported by the evidence. A target can store one artifact while its runtime has a different artifact loaded. Keep the source, target, and observation identities distinct even when a platform combines stages in one action.

| Stage | Evidence that supports it |
| --- | --- |
| `source` | Named source revision or captured source snapshot and its digest. |
| `built` | Build record and the produced artifact’s identity. |
| `persisted` | Fresh read-back that identifies which candidate the target stored. |
| `loaded` | Observation of what the runtime loaded, with any normalization documented. |
| `executed` | Run identity and telemetry that show the candidate started or executed. |
| `outcome` | Independent measurement for the task criterion and the declared environment. |
| `committed` | Fresh evidence that the intended version is durable or committed in the deployment system. |

Exact required stages depend on the platform. The runner performs offline or simulation attempts and accepts separate evidence for stages that other tools or people observed.

Identify the software revision, input and output digests, environment, time, run and attempt wherever available. For simulator-dependent work add the simulator and asset versions, randomness controls, clock, frames, and calibration when they matter. For a deployment claim, retain the actual target read-back and the previous known artifact so an authorized operator can compare state and decide on rollback using the target’s own procedures. If the evaluator or source changes, register the change and repeat the comparison under the new identity.

## Design decisions and falsification tests

The synthetic examples test selected design decisions. The remaining checks are conditions for revisiting the design.

| Question | Design decision | What would make us revisit it |
| --- | --- | --- |
| Problem intake | Capture task and success first. Use a scoped note for environment, sensors, frames, dynamics, constraints, and assumptions relevant to the decision. Consult primary documents for definitions, ask the operator about inaccessible physical facts, inspect a baseline for current behavior, and run a focused test for empirical uncertainty. | A new agent misses a frame, units, or fixture constraint and proposes the wrong experiment despite reading the project and notes. Test whether a structured intake field would prevent the error. |
| Workspace and tooling | Use `doctor` for the local CLI, and use a cheap trusted adapter run to check the actual toolchain. Reuse simulator or platform tools through an adapter, with platform-specific packaging and algorithms kept in their own projects. | The CLI passes `doctor` but a new researcher cannot diagnose a missing simulator, incompatible binary, or unwritable workspace from the recorded evidence. Add the narrow dependency probe that would have caught the failure. |
| Scientific investigation | Register a hypothesis, baseline or control, metric, threshold, and stop condition. Test a known reference or specific perturbation before interpreting variation across repeated trials. | A planted frame bias or confounded baseline survives the proposed test and the investigation concludes that more samples will fix it. Add a discriminating control and test whether the conclusion changes. |
| Throughput and resources | Start with one agent and a small attempt budget. Prefer fixture checks, short replay, or a reduced simulation before a costly full run. Compare the evidence gain per elapsed minute, model usage when available, and number of redundant reruns. | Repeated representative runs show that queuing, batching, selective model routing, parallelism, or identity-checked caching saves enough elapsed time or compute to offset the extra setup and recovery cost. |
| Knowledge and continuity | Keep durable notes tied to runs, record contradictions and superseding evidence, and retain claims at their original evidence strength. | A fresh agent cannot locate an unresolved uncertainty, identify a superseded claim, or resume the next experiment using local records. Try narrower search or indexing only after observing how discovery failed. |
| Execution and verification | Freeze inputs and compare declared results deterministically. Use human review for the experiment’s meaning and external observations for physical outcomes. | Tampered inputs, stale results, missing evaluator output, or a different attempt satisfy verification. Treat any such result as a release blocker and add an adversarial regression test. |
| Diagnosis and progress | Record symptoms, candidate causes, observed stop conditions, and residual uncertainty. Inspect the failed attempt and validate a focused diagnostic before spending another attempt. | The workflow repeatedly runs the same stalled case with no new observation, or the failure record cannot distinguish a timeout, bad input, missing metric, and negative measurement. |
| Human judgment and safety | The CLI’s execution scope is offline or simulation, with operator-approved adapter access enforced by the OS. Record the accepted constraints and stop conditions with the project. | A proposed workflow depends on live credentials or exposes an actuator path to a replay. Stop that workflow and test isolation before resuming offline work. A future hardware integration requires separate authorization and safety engineering. |
| Generalization and usability | Exercise contact-event verification and mobile-robot localization with one CLI contract. Keep agent guidance optional and use project-local scripts or tools as adapters. | A fresh user requires the platform-specific vocabulary, a particular model, or a core code edit to run the second example or add a new adapter. Measure time to first verified run in a clean checkout. |

## Comparables and integration choices

- **Reverse Engineer Anything** offers local CLI and MCP access, an investigation skill, and evidence records tied to artifact and tool identity. Its worked example follows a disputed observation to source evidence and an independently checked behavior comparison. The upstream is `morluto/rea` under MIT at the inspected revision. Its providers and bundled dependencies have separate terms. The robotics harness uses scoped evidence, an independently callable CLI, and worked examples as design patterns. [Upstream](https://github.com/morluto/rea) · [Pinned license](https://github.com/morluto/rea/blob/4dafa3a58e0b7d023798bc669142be0b3f259b43/LICENSE) · [Evidence guide](https://github.com/morluto/rea/blob/main/docs/getting-started/cli.md) · [Showcase](https://rea.tools/showcase/dx-ball/)
- **Sakana AI Scientist v3** demonstrates captured task inputs, phase budgets, candidate freezing before final evaluation, and structured event logs. Its parallel investigation lacks resume support, and its agent backend uses broad tool permissions. Bounded serial attempts and explicit restarts let the harness test recovery with minimal coordination cost. [Usage guide](https://github.com/SakanaAI/AI-Scientist-v3/blob/main/docs/usage.md)
- **DVC** compares tracked experiment parameters and metrics and reuses work when declared dependencies match. An adopter with an existing data pipeline can use it inside an adapter. Integrated caching warrants testing only where identity includes every material input. [Experiments](https://doc.dvc.org/user-guide/experiment-management/running-experiments) · [Run cache](https://doc.dvc.org/user-guide/pipelines/run-cache)
- **LangGraph** provides checkpointed workflows and human interrupts. Nodes can restart from the beginning, so resumable orchestration still needs reconciliation and a repeat-safe contract for side effects. The harness keeps experiment recovery and specialist leases in project-local records. [Persistence](https://docs.langchain.com/oss/python/langgraph/persistence) · [Interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts)
- **Rosbag2**, **ros2_control**, and **RobotPerf** already support robot-specific recording, mock-hardware checks, and performance benchmarks. A simulator or replay adapter can preserve the source tool versions and output their relevant evidence. Run replay in an isolated graph and use mock measurements within their idealized scope. [Rosbag2](https://github.com/ros2/rosbag2) · [Mock components](https://control.ros.org/lyrical/doc/ros2_control/hardware_interface/doc/mock_components_userdoc.html) · [RobotPerf](https://github.com/robotperf/benchmarks/blob/main/benchmarks/README.md)
- **Workflow Run RO-Crate** provides an export vocabulary for tool, inputs, and results, including the difference between planning and observed execution. An export should always include status explicitly, since the profile interprets missing status as successful process completion. Add an export when there is a consumer for it. [Process Run Crate](https://w3id.org/ro/wfrun/process/0.6)

Project instructions and the optional Agent Skill give the agent just-in-time guidance and a way to discover the CLI. Skills keep setup light through progressive disclosure. MCP adds typed tool discovery for clients that need it, at the cost of a server and configuration surface. The 1.0 release includes a project-bound, read-only MCP server for discovery and evidence inspection. Tool permissions remain enforced at execution boundaries. [Agent Skills](https://agentskills.io/specification#progressive-disclosure) · [MCP tool specification](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)

## Adoption and next decision points

The minimum useful version supports a local project, one prepared adapter, deterministic verification, and a handoff another session can resume. The built-in examples cover synthetic replay, mobile localization and optional headless MuJoCo. Version 1.0 adds specialist coordination, paired studies and an evidence console. Use this version to test whether a new researcher identifies the right control, reaches a verified run, and can explain the next decision from durable records.

For a broader evaluation, add a real simulator adapter, a fresh-user handoff exercise, and a measured comparison with a manual experiment log. Track time to first usable result, duplicate attempts, recovery success, and whether a reader locates the correct artifact and evidence level. A repeatable bottleneck can justify an optional addition such as a run queue, provenance export, or cache for deterministic computations. Keep existing simulators and data tools responsible for their own domain functions.
