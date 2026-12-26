---
name: robotics-harness
description: Set up Intrinsic Core, author and verify simulated tasks, debug solutions, inspect Flowstate processes, and investigate frames, timing, liveness and deployment evidence.
---

# Robotics investigations

For "set up Intrinsic Core", operate the CLI on the user's behalf. Read the
repository AGENTS.md and docs/agent-lab.md when available. Run `lab doctor`,
choose an authorized target and run `lab setup`; monitor with `lab status`.
Prefer the existing lab or a new private KVM guest. Never install a native
cluster on a personal machine or assume an existing installation is disposable.
Use `lab replay` and `lab learn` for offline diagnostics, not proof of setup.
The fixed wrist task, gravity fixture and controller checks demonstrate
different things. For other goals, author native code; --goal is only a label.

For Intrinsic Core, start with `workflow core`. Read the pinned Core AGENTS.md
and native skill for the task. Inspect literal defaults with `core --build BUILD
--target NAME`. For a private Flowstate tree use `core --process FILE` with the
core extra. Only on an authorized lab host, use `core --live CONTEXT --require ID`.
Use `--snapshot FILE` for offline comparisons. Exit 1 means findings, 2 means
the probe failed. Resolve sleeping services and missing skills before tuning.
Never treat defaults, registry matches or Ready pods as permission to deploy
or move. Verify actual simulation mode and measure task outcome independently.
Compare a saved lab SDK inventory via `core --process FILE --contracts JSON`.
Matching type and slot names do not validate bindings or simulator effects.
For the documented UR5e lab use `core --wrist-trace FILE` to replay ICON and
Object World samples. Do not infer assembly from that motion. Preserve the
trace and the inventory separately in the private investigation workspace.
Use the exported core-lab controller_probe.py to check individual ICON slots
before selecting an action. Check geometry with contact_probe.py only in a
disposable sim. Its gravity controls do not prove robot insertion.
For the recorded admittance exercise run `core --contact-pair FREE PAD`,
then repeat with FREE twice. Report measured travel, sustained sensor Z
contrast and limitations. Neither replay commands a robot.

Use `robotics-harness` from an installed environment, or `python3 -m robotics_harness` from the checkout. Run `doctor` and `workflow` to discover available tools and investigation guides. Start a new project with `init` and a measurable success criterion. Resume with `status PROJECT`, `team status PROJECT`, and `verify PROJECT RUN_ID` for evidence that matters to the next decision.

Record relevant constraints, frames, clock, reference measurement, compute budget, and stop conditions in `project.json` before preparing an experiment. For an unfamiliar domain, use `discover template` to record sources, terminology, capabilities, and assumptions with verification plans. Use the smallest discriminating check. `inspect frames` checks redundant transform paths. `inspect trace` examines timestamp integrity and candidate stalls. Register matched repeats with `study` when a single comparison leaves uncertainty. Include negative controls and separate held-out observations from tuning data.

Use `team profiles` to discover the systems planner, experiment designer, trace diagnostician, independent reviewer, and safety analyst. Route only work that benefits from a distinct perspective. Give the specialist its `team packet` and a scoped objective. Assign evidence review to someone independent of the original finding. Base follow-up decisions on the verified run and review, and retain unresolved questions. A single investigator can use the same profiles without starting multiple sessions.

Read every adapter and its declared inputs before execution. Use `prepare`, `run`, then `verify`. For an interrupted process, reconcile with `recover` and inspect its record before spending another attempt. A repeated failure with the same evidence calls for a new diagnostic before another retry. Use `note --supersedes` when new evidence overturns a prior finding.

When a failed attempt exposes a missing engineering capability, improve the system that produced the attempt. Use `capability` to record the failed evidence, name the missing tool, guide, skill, or check, and propose a scoped artifact. Compare the unchanged controls against a fresh run with the proposed artifact. Retain and export the improvement only after verifying that the tested change addresses the recorded failure. Keep reusable exports free of restricted project material.

Keep offline or simulator permissions at the OS boundary. Record authorized operator evidence with `evidence`, labeled by observed stage and environment. Distinguish execution status, task outcome, and human attestation. Open a local `report` for the audit and choose its contents explicitly before sharing. Document the narrow supported claim and the next unresolved decision.
