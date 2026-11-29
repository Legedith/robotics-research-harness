# Evidence console

Export a project to a self-contained HTML file, then open it in a browser. The export uses the local project record and the same independent checks as `verify`. It does not run adapters or require a server, internet connection, or browser extension.

```bash
robotics-harness report ./investigation --output ./evidence.html
robotics-harness report ./investigation --output ./review.html --include-content
robotics-harness report ./investigation --output ./summary.html --share
```

Use a new output filename for each export. The command creates the file with owner-only permissions where supported and refuses to replace an existing output. Its JSON response gives the new filename and the number of experiments, notes, and external evidence records exported. A successful export can contain integrity issues. Inspect the report’s integrity states when using it for a review.

## Choose the contents

| Export | Includes |
| --- | --- |
| Local operator report | Attempt chronology, structured measurements and checks, record identities, and note and evidence metadata. |
| Local report with `--include-content` | The local operator report plus selected project, adapter, note, evidence, and error prose. This prose can contain sensitive data or local paths. |
| Summary with `--share` | Outcome and attempt states, environment labels, and note and evidence metadata with report-local references. It omits prose, measurements, original identifiers, digests, timestamps, and file locators. |

Review a share summary before distributing it. Even counts, verdicts, or a hardware environment label can reveal facts about an investigation.

## Read the record

The overview counts experiments by their current checked state. Each experiment shows the attempt timeline, including failed attempts and any final evaluation. An expectation can be missed with valid, intact evidence. A missing valid result has no measurement verdict. Measurements are withheld when run integrity fails.

A local report shows the predeclared criterion and observed value for a settled, intact evaluation. Held-out comparisons appear when the captured data defines comparable conditions and units. The charts use a common scale for matched routes and derive target RMSE from recorded per-target errors. Other numeric metrics are shown as recorded without a chart. Observer case tables report the adapter’s expected and observed classifications.

External evidence records display artifact identity checks separately from the operator’s declared stage, environment, and interpretation. Matching retained bytes support provenance. Offline and simulation verdicts stay scoped to their original execution. Independent access to a physical observation and its context is needed to assess a hardware claim.

Research notes preserve superseded revisions and link to their replacements. Use each section’s search and filter to narrow the view. The full record and expandable details remain readable with scripts disabled.

When the project has specialist activity or a registered study, Investigation progress shows the current assignment queue, recorded review decisions, and evaluated study arms. The arm count includes only settled evaluations whose retained evidence passes integrity checks and matches the registered arm. Review decisions reflect the review record. The report leaves team identities out of every export and includes task objectives, finding and review prose, and registered study names only with `--include-content`.
