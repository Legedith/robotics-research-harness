# Set up your agent workspace

Python 3.11 or newer runs the CLI on Linux and macOS. The standard installation includes the two dependency-free showcases, the local console and agent profiles. Install MuJoCo through the `dynamics` extra for the physics showcase. [Supported examples](../README.md) · [Validation record](validation-v1.md)

```sh
uv tool install .
robotics-harness --version
robotics-harness doctor
```

In a standard Python virtual environment, `python -m pip install .` installs the same entry point. To use the simulator, install `'.[dynamics]'` instead of `.`. The fallback from a checkout is `python3 -m robotics_harness`. The installed command can run from any directory. `doctor` finds executables and reports the Python environment identity. Run a small actual adapter to establish simulator readiness.

## Install workspace files

Run the preview in the existing workspace you want your agent to use.

```sh
robotics-harness setup /path/to/workspace --client codex
robotics-harness setup /path/to/workspace --client codex --apply
```

Inspect each path and its status. Apply creates the skill in `.agents/skills/robotics-harness/` and the five roles in `.codex/agents/`. Identical files are reusable. Resolve a `conflict` by comparing the intended and local files before rerunning setup. To install the Agent Skill alone, use `--client generic`. Open the workspace in your agent after applying setup so it can discover its files. [Agent Skills specification](https://agentskills.io/specification) · [Codex agent discovery](https://learn.chatgpt.com/docs/agent-configuration/subagents#custom-agents)

In either mode, the CLI is the source of truth for task leases, outcomes, and review status. A host with subagents can dispatch work using the native profiles. A user or single agent can execute the same workflow by taking the matching role and claiming a task. Host permissions govern model selection, delegation, and which files tools can access. [Specialist workflow](specialists.md)

## Optional MCP connection

Initialize a project before connecting. `setup` prints `mcp_stdio` with the launch command, arguments, and checkout directory when needed. Configure those values in your client as a stdio server. An installed CLI also accepts this workspace configuration in Codex.

```toml
[mcp_servers.robotics-harness]
command = "/path/to/robotics-harness"
args = ["mcp", "/path/to/initialized-investigation"]
```

The server provides `project_status`, `verify_run`, `workflows`, `specialists`, `team_state`, `study_state`, and `evaluate_study`. All tools use the project selected at startup. The default includes measured outcomes and IDs but omits task prose, notes, and local paths. Add `--include-content` to the server arguments only when the client can receive the project's intake, notes, and specialist findings. Results from either mode can contain sensitive metrics and evidence identifiers. Review what the chosen client and provider receive.

Use the local CLI and the host's approval settings to prepare or execute a reviewed adapter, submit findings, and attach operator evidence. The server uses the standard MCP stdio lifecycle and typed tools over local pipes. [Codex MCP configuration](https://learn.chatgpt.com/docs/extend/mcp?surface=cli) · [MCP tool contract](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)
