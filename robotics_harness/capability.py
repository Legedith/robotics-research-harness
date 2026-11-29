"""Record and verify reusable improvements to a robotics investigation."""

from contextlib import closing, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from .records import (ENVIRONMENTS, INPUT_LIMIT, RESULT, HarnessError, canonical, copy_file,
                      digest, file_identity, open_regular, read_json, text_field)
from .runner import verify as verify_run
from .store import Project, timestamp


SCHEMA = (
    """CREATE TABLE failures (
           id INTEGER PRIMARY KEY, run_id TEXT NOT NULL, attempt INTEGER NOT NULL,
           record TEXT NOT NULL, UNIQUE (run_id, attempt))""",
    """CREATE TABLE gaps (
           id INTEGER PRIMARY KEY, failure_id INTEGER NOT NULL REFERENCES failures(id),
           record TEXT NOT NULL)""",
    """CREATE TABLE proposals (
           id INTEGER PRIMARY KEY, gap_id INTEGER NOT NULL REFERENCES gaps(id), record TEXT NOT NULL)""",
    """CREATE TABLE verifications (
           id INTEGER PRIMARY KEY, proposal_id INTEGER NOT NULL REFERENCES proposals(id),
           run_id TEXT NOT NULL, attempt INTEGER NOT NULL, record TEXT NOT NULL,
           UNIQUE (proposal_id, run_id, attempt))""",
    """CREATE TABLE retained (
           id INTEGER PRIMARY KEY, verification_id INTEGER NOT NULL REFERENCES verifications(id),
           name TEXT NOT NULL UNIQUE, record TEXT NOT NULL)""",
    "PRAGMA user_version = 1",
)
TABLES = ("failures", "gaps", "proposals", "verifications", "retained")
EXECUTION_FAILURES = ("process_failed", "timed_out", "invalid_result")
MAX_ARTIFACTS = 16


@contextmanager
def _database(project, write):
    path = project.state / "capabilities.sqlite3"
    if not write and not path.exists():
        yield None
        return
    mode = "rwc" if write else "ro"
    with closing(sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        with db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            empty = version == 0 and not db.execute("SELECT 1 FROM sqlite_master").fetchone()
            if empty:
                if not write:
                    yield None
                    return
                for statement in SCHEMA:
                    db.execute(statement)
            elif version != 1:
                raise HarnessError("unsupported capability database schema")
            yield db


def _record(row):
    return {"id": row["id"], **json.loads(row["record"])}


def _get(db, table, identifier):
    row = db.execute(f"SELECT id, record FROM {table} WHERE id = ?", (identifier,)).fetchone()
    if row is None:
        raise HarnessError(f"no capability record with ID {identifier} in {table}")
    return _record(row)


def _insert(db, sql, values, record):
    identifier = db.execute(sql, (*values, canonical(record).decode())).lastrowid
    return {"id": identifier, **record}


def capability_status(project):
    """Read the project-local improvement ledger without creating it."""
    with _database(project, write=False) as db:
        return {"project": str(project.root), **{
            table: [_record(row) for row in db.execute(f"SELECT id, record FROM {table} ORDER BY id")]
            if db is not None else []
            for table in TABLES
        }}


def _text(value, label):
    text_field(value, label)
    if len(value) > 4000:
        raise HarnessError(f"{label} exceeds 4000 characters")
    return value.strip()


def _inspect(project, run_id, number):
    verified = verify_run(project, run_id)
    if not verified["integrity"]:
        detail = "; ".join(verified["errors"])
        raise HarnessError(f"run {run_id} failed evidence verification: {detail}")
    if not verified["settled"]:
        raise HarnessError(f"run {run_id} has no settled attempt")
    attempts = verified["attempts"]
    attempt = attempts[-1] if number is None else next(
        (item for item in attempts if item["attempt"] == number), None,
    )
    if attempt is None:
        raise HarnessError(f"run {run_id} has no attempt {number}")
    plan = read_json(project.run_path(run_id) / "plan.json")
    if digest(plan) != verified["plan_sha256"]:
        raise HarnessError(f"run {run_id} changed after verification")
    if attempt["environment"] != plan["spec"]["environment"] or attempt["environment"] not in ENVIRONMENTS:
        raise HarnessError(f"run {run_id} has inconsistent execution scope")
    return plan, attempt, attempts


def _proof(plan, attempt):
    expectation = plan["spec"]["expect"]
    return {
        "run_id": attempt["run_id"], "attempt": attempt["attempt"], "plan_sha256": digest(plan),
        "status": attempt["status"], "verdict": attempt["verdict"], "environment": attempt["environment"],
        "expectation": expectation, "metric_value": attempt.get("metrics", {}).get(expectation["metric"]),
        "execution_context_sha256": digest(attempt["execution_context"]),
        "attempt_sha256": digest({key: value for key, value in attempt.items() if key != "directory"}),
        "executable": attempt.get("executable"), "files": attempt["files"],
        "started": attempt["started"], "finished": attempt.get("finished"),
    }


def _failure(project, db, args):
    plan, attempt, _ = _inspect(project, args.run, args.attempt)
    if attempt["status"] == "running" or attempt["verdict"] == "met":
        raise HarnessError("failure requires a completed attempt that failed its expectation or execution")
    proof = _proof(plan, attempt)
    record = {"summary": _text(args.summary, "failure summary"), "proof": proof, "created": timestamp()}
    previous = db.execute("SELECT id, record FROM failures WHERE run_id = ? AND attempt = ?",
                          (args.run, attempt["attempt"])).fetchone()
    if previous is not None:
        stored = _record(previous)
        if stored["proof"] != proof or stored["summary"] != record["summary"]:
            raise HarnessError("this attempt already has a different recorded failure")
        return stored
    return _insert(db, "INSERT INTO failures (run_id, attempt, record) VALUES (?, ?, ?)",
                   (args.run, attempt["attempt"]), record)


def _gap(db, args):
    _get(db, "failures", args.failure)
    record = {"failure_id": args.failure, "summary": _text(args.summary, "capability gap"),
              "scope": _text(args.scope, "capability scope"), "created": timestamp()}
    return _insert(db, "INSERT INTO gaps (failure_id, record) VALUES (?, ?)", (args.failure,), record)


def _input_name(name):
    path = PurePosixPath(name)
    if (not path.parts or path.is_absolute() or str(path) != name or ".." in path.parts
            or any(char in "\\:" or ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in name)
            or path.parts[0] in (RESULT, ".harness") or len(name.encode("utf-8")) > 200):
        raise HarnessError(f"artifact name must be a safe relative frozen input path: {name!r}")
    return path


def _artifact_file(project, identity):
    return project.state / "capability-artifacts" / identity["sha256"]


def _check_artifacts(project, artifacts):
    for name, identity in artifacts.items():
        path = _artifact_file(project, identity)
        try:
            valid = file_identity(path) == identity
        except (OSError, HarnessError):
            valid = False
        if not valid:
            raise HarnessError(f"retained proposal artifact is missing or changed: {name}")


def _capture_artifacts(project, entries):
    if not 1 <= len(entries) <= MAX_ARTIFACTS:
        raise HarnessError(f"propose requires between 1 and {MAX_ARTIFACTS} artifacts")
    names = [_input_name(name) for name, _ in entries]
    portable = [PurePosixPath(str(name).casefold()) for name in names]
    if len(portable) != len(set(portable)) or any(
        parent in portable for name in portable for parent in name.parents
    ):
        raise HarnessError("artifact paths must be distinct and cannot contain another artifact path")
    artifacts = {}
    with TemporaryDirectory(dir=project.state, prefix="capability-") as temp:
        copied = {}
        total = 0
        for index, (name, source) in enumerate(entries):
            staged_file = Path(temp) / str(index)
            copy_file(Path(source), staged_file)
            identity = file_identity(staged_file)
            total += identity["bytes"]
            if total > INPUT_LIMIT:
                raise HarnessError(f"proposal artifacts exceed {INPUT_LIMIT} bytes in total")
            artifacts[name] = identity
            copied[name] = staged_file
        for name, identity in artifacts.items():
            destination = _artifact_file(project, identity)
            destination.parent.mkdir(exist_ok=True)
            try:
                os.link(copied[name], destination)
            except FileExistsError:
                if file_identity(destination) != identity:
                    raise HarnessError(f"artifact digest collides with changed stored content: {name}")
    return artifacts


def _propose(project, db, args):
    _get(db, "gaps", args.gap)
    summary = _text(args.summary, "change summary")
    artifacts = _capture_artifacts(project, args.artifact)
    record = {"gap_id": args.gap, "summary": summary, "artifacts": artifacts, "created": timestamp()}
    return _insert(db, "INSERT INTO proposals (gap_id, record) VALUES (?, ?)", (args.gap,), record)


def _controls(plan):
    spec = {key: value for key, value in plan["spec"].items() if key not in ("inputs", "replicate")}
    return {"intake": plan["intake"], "spec": spec}


def _compare(project, db, proposal, regression_run, number):
    gap = _get(db, "gaps", proposal["gap_id"])
    original = _get(db, "failures", gap["failure_id"])["proof"]
    if original["run_id"] == regression_run:
        raise HarnessError("baseline and regression must be separate frozen runs")
    base_plan, base_attempt, base_history = _inspect(project, original["run_id"], original["attempt"])
    if _proof(base_plan, base_attempt) != original:
        raise HarnessError("the baseline attempt changed after its failure was recorded")
    if any(item["verdict"] == "met" for item in base_history):
        raise HarnessError("the baseline also passed without the change; improvement is inconclusive")
    if not (base_attempt["verdict"] == "not_met" or base_attempt["status"] in EXECUTION_FAILURES):
        raise HarnessError("reproduce the baseline failure with a measured result or a completed adapter execution")

    candidate_plan, candidate_attempt, _ = _inspect(project, regression_run, number)
    if candidate_attempt["started"] <= proposal["created"]:
        raise HarnessError("regression must execute after the proposal was recorded")
    controls = _controls(base_plan)
    if controls != _controls(candidate_plan):
        raise HarnessError("baseline and regression must use identical frozen intake and experiment controls")
    artifacts = proposal["artifacts"]
    expected_inputs = {**base_plan["inputs"], **artifacts}
    changed = {name for name, identity in artifacts.items() if base_plan["inputs"].get(name) != identity}
    if candidate_plan["inputs"] != expected_inputs or changed != artifacts.keys():
        raise HarnessError("regression frozen inputs must differ from the baseline by exactly the proposed artifacts")
    _check_artifacts(project, artifacts)
    candidate = _proof(candidate_plan, candidate_attempt)
    if not original["executable"] or candidate["executable"] != original["executable"]:
        raise HarnessError("baseline and regression must use the same verified executable")
    if candidate["execution_context_sha256"] != original["execution_context_sha256"]:
        raise HarnessError("baseline and regression must use the same recorded execution context")
    if candidate["verdict"] == "met" and candidate["status"] == "evaluated" and RESULT in candidate["files"]:
        status = "improved"
    elif candidate["verdict"] == "not_met" or candidate["status"] in EXECUTION_FAILURES:
        status = "not_improved"
    else:
        raise HarnessError("regression must yield a metric verdict or a completed adapter execution")

    return {"proposal_id": proposal["id"], "status": status, "controls_sha256": digest(controls),
            "baseline": original, "regression": candidate, "changed_inputs": sorted(changed)}


def _verify(project, db, args):
    proposal = _get(db, "proposals", args.proposal)
    proof = _compare(project, db, proposal, args.run, args.attempt)
    number = proof["regression"]["attempt"]
    previous = db.execute(
        "SELECT id, record FROM verifications WHERE proposal_id = ? AND run_id = ? AND attempt = ?",
        (args.proposal, args.run, number),
    ).fetchone()
    if previous is not None:
        stored = _record(previous)
        if any(stored[key] != value for key, value in proof.items()):
            raise HarnessError("recorded comparison changed after verification")
        return stored
    record = {**proof, "created": timestamp()}
    return _insert(db, """INSERT INTO verifications (proposal_id, run_id, attempt, record)
                          VALUES (?, ?, ?, ?)""", (args.proposal, args.run, number), record)


def _recheck(project, db, verification):
    proposal = _get(db, "proposals", verification["proposal_id"])
    attempt = verification["regression"]
    proof = _compare(project, db, proposal, attempt["run_id"], attempt["attempt"])
    if (proof["status"] != "improved"
            or any(verification[key] != value for key, value in proof.items())):
        raise HarnessError("recorded improvement no longer matches verified evidence")
    return proposal


def _retain(project, db, args):
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", args.name):
        raise HarnessError("retained name must be 1–64 lowercase letters, digits or dashes, starting with a letter")
    summary = _text(args.summary, "reuse summary")
    _get(db, "proposals", args.proposal)
    row = db.execute("SELECT id, record FROM verifications WHERE proposal_id = ? ORDER BY id DESC LIMIT 1",
                     (args.proposal,)).fetchone()
    if row is None or _record(row)["status"] != "improved":
        raise HarnessError("retain requires the latest verification of the proposal to show an improvement")
    verification = _record(row)
    _recheck(project, db, verification)
    previous = db.execute("SELECT id, record FROM retained WHERE name = ?", (args.name,)).fetchone()
    if previous:
        retained = _record(previous)
        if retained["verification_id"] != verification["id"] or retained["summary"] != summary:
            raise HarnessError(f"retained capability name is already in use: {args.name}")
        return retained
    record = {"name": args.name, "verification_id": verification["id"], "summary": summary,
              "created": timestamp()}
    return _insert(db, "INSERT INTO retained (verification_id, name, record) VALUES (?, ?, ?)",
                   (verification["id"], args.name), record)


def _zip_entry(name):
    entry = ZipInfo(name)
    entry.compress_type = ZIP_DEFLATED
    entry.create_system = 3
    entry.external_attr = 0o100644 << 16
    return entry


def _write_bundle(project, path, manifest, artifacts):
    with ZipFile(path, "x") as bundle:
        bundle.writestr(_zip_entry("capability.json"), canonical(manifest) + b"\n")
        for name, identity in sorted(artifacts.items()):
            entry = _zip_entry(f"artifacts/{name}")
            checksum = sha256()
            count = 0
            with open_regular(_artifact_file(project, identity)) as source, bundle.open(entry, "w") as target:
                for block in iter(lambda: source.read(1024 * 1024), b""):
                    count += len(block)
                    if count > identity["bytes"]:
                        raise HarnessError(f"proposal artifact changed during export: {name}")
                    checksum.update(block)
                    target.write(block)
            if count != identity["bytes"] or checksum.hexdigest() != identity["sha256"]:
                raise HarnessError(f"proposal artifact changed during export: {name}")


def _export(project, db, args):
    retained = _get(db, "retained", args.retained)
    verification = _get(db, "verifications", retained["verification_id"])
    proposal = _recheck(project, db, verification)
    gap = _get(db, "gaps", proposal["gap_id"])
    manifest = {
        "schema": 1, "type": "robotics-harness-capability", "name": retained["name"],
        "reuse_summary": retained["summary"], "capability_gap": gap["summary"], "scope": gap["scope"],
        "change": proposal["summary"], "artifacts": proposal["artifacts"],
        "failure_summary": _get(db, "failures", gap["failure_id"])["summary"],
        "evidence": {key: verification[key] for key in ("status", "controls_sha256", "baseline", "regression")},
        "retained": retained["created"],
    }
    requested = args.destination.absolute()
    destination = requested.parent.resolve() / requested.name
    state = project.state.resolve()
    if destination == state or state in destination.parents:
        raise HarnessError("export destination must be outside the project state directory")
    if destination.suffix.lower() != ".zip":
        raise HarnessError("export destination must be a .zip file")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent, prefix=".capability-") as temp:
        archive = Path(temp) / "capability.zip"
        _write_bundle(project, archive, manifest, proposal["artifacts"])
        with archive.open("rb") as stream:
            os.fsync(stream.fileno())
        archive_limit = INPUT_LIMIT + 1024 * 1024
        identity = file_identity(archive, limit=archive_limit)
        try:
            os.link(archive, destination)
        except FileExistsError:
            try:
                reused = file_identity(destination, limit=archive_limit) == identity
            except (OSError, HarnessError):
                reused = False
            if not reused:
                raise HarnessError(f"export already exists with different contents: {destination}") from None
        else:
            reused = False
    return {"path": str(destination), "name": retained["name"], "retained_id": retained["id"],
            "reused": reused, **identity}


def _positive_id(value):
    number = int(value)
    if not 1 <= number <= 2 ** 63 - 1:
        raise ValueError("expected a positive SQLite integer")
    return number


def register(commands):
    group = commands.add_parser("capability", help="verify and reuse improvements from failed investigations")
    subcommands = group.add_subparsers(dest="capability_command", required=True)
    descriptions = {
        "status": "read the local improvement ledger",
        "failure": "record a verified failed attempt",
        "gap": "describe the investigative capability the failure exposed",
        "propose": "capture the exact reusable changes to test",
        "verify": "compare the baseline and regression under the same controls",
        "retain": "retain a verified change for deliberate reuse",
        "export": "write a retained capability and evidence manifest to a local ZIP",
    }
    parsers = {name: subcommands.add_parser(name, help=description) for name, description in descriptions.items()}
    for parser in parsers.values():
        parser.add_argument("project", type=Path)
    for name in ("failure", "verify"):
        parsers[name].add_argument("--run", required=True)
        parsers[name].add_argument("--attempt", type=_positive_id)
    for name in ("failure", "gap", "propose", "retain"):
        parsers[name].add_argument("--summary", required=True)
    parsers["gap"].add_argument("failure", type=_positive_id)
    parsers["gap"].add_argument("--scope", required=True)
    parsers["propose"].add_argument("gap", type=_positive_id)
    parsers["propose"].add_argument("--artifact", nargs=2, action="append", required=True,
                                    metavar=("INPUT_NAME", "FILE"))
    parsers["verify"].add_argument("proposal", type=_positive_id)
    parsers["retain"].add_argument("proposal", type=_positive_id)
    parsers["retain"].add_argument("--name", required=True)
    parsers["export"].add_argument("retained", type=_positive_id)
    parsers["export"].add_argument("destination", type=Path)


def dispatch(args):
    command = args.capability_command
    with Project(args.project, readonly=True) as project:
        if command == "status":
            return capability_status(project), 0
        project.db.execute("BEGIN")
        with _database(project, write=command != "export") as db:
            if db is None:
                raise HarnessError("no capability records have been created in this project")
            match command:
                case "failure":
                    return _failure(project, db, args), 0
                case "gap":
                    return _gap(db, args), 0
                case "propose":
                    return _propose(project, db, args), 0
                case "verify":
                    result = _verify(project, db, args)
                    return result, int(result["status"] != "improved")
                case "retain":
                    return _retain(project, db, args), 0
                case "export":
                    return _export(project, db, args), 0
    raise HarnessError("unknown capability command")
