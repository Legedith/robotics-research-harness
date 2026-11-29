# Specialist investigations

Use `robotics-harness team` to coordinate local specialist work around the same project, evidence, and stopping conditions. The coordinator stores assignments, findings, and independent reviews in `.harness/team.sqlite3`. Each assignment can go to a person, a separate agent session, or a native subagent. The host decides who runs the work and applies its existing tool permissions.

| Route | Profile | Assignment |
| --- | --- | --- |
| `plan` | `robotics-systems` | Turn the task into a measurable question with a baseline, assumptions, and stop conditions. |
| `experiment` | `robotics-experiment` | Design a bounded test or report a run against its registered metric, comparator, and threshold. |
| `diagnosis` | `robotics-diagnosis` | Trace the first supported discrepancy and propose a diagnostic that distinguishes plausible causes. |
| `review` | `robotics-evidence-review` | Inspect a finding with fresh context, recheck source artifacts, and assess where the claim applies. |
| `safety` | `robotics-safety-scope` | Identify dependencies, stop conditions, operator decisions, and limits on what the experiment can establish. |

## Route, claim, and hand off

In an initialized project, route a narrow objective and use `--run` when the task depends on a specific prepared run. For a review, use `--finding ID`. The review inherits the original finding's run and intake.

```sh
robotics-harness team route "$PROJECT" --kind experiment --run "$RUN" \
  --objective "Report whether the synthetic contact fixture meets its registered criterion"
robotics-harness team claim "$PROJECT" "$TASK" --assignee experiment-worker --lease-seconds 900
robotics-harness team packet "$PROJECT" "$TASK" > handoff.json
```

Set `TASK` to the route response's `id`. The claim response includes `lease_token`, which the coordinator can retain while a specialist works from `handoff.json`. The packet contains the task, chosen profile, routed intake, scoped experiment plan, recent attempts and artifacts, notes, external evidence, and the report contract. Each record offers a reference that a report can cite. Run or intake changes are visible in the packet when applicable. Use `team packet "$PROJECT" "$TASK" --current` to include observations produced since the claim. The original claimed packet remains available for the life of that claim and after successful submission.

For Codex, install into the chosen workspace's project-scoped agent directory, then ask the parent in that workspace to delegate the packet explicitly to the indicated profile. Keep the prompt limited to the assignment and its packet. Profiles inherit the parent session's permissions and model defaults. [Codex custom agents](https://learn.chatgpt.com/docs/agent-configuration/subagents#custom-agents)

For Claude Code, run `robotics-harness setup WORKSPACE --client claude --apply`. From that workspace, ask Claude to use the named subagent, for example `robotics-diagnosis`, on the assignment and its handoff packet. The subagent returns the structured report and the parent submits it with the lease token. The role uses the parent model by default. [Claude Code custom subagents](https://code.claude.com/docs/en/sub-agents)

```sh
robotics-harness team install-profiles .codex/agents
robotics-harness team profiles
```

Installation preserves existing files and reports conflicting contents. A manual handoff uses the same packet and can be completed by a person or another agent host with no profile installation.

## Return and review findings

Write a JSON finding with `claim`, `summary`, `limitations`, and `references`. These are the major claim types.

- `hypothesis` records a possible explanation or proposal. References are optional.
- `observation` requires a project-local reference. Its interpretation is attributable to the specialist.
- `met` and `not_met` apply to experiment and diagnosis tasks with a scoped run. Cite its retained `result.json` from the matching attempt. The harness recomputes the run's integrity and checks the claimed verdict against the predeclared expectation.

The following report is for the included synthetic contact example after an evaluated attempt. Substitute its actual run ID and attempt number.

```json
{
  "claim": "met",
  "summary": "The synthetic contact fixture passed the registered failed_checks criterion.",
  "limitations": "The result applies to this offline fixture and its registered checks.",
  "references": [
    {"type": "attempt", "run_id": "<RUN>", "attempt": 1, "artifact": "result.json"}
  ]
}
```

```sh
robotics-harness team submit "$PROJECT" "$TASK" --lease "$LEASE" --report finding.json
robotics-harness team route "$PROJECT" --kind review --finding "$FINDING" \
  --objective "Check the captured result and assess the scope of the finding"
robotics-harness team claim "$PROJECT" "$REVIEW_TASK" --assignee independent-reviewer
robotics-harness team packet "$PROJECT" "$REVIEW_TASK" > review-handoff.json
```

Set `LEASE` to the claim's `lease_token`, `FINDING` to the submission response's `id`, and `REVIEW_TASK` to the new route's `id`. For a review, replace `claim` with `decision` and use `supported`, `needs_evidence`, or `rejected`. Submit it through the same command with the review task ID and its own lease. Use the same reference to support a reproduced metric proof. A supporting review must cite existing and unchanged evidence from the finding. The review checks the same captured outcome for a metric claim and records the basis as `verified_metric`. Supporting an observation records `reviewer_judgment`. A hypothesis stays a hypothesis until a separate observed finding exists. `needs_evidence` and `rejected` can explain missing or unusable evidence with an empty reference list.

Reference objects can also identify the routed intake (`{"type":"intake"}`), the frozen plan (`{"type":"plan","run_id":"<RUN>"}`), a note (`{"type":"note","id":1}`), or externally recorded evidence (`{"type":"evidence","id":"<EVIDENCE>"}`). Attempt references can omit `artifact` to cite the attempt's status or name `stdout.log` or `stderr.log` for captured logs. The coordinator checks that references belong to the assignment's scope. External evidence retains its operator-attestation designation. Every metric proof states the scope and expectation of the captured attempt. Specialist conclusions and reviews leave the underlying run records and project success condition intact.

Review tasks require an assignee label different from the original author's label. The operator or host is responsible for giving the review to a genuinely independent participant.

```sh
robotics-harness team status "$PROJECT"
robotics-harness team compare "$PROJECT" "$FIRST_FINDING" "$SECOND_FINDING"
```

Comparison shows each finding and its recorded reviews side by side, identifies shared evidence, and reports current reference or metric-proof problems. A later review can disagree with an earlier one, and both remain in the record.

## Interrupt and resume

A project supports four concurrent leases. Each lease lasts 900 seconds by default and accepts durations between 1 and 3600 seconds. An expired task can be claimed again. Reassignment returns an unfinished task to the queue for a fresh claim and token. Use `cancel` in place of `reassign` to close the task.

```sh
robotics-harness team pause "$PROJECT" --reason "Operator is checking the fixture assumptions"
robotics-harness team reassign "$PROJECT" "$TASK" --reason "A fresh diagnosis is needed"
robotics-harness team resume "$PROJECT"
```

Pause revokes open leases and blocks new routes, claims, and submissions. An already-running adapter or external agent follows the host's controls. Read commands stay available, and activity history records the reason for pause, reassignment, and cancellation. A completed assignment accepts an identical report and token as a retry without duplicating its finding or review.

Read-only integrations can call `robotics_harness.team.profiles()` for role definitions or `robotics_harness.team.team_status(project)` with an open `Project` for assignment state. Reading status on an existing experiment project creates no coordination database.
