"""Project-local coordination for human and host-native specialists."""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from importlib.resources import files
import json
import os
from pathlib import Path
import secrets
import sqlite3
import tempfile
import time
import tomllib

from .records import (HarnessError, RESULT, canonical, digest, file_identity, open_regular,
                      read_json, text_field, unique_keys)
from .runner import verify
from .store import Project, timestamp


ROLES = {
    "plan": "robotics-systems",
    "experiment": "robotics-experiment",
    "diagnosis": "robotics-diagnosis",
    "review": "robotics-evidence-review",
    "safety": "robotics-safety-scope",
}
CLAIMS = ("hypothesis", "observation", "met", "not_met")
DECISIONS = ("supported", "needs_evidence", "rejected")
ARTIFACTS = (RESULT, "stdout.log", "stderr.log")
MAX_LEASE_SECONDS = 3600
MAX_ACTIVE_LEASES = 4
MAX_REFERENCES = 20
CONTEXT_RECORDS = 12
INLINE_RESULT_BYTES = 16_384
DB_VERSION = 1
SCHEMA = (
    """CREATE TABLE settings (
           singleton INTEGER PRIMARY KEY CHECK (singleton = 1), pause_reason TEXT)""",
    "INSERT INTO settings VALUES (1, NULL)",
    """CREATE TABLE tasks (
           id INTEGER PRIMARY KEY, kind TEXT NOT NULL, objective TEXT NOT NULL,
           run_id TEXT, intake TEXT NOT NULL, finding_id INTEGER REFERENCES findings(id),
           state TEXT NOT NULL DEFAULT 'queued', assignee TEXT, token_sha256 TEXT,
           expires REAL, claim_count INTEGER NOT NULL DEFAULT 0, packet TEXT, submission_sha256 TEXT,
           created TEXT NOT NULL, updated TEXT NOT NULL)""",
    """CREATE TABLE findings (
           id INTEGER PRIMARY KEY, task_id INTEGER NOT NULL UNIQUE REFERENCES tasks(id),
           author TEXT NOT NULL, report TEXT NOT NULL, created TEXT NOT NULL)""",
    """CREATE TABLE reviews (
           id INTEGER PRIMARY KEY, task_id INTEGER NOT NULL UNIQUE REFERENCES tasks(id),
           finding_id INTEGER NOT NULL REFERENCES findings(id),
           reviewer TEXT NOT NULL, report TEXT NOT NULL, created TEXT NOT NULL)""",
    """CREATE TABLE events (
           id INTEGER PRIMARY KEY, task_id INTEGER REFERENCES tasks(id), action TEXT NOT NULL,
           detail TEXT NOT NULL, created TEXT NOT NULL)""",
    "PRAGMA user_version = 1",
)


def _profile_file(name):
    return files("robotics_harness").joinpath("resources", "profiles", f"{name}.toml")


def _profile(kind):
    return {"kind": kind, **tomllib.loads(_profile_file(ROLES[kind]).read_text(encoding="utf-8"))}


def profiles():
    """Describe the roles usable in a handoff, in routing order."""
    return [_profile(kind) for kind in ROLES]


def install_profiles(destination):
    destination = destination.resolve()
    payloads = {name: _profile_file(name).read_bytes() for name in ROLES.values()}

    def already_installed(path, expected):
        if path.is_symlink() or (path.exists() and (not path.is_file() or path.read_bytes() != expected)):
            raise HarnessError(f"profile already exists with different contents: {path}")
        return path.is_file()

    destination.mkdir(parents=True, exist_ok=True)
    for name, payload in payloads.items():
        already_installed(destination / f"{name}.toml", payload)
    installed = []
    unchanged = []
    for name, payload in payloads.items():
        target = destination / f"{name}.toml"
        if already_installed(target, payload):
            unchanged.append(str(target))
            continue
        with tempfile.TemporaryDirectory(dir=destination) as staging:
            source = Path(staging) / target.name
            source.write_bytes(payload)
            try:
                os.link(source, target)
            except FileExistsError:
                if not already_installed(target, payload):
                    raise
                unchanged.append(str(target))
            else:
                installed.append(str(target))
    return {"directory": str(destination), "installed": installed, "unchanged": unchanged}


@contextmanager
def _database(project, *, write=False):
    path = project.state / "team.sqlite3"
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
            if version == 0 and write:
                for statement in SCHEMA:
                    db.execute(statement)
            elif version == 0 and not db.execute("SELECT 1 FROM sqlite_master").fetchone():
                yield None
                return
            elif version != DB_VERSION:
                raise HarnessError("unsupported team database schema")
            yield db


def _short_text(value, name, limit=4000):
    text_field(value, name)
    if len(value) > limit:
        raise HarnessError(f"{name} exceeds {limit} characters")
    return value.strip()


def _iso_seconds(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec="milliseconds")


def _event(db, action, task_id=None, **detail):
    db.execute("INSERT INTO events (task_id, action, detail, created) VALUES (?, ?, ?, ?)",
               (task_id, action, canonical(detail).decode(), timestamp()))


def _pause_reason(db):
    return db.execute("SELECT pause_reason FROM settings").fetchone()[0]


def _require_resumed(db):
    if _pause_reason(db) is not None:
        raise HarnessError("specialist coordination is paused; resume before routing, claiming, or submitting")


def _task_row(db, task_id):
    if not 1 <= task_id <= (2 ** 63 - 1):
        raise HarnessError("specialist task ID must be a positive SQLite integer")
    row = db.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if row is None:
        raise HarnessError(f"unknown specialist task {task_id}")
    return row


def _finding(db, finding_id):
    if not 1 <= finding_id <= (2 ** 63 - 1):
        raise HarnessError("specialist finding ID must be a positive SQLite integer")
    row = db.execute("SELECT * FROM findings WHERE id = ?", (finding_id,)).fetchone()
    if row is None:
        raise HarnessError(f"unknown specialist finding {finding_id}")
    return _report_record(row)


def _report_record(row):
    record = dict(row)
    report = json.loads(record.pop("report"))
    return {**record, **report}


def _task(row, now):
    task = {key: row[key] for key in ("id", "kind", "objective", "run_id", "finding_id", "assignee",
                                     "claim_count", "created", "updated")}
    expires = row["expires"]
    state = row["state"]
    if state == "claimed" and expires <= now:
        state = "expired"
    task.update(profile=ROLES[row["kind"]], state=state,
                lease_expires=_iso_seconds(expires) if expires is not None else None,
                intake_sha256=digest(json.loads(row["intake"])))
    return task


def team_status(project):
    """Read coordinator state without initializing its database."""
    with _database(project) as db:
        result = {"project": str(project.root), "paused": False, "pause_reason": None,
                  "tasks": [], "findings": [], "reviews": [], "events": []}
        if db is None:
            return result
        reason = _pause_reason(db)
        now = time.time()
        result.update(
            paused=reason is not None,
            pause_reason=reason,
            tasks=[_task(row, now) for row in db.execute("SELECT * FROM tasks ORDER BY id")],
            findings=[_report_record(row) for row in db.execute("SELECT * FROM findings ORDER BY id")],
            reviews=[_report_record(row) for row in db.execute("SELECT * FROM reviews ORDER BY id")],
            events=[dict(row, detail=json.loads(row["detail"]))
                    for row in db.execute("SELECT * FROM events ORDER BY id")],
        )
        return result


def _route(project, db, args):
    _require_resumed(db)
    objective = _short_text(args.objective, "objective")
    run_id = args.run
    intake = canonical(project.intake()).decode()
    if args.kind == "review":
        if args.finding is None:
            raise HarnessError("review tasks require --finding")
        finding = _finding(db, args.finding)
        original = _task_row(db, finding["task_id"])
        if run_id is not None and run_id != original["run_id"]:
            raise HarnessError("review run must match the original finding's run")
        run_id = original["run_id"]
        intake = original["intake"]
    elif args.finding is not None:
        raise HarnessError("--finding applies only to review tasks")
    if run_id is not None:
        project.run_row(run_id)
    now = timestamp()
    task_id = db.execute(
        """INSERT INTO tasks (kind, objective, run_id, intake, finding_id, created, updated)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (args.kind, objective, run_id, intake, args.finding, now, now),
    ).lastrowid
    _event(db, "routed", task_id, profile=ROLES[args.kind])
    return _task(_task_row(db, task_id), time.time())


def _report_contract(kind):
    base = {"summary": "Nonempty text", "limitations": "Nonempty text",
            "references": {"max_items": MAX_REFERENCES,
                           "use": "Copy the reference objects from the packet or identify newer records in scope."}}
    if kind == "review":
        return {**base, "decision": list(DECISIONS)}
    claims = CLAIMS if kind in ("experiment", "diagnosis") else CLAIMS[:2]
    return {**base, "claim": list(claims)}


def _item(reference, value):
    return {"reference": reference, "record": value}


def _attempt_context(project, run_id, attempt):
    number = attempt["attempt"]
    observation = {key: value for key, value in attempt.items()
                   if key not in ("command", "execution_context")}
    artifacts = []
    for artifact, identity in attempt["files"].items():
        path = project.attempt_path(run_id, number) / artifact
        record = {"path": str(path), **identity}
        if artifact == RESULT and identity["bytes"] <= INLINE_RESULT_BYTES:
            try:
                with open_regular(path) as source:
                    data = source.read(INLINE_RESULT_BYTES + 1)
                if {"bytes": len(data), "sha256": sha256(data).hexdigest()} != identity:
                    raise HarnessError("result identity differs from the captured artifact")
                result = json.loads(data, object_pairs_hook=unique_keys)
                canonical(result)
                record["result"] = result
            except (OSError, HarnessError, ValueError, RecursionError) as exc:
                record["read_error"] = str(exc)
        artifacts.append(_item({"type": "attempt", "run_id": run_id, "attempt": number,
                                "artifact": artifact}, record))
    observation["artifacts"] = artifacts
    return _item({"type": "attempt", "run_id": run_id, "attempt": number}, observation)


def _build_packet(project, db, row):
    task = _task(row, time.time())
    run_id = row["run_id"]
    intake = project.intake()
    packet = {
        "schema": 1,
        "project": str(project.root),
        "task": task,
        "profile": _profile(task["kind"]),
        "scope": {"authority": "offline and simulation only", "hardware_execution": False},
        "intake": _item({"type": "intake"}, json.loads(row["intake"])),
        "current_intake_sha256": digest(intake),
        "handoff_intake_changed": digest(intake) != task["intake_sha256"],
        "plan": None, "attempts": [], "notes": [], "external_evidence": [],
        "report_contract": _report_contract(task["kind"]),
    }
    packet["finding"] = _finding(db, row["finding_id"]) if row["finding_id"] else None
    status = project.status(run_id) if run_id else None
    if status is not None:
        run = status["runs"][0]
        try:
            plan = project.checked_plan(run_id)
        except (OSError, HarnessError) as exc:
            packet["plan_error"] = str(exc)
        else:
            spec = {key: value for key, value in plan["spec"].items() if key != "argv"}
            packet["plan"] = _item({"type": "plan", "run_id": run_id},
                                   {"path": run["plan_file"], "sha256": run["plan_sha256"],
                                    "spec": spec, "input_identities": plan["inputs"],
                                    "intake_changed": run["intake_changed"]})
        attempts = run["attempts"]
        packet["attempts"] = [_attempt_context(project, run_id, attempt)
                              for attempt in attempts[-CONTEXT_RECORDS:]]
        packet["attempts_omitted"] = max(0, len(attempts) - CONTEXT_RECORDS)
    notes = project.db.execute(
        """SELECT old.*, new.id AS superseded_by FROM notes old
           LEFT JOIN notes new ON new.supersedes = old.id
           WHERE old.run_id IS NULL OR old.run_id = ? ORDER BY old.id DESC LIMIT ?""",
        (run_id, CONTEXT_RECORDS),
    ).fetchall()
    packet["notes"] = [_item({"type": "note", "id": note["id"]}, dict(note)) for note in reversed(notes)]
    evidence = project.evidence_records(run_id)
    if run_id is None:
        evidence = [item for item in evidence if item["run_id"] is None]
    packet["external_evidence"] = [
        _item({"type": "evidence", "id": record["id"]}, dict(record, path=str(project.state / record["file"])))
        for record in evidence[-CONTEXT_RECORDS:]
    ]
    return packet


def _claim(project, db, args):
    _require_resumed(db)
    assignee = _short_text(args.assignee, "assignee", 120)
    if not 1 <= args.lease_seconds <= MAX_LEASE_SECONDS:
        raise HarnessError(f"lease duration must be between 1 and {MAX_LEASE_SECONDS} seconds")
    row = _task_row(db, args.task)
    now = time.time()
    if _task(row, now)["state"] not in ("queued", "expired"):
        raise HarnessError("only queued or expired tasks can be claimed")
    active = db.execute("SELECT COUNT(*) FROM tasks WHERE state = 'claimed' AND expires > ?", (now,)).fetchone()[0]
    if active >= MAX_ACTIVE_LEASES:
        raise HarnessError(f"project already has {MAX_ACTIVE_LEASES} active leases")
    if row["finding_id"] is not None:
        author = _finding(db, row["finding_id"])["author"]
        if author.casefold() == assignee.casefold():
            raise HarnessError("the finding author cannot claim its independent review")
    packet = _build_packet(project, db, row)
    token = "lease_" + secrets.token_urlsafe(32)
    expires = time.time() + args.lease_seconds
    db.execute(
        """UPDATE tasks SET state = 'claimed', assignee = ?, token_sha256 = ?, expires = ?,
                            claim_count = claim_count + 1, updated = ? WHERE id = ?""",
        (assignee, digest(token), expires, timestamp(), args.task),
    )
    task = _task(_task_row(db, args.task), time.time())
    packet["task"] = task
    db.execute("UPDATE tasks SET packet = ? WHERE id = ?", (canonical(packet).decode(), args.task))
    _event(db, "claimed", args.task, assignee=assignee, lease_expires=task["lease_expires"],
           claim_count=task["claim_count"])
    return {"task": task, "lease_token": token, "packet": packet}


def _reset(db, args):
    row = _task_row(db, args.task)
    if row["state"] in ("completed", "cancelled"):
        raise HarnessError("completed and cancelled tasks cannot be reassigned or cancelled")
    reason = _short_text(args.reason, "reason")
    state = "queued" if args.team_command == "reassign" else "cancelled"
    db.execute("""UPDATE tasks SET state = ?, assignee = NULL, token_sha256 = NULL,
                                   expires = NULL, packet = NULL, updated = ? WHERE id = ?""",
               (state, timestamp(), args.task))
    _event(db, args.team_command, args.task, reason=reason, previous_assignee=row["assignee"])
    return _task(_task_row(db, args.task), time.time())


def _set_pause(db, args):
    reason = _short_text(args.reason, "pause reason") if args.team_command == "pause" else None
    previous = _pause_reason(db)
    if reason != previous:
        db.execute("UPDATE settings SET pause_reason = ?", (reason,))
        if reason is not None:
            for row in db.execute("SELECT id, assignee FROM tasks WHERE state = 'claimed'").fetchall():
                _event(db, "lease_revoked", row["id"], reason=reason, previous_assignee=row["assignee"])
            db.execute("""UPDATE tasks SET state = 'queued', assignee = NULL, token_sha256 = NULL,
                                           expires = NULL, packet = NULL, updated = ? WHERE state = 'claimed'""",
                       (timestamp(),))
        _event(db, args.team_command, reason=reason, previous_reason=previous)
    return {"paused": reason is not None, "pause_reason": reason}


def _reference_shape(reference):
    if not isinstance(reference, dict) or not isinstance(reference.get("type"), str):
        raise HarnessError("each reference must be an object with a type")
    kind = reference["type"]
    keys = {
        "intake": {"type"},
        "plan": {"type", "run_id"},
        "attempt": {"type", "run_id", "attempt"},
        "note": {"type", "id"},
        "evidence": {"type", "id"},
    }
    expected = keys.get(kind)
    if expected is None:
        raise HarnessError(f"unknown specialist reference type: {kind!r}")
    if kind == "attempt" and "artifact" in reference:
        if reference["artifact"] not in ARTIFACTS:
            raise HarnessError("attempt artifact must be result.json, stdout.log, or stderr.log")
        expected = expected | {"artifact"}
    if reference.keys() != expected:
        raise HarnessError(f"{kind} reference fields must be {', '.join(sorted(expected))}")
    return kind


def _resolve(project, row, reference):
    kind = _reference_shape(reference)
    run_id = row["run_id"]
    if kind == "intake":
        return {"sha256": digest(json.loads(row["intake"]))}
    if kind == "note":
        note_id = reference["id"]
        if type(note_id) is not int or not 1 <= note_id <= (2 ** 63 - 1):
            raise HarnessError("note reference requires a positive SQLite integer ID")
        note = project.db.execute(
            """SELECT old.*, new.id AS superseded_by FROM notes old
               LEFT JOIN notes new ON new.supersedes = old.id WHERE old.id = ?""",
            (note_id,),
        ).fetchone()
        if note is None or note["run_id"] not in (None, run_id):
            raise HarnessError(f"unknown or out-of-scope note {note_id}")
        return {"sha256": digest(dict(note)), "superseded_by": note["superseded_by"]}
    if kind == "evidence":
        evidence_id = reference["id"]
        if not isinstance(evidence_id, str) or len(evidence_id) != 32:
            raise HarnessError("external evidence reference requires its 32-character ID")
        evidence = project.db.execute("SELECT record FROM evidence WHERE id = ?", (evidence_id,)).fetchone()
        record = json.loads(evidence["record"]) if evidence else None
        if record is None or record["run_id"] != run_id:
            raise HarnessError(f"unknown or out-of-scope external evidence {evidence_id}")
        identity = file_identity(project.state / "evidence" / evidence_id)
        if identity != {"sha256": record["sha256"], "bytes": record["bytes"]}:
            raise HarnessError(f"external evidence changed: {evidence_id}")
        return {**identity, "environment": record["environment"], "stage": record["stage"],
                "assessment": "operator_attestation"}
    if run_id is None or reference["run_id"] != run_id:
        raise HarnessError("plan and attempt references must match the specialist task's run")
    if kind == "plan":
        return {"sha256": digest(project.checked_plan(run_id))}
    number = reference["attempt"]
    if type(number) is not int or not 1 <= number <= 100:
        raise HarnessError("attempt reference requires an attempt number between 1 and 100")
    attempt = next((item for item in project.attempts(run_id) if item["attempt"] == number), None)
    if attempt is None:
        raise HarnessError(f"attempt {number} does not exist for run {run_id}")
    artifact = reference.get("artifact")
    if artifact is None:
        return {"sha256": digest({key: value for key, value in attempt.items() if key != "directory"}),
                "environment": attempt["environment"], "status": attempt["status"]}
    identity = attempt["files"].get(artifact)
    if identity is None:
        raise HarnessError(f"attempt {number} did not retain {artifact}")
    if file_identity(project.attempt_path(run_id, number) / artifact) != identity:
        raise HarnessError(f"attempt {number} artifact changed: {artifact}")
    return {**identity, "environment": attempt["environment"], "status": attempt["status"]}


def _resolve_references(project, row, references):
    if not isinstance(references, list) or len(references) > MAX_REFERENCES:
        raise HarnessError(f"references must be a list of at most {MAX_REFERENCES} objects")
    resolved = []
    seen = set()
    for reference in references:
        identity = _resolve(project, row, reference)
        key = canonical(reference)
        if key in seen:
            raise HarnessError("report contains a duplicate evidence reference")
        seen.add(key)
        resolved.append({"reference": reference, "identity": identity})
    return resolved


def _metric_proof(project, run_id, claim, references):
    outcome_refs = [entry for entry in references
                    if entry["reference"].get("artifact") == RESULT]
    if run_id is None or not outcome_refs:
        raise HarnessError("metric verdict requires a captured result.json from the task's run")
    verified = verify(project, run_id)
    if not (verified["settled"] and verified["integrity"]):
        raise HarnessError("metric verdict requires a settled, verified run")
    for entry in outcome_refs:
        ref = entry["reference"]
        attempt = next((item for item in verified["attempts"] if item["attempt"] == ref["attempt"]), None)
        if (attempt and attempt["status"] == "evaluated" and attempt["verdict"] == claim
                and attempt["files"][RESULT]["sha256"] == entry["identity"]["sha256"]):
            return {"run_id": run_id, "attempt": ref["attempt"], "environment": verified["environment"],
                    "plan_sha256": verified["plan_sha256"], "expectation": verified["expectation"],
                    "value": attempt["metrics"][verified["expectation"]["metric"]], "verdict": claim,
                    "result_sha256": entry["identity"]["sha256"]}
    raise HarnessError(f"no cited captured result satisfies the metric verdict {claim!r}")


def _report(project, db, row, report):
    contract = _report_contract(row["kind"])
    if report.keys() != contract.keys():
        raise HarnessError(f"report fields must be {', '.join(sorted(contract))}")
    result = {key: _short_text(report[key], key) for key in ("summary", "limitations")}
    choice = "decision" if row["kind"] == "review" else "claim"
    value = report[choice]
    if value not in contract[choice]:
        raise HarnessError(f"{choice} must be one of {', '.join(contract[choice])}")
    result[choice] = value
    references = _resolve_references(project, row, report["references"])
    result["references"] = references
    if value == "observation" and not references:
        raise HarnessError("an observation requires at least one local record reference")
    if value in ("met", "not_met"):
        result["metric_proof"] = _metric_proof(project, row["run_id"], value, references)
    if value != "supported":
        return result

    finding = _finding(db, row["finding_id"])
    if finding["claim"] == "hypothesis":
        raise HarnessError("a hypothesis requires an observed finding before it can be supported")
    original = _task_row(db, finding["task_id"])
    originals = [entry["reference"] for entry in finding["references"]]
    if _resolve_references(project, original, originals) != finding["references"]:
        raise HarnessError("the finding's referenced records have changed")
    if not any(entry in finding["references"] for entry in references):
        raise HarnessError("supporting review must cite at least one of the finding's exact references")
    result["assessment_basis"] = "reviewer_judgment"
    if "metric_proof" in finding:
        proof = _metric_proof(project, row["run_id"], finding["claim"], references)
        if proof != finding["metric_proof"]:
            raise HarnessError("review must verify the same captured outcome as the original finding")
        result["metric_proof"] = proof
        result["assessment_basis"] = "verified_metric"
    return result


def _submit(project, db, args):
    _require_resumed(db)
    row = _task_row(db, args.task)
    if row["token_sha256"] is None or not secrets.compare_digest(row["token_sha256"], digest(args.lease)):
        raise HarnessError("lease token is incorrect or was revoked")
    report = read_json(args.report)
    if row["state"] == "completed":
        if row["submission_sha256"] != digest(report):
            raise HarnessError("task already completed with a different report")
        table = "reviews" if row["kind"] == "review" else "findings"
        return _report_record(db.execute(f"SELECT * FROM {table} WHERE task_id = ?", (args.task,)).fetchone())
    if _task(row, time.time())["state"] != "claimed":
        raise HarnessError("lease has expired; reclaim the task before submitting")
    result = _report(project, db, row, report)
    if _task(row, time.time())["state"] != "claimed":
        raise HarnessError("lease expired while validating; reclaim the task before submitting")
    now = timestamp()
    payload = canonical(result).decode()
    if row["kind"] == "review":
        table = "reviews"
        cursor = db.execute(
            """INSERT INTO reviews (task_id, finding_id, reviewer, report, created)
               VALUES (?, ?, ?, ?, ?)""",
            (args.task, row["finding_id"], row["assignee"], payload, now),
        )
    else:
        table = "findings"
        cursor = db.execute("INSERT INTO findings (task_id, author, report, created) VALUES (?, ?, ?, ?)",
                            (args.task, row["assignee"], payload, now))
    db.execute(
        """UPDATE tasks SET state = 'completed', expires = NULL, submission_sha256 = ?, updated = ? WHERE id = ?""",
        (digest(report), now, args.task),
    )
    _event(db, "submitted", args.task, record_type=table, record_id=cursor.lastrowid)
    return _report_record(db.execute(f"SELECT * FROM {table} WHERE id = ?", (cursor.lastrowid,)).fetchone())


def _compare(project, db, left_id, right_id):
    left, right = _finding(db, left_id), _finding(db, right_id)
    reports = []
    for finding in (left, right):
        task = _task_row(db, finding["task_id"])
        try:
            refs = [entry["reference"] for entry in finding["references"]]
            current = _resolve_references(project, task, refs)
            issue = None if current == finding["references"] else "record identities changed since submission"
            if issue is None and "metric_proof" in finding:
                if _metric_proof(project, task["run_id"], finding["claim"], current) != finding["metric_proof"]:
                    issue = "metric proof changed since submission"
        except (HarnessError, OSError) as exc:
            issue = str(exc)
        reports.append({
            "finding": finding, "run_id": task["run_id"], "reference_error": issue,
            "reviews": [_report_record(row) for row in db.execute(
                "SELECT * FROM reviews WHERE finding_id = ? ORDER BY id", (finding["id"],))],
        })
    shared = [entry for entry in left["references"] if entry in right["references"]]
    return {"left": reports[0], "right": reports[1], "shared_references": shared,
            "same_claim": left["claim"] == right["claim"]}


def register(commands):
    team = commands.add_parser("team", help="coordinate human and host-native specialists")
    group = team.add_subparsers(dest="team_command", required=True)
    group.add_parser("profiles", help="list specialist profiles and routing purposes")
    install = group.add_parser("install-profiles", help="install Codex profiles into a selected agents directory")
    install.add_argument("directory", type=Path)
    group.add_parser("status", help="read tasks, findings, reviews and activity").add_argument("project", type=Path)
    route = group.add_parser("route", help="create a bounded specialist assignment")
    route.add_argument("project", type=Path)
    route.add_argument("--kind", choices=ROLES, required=True)
    route.add_argument("--objective", required=True)
    route.add_argument("--run")
    route.add_argument("--finding", type=int)
    for name, help_text in (
        ("claim", "claim a queued or expired task and freeze its handoff"),
        ("packet", "read the frozen handoff or inspect the current context"),
        ("submit", "submit a finding or review with evidence references"),
        ("reassign", "revoke the lease and return the task to the queue"),
        ("cancel", "close an unfinished task and revoke its lease"),
    ):
        command = group.add_parser(name, help=help_text)
        command.add_argument("project", type=Path)
        command.add_argument("task", type=int)
        if name == "claim":
            command.add_argument("--assignee", required=True)
            command.add_argument("--lease-seconds", type=int, default=900)
        elif name == "packet":
            command.add_argument("--current", action="store_true")
        elif name == "submit":
            command.add_argument("--lease", required=True)
            command.add_argument("--report", type=Path, required=True)
        else:
            command.add_argument("--reason", required=True)
    pause = group.add_parser("pause", help="pause coordination and revoke open leases")
    pause.add_argument("project", type=Path)
    pause.add_argument("--reason", required=True)
    group.add_parser("resume", help="resume coordination").add_argument("project", type=Path)
    compare = group.add_parser("compare", help="compare two findings and their independent reviews")
    compare.add_argument("project", type=Path)
    compare.add_argument("left", type=int)
    compare.add_argument("right", type=int)


def dispatch(args):
    command = args.team_command
    if command == "profiles":
        return profiles(), 0
    if command == "install-profiles":
        return install_profiles(args.directory), 0
    with Project(args.project, readonly=True) as project:
        if command == "status":
            return team_status(project), 0
        project.db.execute("BEGIN")
        with _database(project, write=command not in ("packet", "compare")) as db:
            if db is None:
                raise HarnessError("no specialist tasks have been routed in this project")
            match command:
                case "route":
                    return _route(project, db, args), 0
                case "claim":
                    return _claim(project, db, args), 0
                case "packet":
                    row = _task_row(db, args.task)
                    if row["packet"] is not None and not args.current:
                        return json.loads(row["packet"]), 0
                    return _build_packet(project, db, row), 0
                case "submit":
                    return _submit(project, db, args), 0
                case "reassign" | "cancel":
                    return _reset(db, args), 0
                case "pause" | "resume":
                    return _set_pause(db, args), 0
                case "compare":
                    return _compare(project, db, args.left, args.right), 0
    raise HarnessError("unknown team command")
