"""Local project records and frozen experiment inputs."""

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
from pathlib import Path
import re
import sqlite3
import tempfile
import uuid

from .records import (ENVIRONMENTS, HarnessError, canonical, copy_file, digest,
                      file_identity, read_json, text_field, validate_intake,
                      validate_spec, write_json)


SCHEMA = """
CREATE TABLE runs (id TEXT PRIMARY KEY, plan_sha TEXT NOT NULL, created TEXT NOT NULL);
CREATE TABLE attempts (
    run_id TEXT NOT NULL REFERENCES runs(id),
    number INTEGER NOT NULL,
    report TEXT NOT NULL,
    PRIMARY KEY (run_id, number)
);
CREATE TABLE notes (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    run_id TEXT REFERENCES runs(id),
    supersedes INTEGER UNIQUE REFERENCES notes(id),
    created TEXT NOT NULL
);
CREATE TABLE evidence (
    id TEXT PRIMARY KEY,
    run_id TEXT REFERENCES runs(id),
    record TEXT NOT NULL
);
PRAGMA user_version = 1;
"""
NOTE_KINDS = ("observation", "hypothesis", "decision", "failure", "conclusion")
STAGES = ("source", "built", "persisted", "loaded", "executed", "outcome", "committed")


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def init_project(root, task, success):
    root = root.resolve()
    intake = {"task": task, "success": success, "environment": "unknown",
              "platform": "unknown", "frames": [], "sensors": [],
              "constraints": [], "assumptions": [], "resources": {},
              "stop_conditions": [], "authority": "offline and simulation only"}
    validate_intake(intake)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    state = root / ".harness"
    if (root / "project.json").exists() or state.exists():
        raise HarnessError(f"project already initialized or partially present: {root}")
    state.mkdir(mode=0o700)
    with (root / "project.json").open("xb") as stream:
        stream.write(canonical(intake) + b"\n")
    (state / "runs").mkdir()
    (state / "evidence").mkdir()
    connection = sqlite3.connect(state / "store.sqlite3")
    try:
        connection.executescript(SCHEMA)
    finally:
        connection.close()
    return {"project": str(root), "intake": intake}


class Project:
    def __init__(self, root, *, readonly=False):
        self.root = root.resolve()
        self.state = self.root / ".harness"
        database = self.state / "store.sqlite3"
        if not database.is_file():
            raise HarnessError(f"no harness project at {self.root}. Run init first.")
        mode = "ro" if readonly else "rw"
        self.db = sqlite3.connect(f"{database.as_uri()}?mode={mode}", uri=True, timeout=10)
        self.db.row_factory = sqlite3.Row
        if self.db.execute("PRAGMA user_version").fetchone()[0] != 1:
            self.db.close()
            raise HarnessError("unsupported project database schema")
        self.db.execute("PRAGMA foreign_keys = ON")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()

    @contextmanager
    def exclusive(self):
        with (self.state / "run.lock").open("ab") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise HarnessError("project busy. An experiment or an inherited adapter lock is still active.") from exc
            # Closing this descriptor releases the lock when the adapter also closes it.
            yield lock.fileno()

    def intake(self):
        value = read_json(self.root / "project.json")
        validate_intake(value)
        return value

    def prepare(self, spec_path):
        spec_path = spec_path.absolute()
        return self.prepare_spec(read_json(spec_path), spec_path.parent)

    def prepare_spec(self, spec, base):
        validate_spec(spec)
        intake = self.intake()
        base = base.resolve()
        run_root = self.state / "runs"
        with self.exclusive(), tempfile.TemporaryDirectory(dir=run_root, prefix="prepare-") as temp:
            staging = Path(temp) / "snapshot"
            files = staging / "inputs"
            files.mkdir(parents=True)
            identities = {}
            for name in spec["inputs"]:
                source = base / name
                if source.resolve() != source:
                    raise HarnessError(f"input contains a symlink: {name}")
                target = files / name
                copy_file(source, target)
                identities[name] = file_identity(target)
            plan = {"spec": spec, "intake": intake, "inputs": identities}
            plan_sha = digest(plan)
            run_id = plan_sha[:20]
            existing = self.db.execute("SELECT plan_sha FROM runs WHERE id = ?", (run_id,)).fetchone()
            if existing:
                if existing["plan_sha"] != plan_sha:
                    raise HarnessError("run ID collision. Add a replicate label to the experiment.")
                self.checked_plan(run_id)
                return {"run_id": run_id, "plan_sha256": plan_sha, "reused": True}
            write_json(staging / "plan.json", plan)
            destination = run_root / run_id
            if destination.exists():
                # Recover a snapshot rename completed just before a process stopped.
                self.check_snapshot(destination, plan_sha)
            else:
                staging.rename(destination)
            with self.db:
                self.db.execute("INSERT INTO runs VALUES (?, ?, ?)", (run_id, plan_sha, timestamp()))
            return {"run_id": run_id, "plan_sha256": plan_sha, "reused": False}

    def run_path(self, run_id):
        if not re.fullmatch(r"[a-f0-9]{20}", run_id):
            raise HarnessError(f"invalid run ID: {run_id!r}")
        return self.state / "runs" / run_id

    def run_row(self, run_id):
        self.run_path(run_id)
        row = self.db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            raise HarnessError(f"unknown run {run_id}")
        return row

    def attempt_path(self, run_id, number):
        return self.run_path(run_id) / "attempts" / str(number)

    @staticmethod
    def check_snapshot(root, plan_sha):
        plan = read_json(root / "plan.json")
        if digest(plan) != plan_sha:
            raise HarnessError(f"plan digest mismatch: {root.name}")
        for name, expected in plan["inputs"].items():
            if file_identity(root / "inputs" / name) != expected:
                raise HarnessError(f"frozen input digest mismatch: {name}")
        return plan

    def checked_plan(self, run_id):
        row = self.run_row(run_id)
        return self.check_snapshot(self.run_path(run_id), row["plan_sha"])

    def attempts(self, run_id):
        rows = self.db.execute("SELECT number, report FROM attempts WHERE run_id = ? ORDER BY number", (run_id,))
        return [dict(json.loads(row["report"]), directory=str(self.attempt_path(run_id, row["number"])))
                for row in rows]

    def budget(self, resources):
        attempts = [json.loads(row[0]) for row in self.db.execute("SELECT report FROM attempts")]
        seconds = [attempt.get("elapsed_seconds", attempt.get("planned_timeout_seconds")) for attempt in attempts]
        used = sum(value for value in seconds if value is not None)
        limit = resources.get("max_total_seconds")
        attempt_limit = resources.get("max_total_attempts")
        return {"attempts": len(attempts), "accounted_seconds": round(used, 6),
                "unaccounted_attempts": seconds.count(None),
                "remaining_attempts": attempt_limit - len(attempts) if attempt_limit is not None else None,
                "remaining_seconds": limit - used if limit is not None else None}

    def save_attempt(self, report, *, start=False):
        with self.db:
            stored = {key: value for key, value in report.items() if key != "directory"}
            args = canonical(stored).decode(), report["run_id"], report["attempt"]
            if start:
                self.db.execute("INSERT INTO attempts (report, run_id, number) VALUES (?, ?, ?)", args)
            else:
                self.db.execute("UPDATE attempts SET report = ? WHERE run_id = ? AND number = ?", args)

    def note(self, kind, text, run_id, supersedes):
        text_field(text, "note")
        if run_id:
            self.run_row(run_id)
        with self.db:
            if supersedes is not None:
                previous = self.db.execute("SELECT kind FROM notes WHERE id = ?", (supersedes,)).fetchone()
                if previous is None or previous["kind"] != kind:
                    raise HarnessError("superseded note must exist and have the same kind")
                if self.db.execute("SELECT 1 FROM notes WHERE supersedes = ?", (supersedes,)).fetchone():
                    raise HarnessError("note was already superseded. Cite the current note instead.")
            created = timestamp()
            cursor = self.db.execute(
                "INSERT INTO notes (kind, text, run_id, supersedes, created) VALUES (?, ?, ?, ?, ?)",
                (kind, text, run_id, supersedes, created),
            )
            return {"id": cursor.lastrowid, "kind": kind, "text": text, "run_id": run_id,
                    "supersedes": supersedes, "created": created}

    def evidence(self, stage, environment, artifact, summary, run_id):
        text_field(summary, "evidence summary and provenance")
        if run_id:
            self.run_row(run_id)
        evidence_id = uuid.uuid4().hex
        path = Path("evidence") / evidence_id
        try:
            copy_file(artifact, self.state / path)
            identity = file_identity(self.state / path)
            record = {"id": evidence_id, "stage": stage, "environment": environment,
                      "summary": summary, "run_id": run_id, "created": timestamp(),
                      "assessment": "operator_attestation", "file": str(path), **identity}
            with self.db:
                self.db.execute("INSERT INTO evidence VALUES (?, ?, ?)",
                                (evidence_id, run_id, canonical(record).decode()))
        except (OSError, sqlite3.Error, HarnessError):
            (self.state / path).unlink(missing_ok=True)
            raise
        return record

    def evidence_records(self, run_id=None):
        sql = "SELECT record FROM evidence"
        rows = self.db.execute(sql + " WHERE run_id = ?", (run_id,)) if run_id else self.db.execute(sql)
        return sorted((json.loads(row["record"]) for row in rows), key=lambda row: (row["created"], row["id"]))

    def status(self, run_id=None, query=None):
        runs = []
        current = self.intake()
        rows = [self.run_row(run_id)] if run_id else self.db.execute("SELECT * FROM runs ORDER BY created, id")
        for row in rows:
            identifier = row["id"]
            plan_file = self.run_path(identifier) / "plan.json"
            run = {"run_id": identifier, "plan_sha256": row["plan_sha"],
                   "created": row["created"], "plan_file": str(plan_file)}
            try:
                plan = read_json(plan_file)
                if digest(plan) != run["plan_sha256"]:
                    raise HarnessError("plan digest mismatch")
                run.update(question=plan["spec"]["question"], environment=plan["spec"]["environment"],
                           max_attempts=plan["spec"]["max_attempts"], intake_changed=plan["intake"] != current)
            except HarnessError as exc:
                run["plan_error"] = str(exc)
            run["attempts"] = self.attempts(identifier)
            runs.append(run)
        notes = self.db.execute("""SELECT old.*, new.id AS superseded_by FROM notes old
                                   LEFT JOIN notes new ON new.supersedes = old.id
                                   WHERE ? IS NULL OR old.run_id IS NULL OR old.run_id = ?
                                   ORDER BY old.id""", (run_id, run_id))
        matching_notes = [dict(row) for row in notes if not query or query.casefold() in row["text"].casefold()]
        return {"project": str(self.root), "intake": current, "runs": runs,
                "budget": self.budget(current.get("resources", {})),
                "notes": matching_notes, "external_evidence": self.evidence_records(run_id)}
