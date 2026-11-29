"""Prepare and record an initial domain investigation against project intake."""

from pathlib import Path
import re
from tempfile import TemporaryDirectory

from .records import HarnessError, digest, read_json, text_field, write_json
from .store import Project


RECORD_ID = re.compile(r"[a-f0-9]{20}")
PROMPTS = {
    "task": ("What action, state or event counts as success?", "Find the task protocol and the source that measures its outcome."),
    "mechanism": ("What components and constraints govern the motion or interaction?", "Inspect a model, manual or source diagram."),
    "frames": ("Which frames, transform directions and units do the relevant signals use?", "Check a saved transform graph or an expanded URDF."),
    "timing": ("Which timestamps share a clock, and what does each measure?", "Inspect archived trace timestamps, bag topics and the producer documentation."),
    "measurement": ("Which observation is independent of the component under test?", "Identify and cite the reference sensor, observer event or held-out artifact."),
    "control": ("Which commands and conditions can discriminate the likely mechanisms?", "Review the controller boundary and choose a known healthy comparison."),
    "runtime": ("Which code, model and dependency versions produced the evidence?", "Find the corresponding run manifest, configuration and artifact identities."),
    "authority": ("What actions are authorized and what condition stops the investigation?", "Check the operator's authorized scope and stop conditions."),
}
RECORD_FIELDS = {"schema", "domain", "system_scope", "facts", "unknowns", "proposed_experiment"}
EXPERIMENT_FIELDS = {"environment", "question", "hypothesis", "comparison", "observation", "stop_condition"}


def template(project):
    project.intake()
    initially_blocking = {"task", "measurement", "authority"}
    return {"schema": 1, "domain": "", "system_scope": "", "facts": [],
            "unknowns": [{"area": area, "question": question, "resolve_with": source,
                          "blocks_experiment": area in initially_blocking}
                         for area, (question, source) in PROMPTS.items()],
            "proposed_experiment": None}


def verify_text(value, field):
    text_field(value, field)
    if len(value) > 4096:
        raise HarnessError(f"{field} exceeds 4096 characters")


def entry_list(value, field, fields):
    if not isinstance(value, list) or len(value) > 64:
        raise HarnessError(f"{field} must be a list of at most 64 entries")
    for entry in value:
        if not isinstance(entry, dict) or set(entry) != fields:
            raise HarnessError(f"{field} entries require {', '.join(sorted(fields))}")
        if not isinstance(entry["area"], str) or entry["area"] not in PROMPTS:
            raise HarnessError(f"{field} area must be one of {', '.join(PROMPTS)}")
    return value


def validate(record):
    if set(record) != RECORD_FIELDS or type(record["schema"]) is not int or record["schema"] != 1:
        raise HarnessError(f"discovery schema 1 requires {', '.join(sorted(RECORD_FIELDS))}")
    for field in ("domain", "system_scope"):
        verify_text(record[field], field)
    for entry in entry_list(record["facts"], "facts", {"area", "observation", "source"}):
        for field in ("observation", "source"):
            verify_text(entry[field], f"fact {field}")
    for entry in entry_list(record["unknowns"], "unknowns", {"area", "question", "resolve_with", "blocks_experiment"}):
        for field in ("question", "resolve_with"):
            verify_text(entry[field], f"unknown {field}")
        if type(entry["blocks_experiment"]) is not bool:
            raise HarnessError("unknown blocks_experiment must be a boolean")
    if not record["facts"] and not record["unknowns"]:
        raise HarnessError("record at least one source-backed observation or open question")
    plan = record["proposed_experiment"]
    if plan is not None:
        if not isinstance(plan, dict) or set(plan) != EXPERIMENT_FIELDS:
            raise HarnessError(f"proposed_experiment requires {', '.join(sorted(EXPERIMENT_FIELDS))} or null")
        if plan["environment"] not in ("offline", "simulation"):
            raise HarnessError("propose an offline or simulation experiment")
        for field in sorted(EXPERIMENT_FIELDS - {"environment"}):
            verify_text(plan[field], f"proposed_experiment {field}")
    return record


def record_directory(project):
    directory = project.state / "discovery"
    if directory.is_symlink():
        raise HarnessError("discovery record directory must be inside the project")
    return directory


def record_path(project, record_id):
    if not RECORD_ID.fullmatch(record_id):
        raise HarnessError("invalid discovery ID")
    return record_directory(project) / f"{record_id}.json"


def load(project, record_id):
    record = read_json(record_path(project, record_id))
    if digest(record)[:20] != record_id:
        raise HarnessError("discovery record digest mismatch")
    return record


def summarize(record_id, frozen, intake_sha):
    record = frozen["record"]
    changed = frozen["intake_sha256"] != intake_sha
    blocked = [item for item in record["unknowns"] if item["blocks_experiment"]]
    state = "intake_changed" if changed else "blocked" if blocked else (
        "comparison_proposed" if record["proposed_experiment"] else "needs_comparison"
    )
    return {"discovery_id": record_id, "domain": record["domain"], "state": state,
            "fact_count": len(record["facts"]), "open_question_count": len(record["unknowns"]),
            "blocking_areas": sorted({item["area"] for item in blocked}), "intake_changed": changed}


def status(project, record_id=None):
    intake_sha = digest(project.intake())
    if record_id is not None:
        frozen = load(project, record_id)
        return {**summarize(record_id, frozen, intake_sha), **frozen}
    records = []
    for path in sorted(record_directory(project).glob("*.json")):
        if RECORD_ID.fullmatch(path.stem):
            records.append(summarize(path.stem, load(project, path.stem), intake_sha))
    return {"records": records}


def register_record(project, path):
    record = validate(read_json(path))
    with project.exclusive():
        intake_sha = digest(project.intake())
        frozen = {"intake_sha256": intake_sha, "record": record}
        record_id = digest(frozen)[:20]
        target = record_path(project, record_id)
        if target.exists() or target.is_symlink():
            if load(project, record_id) != frozen:
                raise HarnessError("discovery record identity collision")
            reused = True
        else:
            target.parent.mkdir(exist_ok=True)
            with TemporaryDirectory(prefix="discovery-", dir=target.parent) as work:
                candidate = Path(work) / "record.json"
                write_json(candidate, frozen)
                candidate.rename(target)
            reused = False
    return {**summarize(record_id, frozen, intake_sha), **frozen, "reused": reused}


def register(commands):
    base = commands.add_parser("discover", help="map an unfamiliar robotics domain and preserve the open questions")
    actions = base.add_subparsers(dest="discovery_action", required=True)
    for name, help_text in (("template", "emit the guided domain discovery form"),
                            ("record", "freeze a reviewed discovery record"),
                            ("status", "list or inspect discovery records and intake changes")):
        action = actions.add_parser(name, help=help_text)
        action.add_argument("project", type=Path)
        if name == "record":
            action.add_argument("file", type=Path)
        if name == "status":
            action.add_argument("discovery_id", nargs="?")


def dispatch(args):
    with Project(args.project, readonly=args.discovery_action != "record") as project:
        if args.discovery_action == "template":
            return template(project), 0
        if args.discovery_action == "record":
            return register_record(project, args.file), 0
        return status(project, args.discovery_id), 0
