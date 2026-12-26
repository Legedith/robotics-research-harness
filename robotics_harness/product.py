"""Installable agent entry points and guided robotics investigations."""

from importlib import resources, util
from pathlib import Path
import hashlib
import json
import os
import sys
import sysconfig
import uuid

from .records import HarnessError, open_regular, read_json
from .runner import execute, verify
from .store import Project, init_project
from .team import profiles


WORKFLOWS = {
    "core": {
        "title": "Set up and diagnose an Intrinsic Core simulation before motion",
        "question": "Are the intended solution, services and required skills present?",
        "roles": ["plan", "diagnosis", "review"],
        "steps": ["Use lab doctor and lab status before commissioning with lab setup.",
                  "Read the pinned Core AGENTS.md and the relevant native skills.",
                  "Inspect --build and --target with core. Use --live only on an authorized lab host.",
                  "Compare the registry against required skill IDs. Resolve sleep flags before motion.",
                  "Verify actual simulation mode, frames and scene independently. Record a joint baseline.",
                  "Compare measured motion and task outcome separately from Executive status."],
        "review": "A declared sim default, Ready pods or Executive success do not prove simulation or motion.",
    },
    "frames": {
        "title": "Resolve a frame or calibration disagreement",
        "question": "Which transform or prior explains a consistent residual?",
        "roles": ["plan", "diagnosis", "review"],
        "steps": ["Record frame IDs, direction, units and calibration identity.",
                  "Check redundant transform paths with inspect frames.",
                  "Hold out an independent reference. Compare raw, constrained and corrected output."],
        "review": "A closed graph can share a common bias. Use an independent reference before claiming accuracy.",
        "showcase": "contact",
    },
    "clocks": {
        "title": "Distinguish clock offset from spatial error",
        "question": "Can the observations identify timing and translation independently?",
        "roles": ["plan", "experiment", "review"],
        "steps": ["Use inspect trace to check cadence, duplicate samples and gaps.",
                  "Compare fixed holdouts under timing-only, spatial-only and combined hypotheses.",
                  "Include an uninformative motion case and a zero-offset control."],
        "review": "A flat optimum establishes ambiguity. Report the range of plausible offsets.",
        "showcase": "mobile",
    },
    "liveness": {
        "title": "Find activity without measured progress",
        "question": "When did the task stop progressing despite continued commands?",
        "roles": ["diagnosis", "experiment", "review"],
        "steps": ["Align command, response and independent progress evidence with common timestamps.",
                  "Run inspect trace with a demand column and a progress window.",
                  "Reproduce the signature in a bounded replay and test neighboring healthy states."],
        "review": "A candidate stall can come from stale telemetry or saturation. Confirm the cause before changing a control rule.",
    },
    "dynamics": {
        "title": "Identify a simulation model mismatch",
        "question": "Which physical parameter or actuator hypothesis survives a discriminating test?",
        "roles": ["plan", "experiment", "review"],
        "steps": ["Reproduce a clean baseline at the frozen model version.",
                  "Select a perturbation that makes competing mechanisms predict different responses.",
                  "Validate on held-out release and forcing conditions with negative controls."],
        "review": "A simulator fit describes the tested model and reference data. Physical transfer needs independent measurements.",
        "showcase": "dynamics",
    },
    "deployment": {
        "title": "Reconcile built, persisted and running identities",
        "question": "What ran, where did it run, and what independently measured outcome followed?",
        "roles": ["plan", "safety", "review"],
        "steps": ["Use evidence to record staged artifacts and operator attestations from authorized sources.",
                  "Compare source, built, persisted and loaded identities explicitly.",
                  "Trace execution and outcomes to the effective runtime artifact and task instance."],
        "review": "A matching upload proves persisted bytes. Inspect loaded identity, execution and outcome individually.",
    },
}

DEMOS = {
    "contact": ("Diagnose frame bias and event evidence", "Pass holdout geometry and event checks"),
    "mobile": ("Distinguish timing and translation error", "Pass matched holdouts and negative controls"),
    "dynamics": ("Diagnose joint damping and actuator gain in simulation", "Pass holdout and fault discrimination checks"),
}


def workflow_catalog(name=None):
    if name is None:
        return {"workflows": [{"id": key, "title": value["title"], "question": value["question"]}
                              for key, value in WORKFLOWS.items()]}
    if name not in WORKFLOWS:
        raise HarnessError(f"unknown workflow: {name}")
    return {"id": name, **WORKFLOWS[name]}


def stdio_settings(root):
    settings = {"command": sys.executable, "args": ["-m", "robotics_harness", "mcp", str(root)]}
    checkout = Path(__file__).resolve().parent.parent
    if (checkout / "pyproject.toml").is_file():
        settings["cwd"] = str(checkout)
    return settings


def bundled_files(client):
    bundle = resources.files("robotics_harness").joinpath("resources")
    skill_root = ".claude" if client == "claude" else ".agents"
    yield f"{skill_root}/skills/robotics-harness/SKILL.md", bundle.joinpath("skill", "SKILL.md").read_bytes()
    if client == "codex":
        for profile in sorted(bundle.joinpath("profiles").iterdir(), key=lambda item: item.name):
            if profile.name.endswith(".toml") and profile.is_file():
                yield f".codex/agents/{profile.name}", profile.read_bytes()
    elif client == "claude":
        for profile in profiles():
            name = profile["name"]
            description = json.dumps(profile["description"], ensure_ascii=False)
            instructions = profile["developer_instructions"].strip()
            content = (f"---\nname: {name}\ndescription: {description}\nmodel: inherit\n---\n\n"
                       f"{instructions}\n\n"
                       "Use the task and packet provided by the parent session. Return the report in the "
                       "packet's format so the parent can submit it with its lease. Ask the parent for "
                       "missing context or authorization.\n")
            yield f".claude/agents/{name}.md", content.encode("utf-8")


def setup(root, client, apply):
    root = root.resolve()
    if not root.is_dir():
        raise HarnessError("setup target must be an existing workspace directory")
    descriptors = []
    for relative, content in bundled_files(client):
        target = root / relative
        if target.resolve() != target:
            raise HarnessError(f"setup path contains a symlink: {relative}")
        status = "create"
        blocking = next((parent for parent in target.parents if parent != root and root in parent.parents
                         and parent.exists() and not parent.is_dir()), None)
        if blocking:
            status = "conflict"
        elif target.exists():
            status = "conflict"
            if target.is_file():
                with open_regular(target) as stream:
                    if stream.read(len(content) + 1) == content:
                        status = "unchanged"
        record = {"path": relative, "status": status, "sha256": hashlib.sha256(content).hexdigest()}
        if blocking:
            record["reason"] = f"{blocking.relative_to(root)} is not a directory"
        descriptors.append((record, target, content))
    if apply and any(record["status"] == "conflict" for record, _, _ in descriptors):
        raise HarnessError("setup conflict. Run setup without --apply to locate existing custom files.")
    created = []
    if apply:
        try:
            for record, target, content in descriptors:
                if record["status"] == "create":
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with target.open("xb") as stream:
                        created.append(target)
                        stream.write(content)
                    record["status"] = "created"
        except OSError:
            for path in reversed(created):
                path.unlink(missing_ok=True)
            raise
    return {"target": str(root), "client": client, "applied": apply,
            "files": [record for record, _, _ in descriptors], "mcp_stdio": stdio_settings(root)}


def export_core_lab(target):
    """Copy an inert starter kit; never modify or deploy a workcell."""
    checkout = Path(__file__).resolve().parent.parent
    share = Path("share/robotics-harness")
    paths = [Path("examples/intrinsic-core") / name for name in
             ("BUILD.probe", "joint_probe.py", "contact_probe.py", "controller_probe.py",
              "world_sim.bazel", "sleeping.json", "free.json", "pad.json")]
    paths.extend([Path("docs/agent-lab.md"), Path("docs/intrinsic-core.md")])
    for root in (checkout, checkout / share, Path(sysconfig.get_path("data")) / share):
        if all((root / p).is_file() for p in paths):
            break
    else:
        raise HarnessError("Core lab unavailable. Reinstall the complete wheel.")
    target.mkdir(mode=0o700)
    for path in paths:
        destination = target / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("xb") as output:
            output.write((root / path).read_bytes())
    return {"target": str(target.resolve()), "files": list(map(str, paths)),
            "guide": str(target / paths[-1]), "deployed": False}


def demo_spec(case):
    checkout = Path(__file__).resolve().parent.parent
    share = Path("share/robotics-harness/examples")
    locations = (checkout / "examples", checkout / share, Path(sysconfig.get_path("data")) / share)
    for location in locations:
        path = location / case / "experiment.json"
        if path.is_file():
            return path
    raise HarnessError(f"showcase {case!r} is unavailable. Reinstall the complete source or wheel.")


def demo(root, case, output):
    from .report import write_report

    if case == "dynamics" and util.find_spec("mujoco") is None:
        raise HarnessError("dynamics requires MuJoCo in this Python environment. Install the dynamics extra.")
    spec = demo_spec(case)
    task, success = DEMOS[case]
    root = root.resolve()
    if output and (output.exists() or output.is_symlink()):
        raise HarnessError("showcase report destination already exists. Choose a new --output filename.")
    if not (root / ".harness" / "store.sqlite3").is_file():
        init_project(root, task, success)
    with Project(root) as project:
        intake = project.intake()
        if (intake["task"], intake["success"]) != (task, success):
            raise HarnessError("choose a fresh project directory for this showcase")
        run_id = project.prepare(spec)["run_id"]
        attempts = project.attempts(run_id)
        if not any(attempt["verdict"] is not None for attempt in attempts):
            execute(project, run_id)
        checked = verify(project, run_id)
        latest = checked["attempts"][-1]
        if output is None:
            output = root / "evidence.html"
            if output.exists() or output.is_symlink():
                output = root / f"evidence-{run_id}-{uuid.uuid4().hex[:8]}.html"
        result = {"case": case, "project": str(root), "run_id": run_id,
                  "question": read_json(spec)["question"], "verification": checked}
        if checked["integrity"] and checked["settled"]:
            result["report"] = write_report(project, output, include_content=True)
        return result, int(not checked["integrity"] or latest["verdict"] != "met")


def register(commands):
    lab = commands.add_parser("core-lab", help="export the Core simulation kit into a new directory")
    lab.add_argument("target", type=Path)
    configure = commands.add_parser("setup", help="preview or install workspace-local agent support")
    configure.add_argument("target", type=Path, nargs="?", default=Path.cwd())
    configure.add_argument("--client", choices=("codex", "claude", "generic"), default="codex")
    configure.add_argument("--apply", action="store_true")
    guides = commands.add_parser("workflow", help="find the right investigation workflow")
    guides.add_argument("name", nargs="?", choices=WORKFLOWS)
    showcase = commands.add_parser("demo", help="run a worked investigation and render its evidence")
    showcase.add_argument("project", type=Path)
    showcase.add_argument("--case", choices=DEMOS, default="mobile")
    showcase.add_argument("--output", type=Path, help="destination for the HTML evidence console")
