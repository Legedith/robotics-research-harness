"""Registered paired studies over the existing experiment runner."""

from pathlib import Path, PurePosixPath
import re
from statistics import median
import tempfile

from .records import HarnessError, copy_file, digest, read_json, text_field, valid_number, validate_spec, write_json
from .runner import execute, verify
from .store import Project


ARMS = ("baseline", "candidate")
ID = re.compile(r"[a-f0-9]{20}")
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


def arguments(value):
    if (not isinstance(value, list) or len(value) > 64
            or any(not isinstance(entry, str) or len(entry) > 4096 or "\0" in entry for entry in value)):
        raise HarnessError("study arguments must be a list of at most 64 strings under 4097 characters")


def normalize(value):
    fields = {"schema", "name", "base", "arms", "pairs", "metric", "direction", "min_effect"}
    if set(value) != fields or type(value["schema"]) is not int or value["schema"] != 1:
        raise HarnessError("study schema 1 requires name, base, arms, pairs, metric, direction and min_effect")
    for field in ("name", "base", "metric"):
        text_field(value[field], f"study {field}")
    base = PurePosixPath(value["base"])
    if base.is_absolute() or str(base) != value["base"] or ".." in base.parts or base.suffix != ".json":
        raise HarnessError("base must be a relative experiment JSON path under the protocol directory")
    if not isinstance(value["arms"], dict) or set(value["arms"]) != set(ARMS):
        raise HarnessError("arms must contain baseline and candidate argument lists")
    for arm in ARMS:
        arguments(value["arms"][arm])
    if value["arms"]["baseline"] == value["arms"]["candidate"]:
        raise HarnessError("the registered baseline and candidate arguments are identical")
    if value["direction"] not in ("lower", "higher") or not valid_number(value["min_effect"]) or value["min_effect"] < 0:
        raise HarnessError("direction must be lower or higher, with a nonnegative finite minimum effect")
    pairs = value["pairs"]
    if not isinstance(pairs, list) or not 2 <= len(pairs) <= 32:
        raise HarnessError("register between 2 and 32 matched pairs")
    labels, shared_args = set(), set()
    for pair in pairs:
        if (not isinstance(pair, dict) or set(pair) != {"id", "args"}
                or not isinstance(pair["id"], str) or not LABEL.fullmatch(pair["id"])):
            raise HarnessError("each pair requires a short identifier and a shared args list")
        arguments(pair["args"])
        labels.add(pair["id"])
        shared_args.add(tuple(pair["args"]))
    if len(labels) != len(pairs) or len(shared_args) != len(pairs):
        raise HarnessError("matched pairs require distinct IDs and distinct shared argument lists")
    return value


def study_path(project, study_id):
    if not ID.fullmatch(study_id):
        raise HarnessError("invalid study ID")
    return project.state / "studies" / f"{study_id}.json"


def load(project, study_id):
    manifest = read_json(study_path(project, study_id))
    if digest(manifest)[:20] != study_id:
        raise HarnessError("study manifest digest mismatch")
    return manifest


def prepare(project, protocol):
    protocol = protocol.absolute()
    definition = normalize(read_json(protocol))
    parent = protocol.parent.resolve()
    base = parent / definition["base"]
    if base.resolve() != base:
        raise HarnessError("study base path contains a symlink")
    spec = read_json(base)
    validate_spec(spec)
    intake_sha = digest(project.intake())
    registration = digest({"protocol": definition, "spec": spec})
    manifest = {"protocol": definition, "intake_sha256": intake_sha, "environment": spec["environment"], "pairs": []}
    with tempfile.TemporaryDirectory(prefix="study-", dir=project.state) as directory:
        frozen = Path(directory) / "inputs"
        frozen.mkdir()
        for name in spec["inputs"]:
            original = base.parent / name
            if original.resolve() != original:
                raise HarnessError(f"input contains a symlink: {name}")
            copy_file(original, frozen / name)
        for pair in definition["pairs"]:
            instances = {"id": pair["id"], "arms": {}}
            for arm in ARMS:
                label = f"study-{registration[:20]}-{pair['id']}-{arm}"
                argv = [*spec["argv"], *pair["args"], *definition["arms"][arm]]
                run = project.prepare_spec({**spec, "argv": argv, "replicate": label}, frozen)
                instances["arms"][arm] = {"run_id": run["run_id"], "plan_sha256": run["plan_sha256"]}
            manifest["pairs"].append(instances)
        if digest(project.intake()) != intake_sha:
            raise HarnessError("project intake changed during study preparation")
        study_id = digest(manifest)[:20]
        path = study_path(project, study_id)
        candidate = Path(directory) / "manifest.json"
        write_json(candidate, manifest)
        with project.exclusive():
            path.parent.mkdir(exist_ok=True)
            reused = path.exists()
            if reused and load(project, study_id) != manifest:
                raise HarnessError("study identity collision")
            if not reused:
                candidate.rename(path)
    return {"study_id": study_id, "reused": reused, **manifest}


def newest(project, run_id):
    attempts = project.attempts(run_id)
    return attempts[-1] if attempts else None


def status(project, study_id=None):
    if not study_id:
        return {"studies": [{"study_id": file.stem, "name": load(project, file.stem)["protocol"]["name"]}
                            for file in sorted((project.state / "studies").glob("*.json")) if ID.fullmatch(file.stem)]}
    manifest = load(project, study_id)
    arms = []
    for pair in manifest["pairs"]:
        for name in ARMS:
            run = pair["arms"][name]
            attempt = newest(project, run["run_id"])
            arms.append({"pair": pair["id"], "arm": name, **run,
                         "attempt": attempt["attempt"] if attempt else None,
                         "status": attempt["status"] if attempt else "prepared",
                         "verdict": attempt["verdict"] if attempt else None})
    return {"study_id": study_id, "name": manifest["protocol"]["name"], "arms": arms,
            "environment": manifest["environment"], "intake_changed": digest(project.intake()) != manifest["intake_sha256"]}


def run(project, study_id, max_runs):
    if not 1 <= max_runs <= 64:
        raise HarnessError("max-runs must be from 1 to 64")
    summary = status(project, study_id)
    if summary["intake_changed"]:
        raise HarnessError("project intake changed; register a new study")
    launched = 0
    for arm in summary["arms"]:
        if launched >= max_runs:
            break
        # Earlier failures and abandoned attempts require a separate explicit decision.
        if arm["attempt"] is None:
            attempt = execute(project, arm["run_id"])
            launched += 1
            if attempt["verdict"] is None:
                break
    result = status(project, study_id)
    result["new_attempts"] = launched
    result["needs_attention"] = [arm["run_id"] for arm in result["arms"]
                                 if arm["attempt"] is not None and arm["verdict"] is None]
    return result


def runtime_signature(attempt):
    host = attempt["execution_context"]
    fields = ("harness_source_sha256", "python", "python_prefix", "python_distributions_sha256", "isolation", "sandbox_sha256",
              "system", "machine", "kernel")
    return tuple(host.get(key) for key in fields) + (
        attempt.get("executable", {}).get("sha256"),)


def evaluate(project, study_id):
    manifest = load(project, study_id)
    metric = manifest["protocol"]["metric"]
    direction = manifest["protocol"]["direction"]
    threshold = manifest["protocol"]["min_effect"]
    matches, excluded, identities = [], [], set()
    for pair in manifest["pairs"]:
        values, sources, signatures, problems = {}, {}, set(), []
        for name in ARMS:
            arm = pair["arms"][name]
            checked = verify(project, arm["run_id"])
            latest = checked["attempts"][-1] if checked["attempts"] else None
            if not checked["integrity"] or not checked["settled"] or checked["plan_sha256"] != arm["plan_sha256"]:
                problems.append(f"{name}: incomplete or invalid run evidence")
            elif not latest["verdict"] or metric not in latest.get("metrics", {}):
                problems.append(f"{name}: no evaluated value for {metric}")
            else:
                values[name] = latest["metrics"][metric]
                sources[name] = {**arm, "attempt": latest["attempt"], "result_sha256": latest["files"]["result.json"]["sha256"]}
                signatures.add(runtime_signature(latest))
        if len(signatures) > 1:
            problems.append("arm runtime identities differ")
        if problems:
            excluded.append({"pair": pair["id"], "issues": problems})
            continue
        delta = values["baseline"] - values["candidate"]
        matches.append({"pair": pair["id"], "values": values, "runs": sources,
                        "benefit": delta if direction == "lower" else -delta})
        identities.update(signatures)
    coverage = len(matches)
    effect = median(pair["benefit"] for pair in matches) if matches else None
    complete = coverage == len(manifest["pairs"]) and len(identities) == 1
    return {"study_id": study_id, "metric": metric, "direction": direction, "min_effect": threshold,
            "environment": manifest["environment"], "matched_pairs": coverage, "expected_pairs": len(manifest["pairs"]),
            "pairs": matches, "excluded": excluded, "median_benefit": effect,
            "comparable_runtime": len(identities) == 1,
            "assessment": ("met" if effect >= threshold else "not_met") if complete else "inconclusive"}


def register(commands):
    base = commands.add_parser("study", help="register, resume and evaluate matched experiments")
    actions = base.add_subparsers(dest="study_action", required=True)
    for name in ("prepare", "status", "run", "evaluate"):
        action = actions.add_parser(name)
        action.add_argument("project", type=Path)
        if name == "prepare":
            action.add_argument("protocol", type=Path)
        elif name == "status":
            action.add_argument("study_id", nargs="?")
        else:
            action.add_argument("study_id")
        if name == "run":
            action.add_argument("--max-runs", type=int, default=2)


def dispatch(args):
    with Project(args.project, readonly=args.study_action in ("status", "evaluate")) as project:
        match args.study_action:
            case "prepare":
                return prepare(project, args.protocol), 0
            case "status":
                return status(project, args.study_id), 0
            case "run":
                value = run(project, args.study_id, args.max_runs)
                return value, int(bool(value["needs_attention"]))
            case "evaluate":
                value = evaluate(project, args.study_id)
                return value, int(value["assessment"] != "met")
