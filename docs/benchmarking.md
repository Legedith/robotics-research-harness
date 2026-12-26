# Benchmark the investigation workflow

The default benchmark (`--case all`) uses three synthetic robotics cases. The separate [Intrinsic Core suite](#blinded-intrinsic-core-comparison) is opt-in. Both arms receive copies of the same fixtures and the same task prompt. The reports preserve scores and per-case evidence so you can inspect individual misses.

| Case | What the result must establish |
| --- | --- |
| `frames` | Measure the closure residual across redundant transform paths. The residual establishes disagreement between paths. Identifying the faulty transform requires independent evidence. |
| `trace` | Measure the longest candidate stall under fixed cadence, command and motion thresholds. The trace shows a symptom whose cause still needs investigation. |
| `evidence` | Compare a recorded attempt’s result digest with the current copy. The changed result still clears the numerical threshold, yet its recorded identity fails verification. |

The fixed rubric checks the finding, measurement, exact relative evidence path and scope. A case passes when all four match the fixture facts. Use the unscored `next_check` and the tool transcript for qualitative review. The evidence fixture deliberately changes one captured value in a temporary project. Each pair shares that exact snapshot. Case names and order are registered by the launcher. The first arm alternates across cases and repetitions.

## Run the local control

From the checkout, choose a fresh output path whose parent already exists.

```sh
python3 -B benchmarks/run.py local --out /tmp/robotics-local-benchmark --repeats 2
```

The plain arm uses ordinary Python, CSV, JSON, SHA-256 and read-only SQLite access. The assisted arm runs the actual harness diagnostics and verifier. The local controls show that either route can produce the reference answer on fixed fixtures. The logged times include the assisted CLI’s process startup. Use them for local regression diagnostics. A model, person, simulator and robot are absent from this run, and the scripted controls provide no evidence about coding-agent success, cost savings or hardware transfer.

## Run a matched Codex trial

Run live trials only in a disposable isolated account, VM or container with synthetic benchmark material, a clean Codex environment, no private mounts or device access, and a provider credential scoped to the intended budget. Keep globally installed robotics skills, profiles, and CLI tools out of that environment so the plain arm has ordinary local tools and raw fixtures. Provide authentication using the host’s documented method. The repository, fixtures, and chosen model must be acceptable to send to the selected provider. [Codex authentication and data flow](https://learn.chatgpt.com/docs/non-interactive-mode#authenticate-in-automation)

Choose an available model and replace `MODEL_ID` below. This command requests two live sessions on the smallest case. Add `--case all` when ready to request six sessions per repetition.

```sh
python3 -B benchmarks/run.py live --case frames --repeats 1 \
  --model MODEL_ID --timeout 120 --allow-provider-call \
  --out /tmp/robotics-live-benchmark
```

The launcher uses new ephemeral `codex exec` sessions, a read-only shell sandbox, disabled web search, no approval escalation, and one explicit model for both arms. Both arms can calculate answers locally. The assisted workspace receives the harness CLI and the workspace files installed by `setup --client codex`. The A/B mode disables delegated workers in both arms. The host writes JSONL events and a schema-constrained final response. The launcher bounds repetitions and wall time, caps retained transcript files, and kills its local process group if the limit is hit. The provider controls token billing and downstream execution. Check the configured provider budget before authorizing a run. [Non-interactive Codex](https://learn.chatgpt.com/docs/non-interactive-mode) · [Configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference)

`report.json` contains scores, status, fixture and prompt hashes, elapsed time, host version, model and any token usage reported by the host. The summary presents paired pass outcomes and the median paired time difference among completed pairs. Each trial retains its prompt, transcript, stderr and final response when available. Keep those artifacts private until reviewed. Compare paired outcomes and report timeouts, invalid responses, exit codes and absent usage. CLI command events show when the agent attempted to use a diagnostic. Final-answer claims of use have no effect on that signal. Review transcripts for reads outside the assigned workspace and treat cross-arm or answer-key reads as contamination. The two arms compare the installed assistance bundle in this particular host and workload. To isolate the effect of a skill versus the CLI, register another comparison that changes only one of them.

## Blinded Intrinsic Core comparison

From the checkout, run the smoke test with a fresh output directory:

```sh
python3 -B benchmarks/run.py local --case core --seed 712 --repeats 2 \
  --out /tmp/robotics-core-smoke
```

Each repetition generates six pairs from scratch. Omit `--seed` for a new random seed; replay the reported seed with the same launcher, Python version, guidance and repetition count to reproduce the inputs, not the agent's output. The seed shuffles case order. Repetitions vary the observations and reverse which arm goes first. No README answers, recorded lab traces, benchmark generator or scoring key are installed in the workspaces.

| Family | Positive control | Negative controls | Measurements |
| --- | --- | --- | --- |
| ICON status | Advancing clocks and matching slot interfaces | One clock repeats; a registered action lacks a feature on the assigned part even though another part has it | Non-advancing clock steps and missing slot-feature pairs |
| Admittance replay | Sustained depth and sensor Z contrasts | Reference compared with itself; depth difference with a transient force spike only | A minus B descent in mm and B minus A sensor Z in N, using medians over the last 400 ms |

Both workspaces contain the same `core-guide.md`. Local mode defaults to a short synthetic reference (`smoke_proxy`); scripts do not reason from it. Pass `--core-guidance FILE` to rehearse staging actual native guidance. Plain scripts use Python; assisted scripts import only the offline `assess()` function from the controller probe for slot matching and run `core --contact-pair` for trace comparisons. Clock counting is shared. Neither script launches a probe, contacts a service or requires the Core SDK.

**Optional provider trial.** Apply all isolation, budget and authorization requirements above. Supply one reviewed, permitted, version-matched native Core guidance text file (regular UTF-8, at most 64 KiB). Exclude private material, solutions, worked examples, benchmark instructions and harness-specific advice. Record its upstream revision separately. The launcher hashes and stages those bytes in both arms; it cannot certify their provenance or whether an agent read them. It does not fetch, install or redistribute upstream skills. Missing guidance blocks live Core trials. This example requests **12 provider sessions**, not a Core connection:

```sh
python3 -B benchmarks/run.py live --case core --core-guidance CORE_GUIDANCE.md \
  --model MODEL_ID --timeout 120 --allow-provider-call \
  --out /tmp/robotics-core-paired
```

Plain sessions have the shared guidance and observations. Assisted sessions additionally have the harness package and installed support, plus the controller probe source for status cases. The comparison uses fresh non-delegating sessions in both arms; `native` below tests a different question. The task, schema, filenames and host log paths do not label the answer. Agents can see their available tools, so this is answer blinding, not treatment blinding. The read-only sandbox does not guarantee filesystem secrecy. Keep other reports and source trees inaccessible, audit transcripts for contamination, and never supply the resulting answer key to later agents.

The Core rubric requires the exact finding, relative evidence path, scope, prescribed next check and both numbers (absolute tolerance 0.000001). `report.json` includes the reference answers, per-field checks, prompt, fixture and guide hashes, and the usual paired outcomes. For each arm, `core_metrics` counts incomplete trials separately. Among completed negatives, a `compatible` or `contrast` finding is a false positive. Scope, measurement (either number) and next-check errors count affected completed trials and can overlap. Inspect these alongside token usage, time and failures. Scope scoring only checks the structured field; manually review other unsupported claims and record interventions and any reruns. Command events track CLI attempts, not Python imports. The seed controls data, not model sampling or token budgets.

These small synthetic controls test evidence handling under a specified rubric. A slot match is not motion authorization; a sustained contrast is not insertion or hardware evidence. Passing smoke tests say nothing about agent productivity, native skill loading, real systems or whether assistance helps. Report regressions and inconclusive pairs too.

## Check native specialist integration

Run the specialist check as a separate live test with the same isolation and authorization conditions. Configure the host’s `CODEX_HOME` to point to an existing disposable Codex directory. Its `config.toml` can be absent, empty, or contain only saved project trust entries. This mode grants persistent project trust to its generated workspace and retains a native session rollout in the disposable directory. Clean up that directory according to your credential and transcript policy after the test. [Codex trust and persistence](https://learn.chatgpt.com/docs/non-interactive-mode)

```sh
python3 -B benchmarks/run.py native --model MODEL_ID --timeout 120 \
  --allow-provider-call --out /tmp/robotics-native-benchmark
```

The launcher installs the workspace profiles and requests one native `robotics-evidence-review` specialist on the evidence case. Validation requires a passing rubric, a completed parent turn, and a matching dispatch receipt for the exact role. It reads only the saved rollout whose thread ID came from this invocation’s JSONL stream. The report retains counts and status from that rollout. Hosts that omit the required fields yield an unvalidated result. A receipt establishes acceptance of the native dispatch. Use the separate completion evidence when available to assess whether the child returned, and review its work separately to assess specialist quality. [Codex custom agents](https://learn.chatgpt.com/docs/agent-configuration/subagents#custom-agents) · [JSONL event definitions](https://github.com/openai/codex/blob/main/codex-rs/exec/src/exec_events.rs)

## Read the result

The local command exits nonzero if a scripted arm misses the rubric. The live matrix exits nonzero for host, timeout or response failures. Incorrect but well-formed answers remain measured trial outcomes. The native check exits nonzero when the rubric or dispatch evidence is incomplete. All results are synthetic fixture evidence. Run more varied matched cases, independently score ambiguous answers and include startup and recovery costs before drawing a conclusion about agent productivity.

Run the launcher tests with `python3 -B -m unittest discover -s benchmarks -v`. The tests exercise local scoring, the authorization gate, live process timeout, and native receipt extraction using a fake CLI with no provider calls.
