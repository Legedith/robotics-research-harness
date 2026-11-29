# Execution controls

Set `"isolation": "bubblewrap"` in `project.json` to require Linux Bubblewrap for every attempt in a project. An experiment can also request it using the same field. Prepare again after changing the project policy. The runner launches the adapter in new namespaces without host network access. It exposes a temporary directory, basic virtual devices, selected system runtime directories, and the attempt working directory at `/work`. Declared inputs are copied there. The active harness Python installation and its base runtime are mounted read-only when needed, including dedicated installations outside system directories.

Bubblewrap must be installed and usable on the host. A launch failure stays a failure, with no fallback to trusted execution. The default `trusted` mode preserves existing adapter behavior. Use a dedicated account or container when additional isolation is needed. A mounted Python environment can contain application files and dependencies, so use a dedicated environment with no sensitive material. The kernel, Bubblewrap and mounted runtime remain trusted. Physical access stays outside the experiment environment.

For an investigation budget, set these optional fields in `project.json` before preparation.

```json
{
  "resources": {
    "max_total_attempts": 12,
    "max_total_seconds": 600
  }
}
```

`status` reports usage across runs, studies and retries. Every started attempt is counted. Finished attempts charge measured elapsed time. An attempt without a measured duration charges its registered timeout, and older attempts with neither require reconciliation before a time-budgeted run. The runner checks the planned timeout against the remaining time before launch. Input copying and cleanup can add some overhead. Operator time, remote jobs and model spending are outside this ledger. Set those limits in the selected agent host or provider.
