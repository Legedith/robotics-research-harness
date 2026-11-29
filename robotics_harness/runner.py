"""Bounded execution and verification of explicitly trusted experiment adapters."""

from importlib import metadata
import os
from pathlib import Path
import platform
import selectors
import shutil
import signal
import subprocess
import sys
import time

from . import __version__
from .isolation import bubblewrap
from .records import (ENVIRONMENTS, HarnessError, LOG_LIMIT, RESULT, copy_file,
                      digest, evaluate, file_identity, read_json, validate_spec)
from .store import timestamp


LOGS = ("stdout.log", "stderr.log")


def environment_identity():
    modules = sorted(Path(__file__).parent.glob("*.py"))
    source = digest({module.name: file_identity(module) for module in modules})
    distributions = sorted((dist.metadata.get("Name") or "", dist.version or "")
                           for dist in metadata.distributions())
    return {"harness": __version__, "harness_source_sha256": source, "python": sys.version.split()[0],
            "python_prefix": sys.prefix, "python_distributions_sha256": digest(distributions),
            "system": platform.system(), "kernel": platform.release(),
            "machine": platform.machine()}


def capabilities():
    names = ("git", "uv", "pixi", "docker", "podman", "bwrap", "ros2", "gz", "mujoco")
    return {"runtime": environment_identity(), "python_executable": sys.executable,
            "executing_environments": list(ENVIRONMENTS), "hardware_execution": False,
            "tool_executables": {name: shutil.which(name) for name in names},
            "probe_scope": "executable discovery only"}


def kill_group(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def drain(selector, streams, counts, limits_hit, timeout):
    for key, _ in selector.select(timeout):
        name = key.data
        chunk = os.read(key.fd, 65536)
        if not chunk:
            selector.unregister(key.fileobj)
            continue
        remaining = LOG_LIMIT - counts[name]
        streams[name].write(chunk[:remaining])
        counts[name] += min(remaining, len(chunk))
        if len(chunk) > remaining:
            limits_hit.add(name)


def capture(argv, work, attempt, timeout, lock_fd, report):
    env = {"PATH": os.environ.get("PATH", os.defpath), "LC_ALL": "C",
           "PYTHONHASHSEED": "0", "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    command = sys.executable if argv[0] == "{python}" else argv[0]
    if os.path.dirname(command) and not os.path.isabs(command):
        command = str(work / command)
    resolved = shutil.which(command, path=env["PATH"])
    if not resolved:
        raise HarnessError(f"trusted executable unavailable: {argv[0]}")
    executable = Path(resolved).resolve()
    report["command"] = [str(Path(resolved).absolute()), *argv[1:]]
    report["executable"] = file_identity(executable)
    report["execution_context"]["environment_variables"] = env
    isolated = report["execution_context"]["isolation"] == "bubblewrap"
    launch = bubblewrap(report["command"], work) if isolated else report["command"]
    if isolated:
        report["execution_context"]["sandbox_sha256"] = file_identity(Path(launch[0]).resolve())["sha256"]
    counts = dict.fromkeys(LOGS, 0)
    limits_hit = set()
    with (attempt / LOGS[0]).open("xb") as stdout, (attempt / LOGS[1]).open("xb") as stderr:
        streams = {LOGS[0]: stdout, LOGS[1]: stderr}
        process = subprocess.Popen(launch, cwd=work, env=env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   start_new_session=True, pass_fds=() if isolated else (lock_fd,))
        cleanup_requested = False
        try:
            with process.stdout, process.stderr, selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ, LOGS[0])
                selector.register(process.stderr, selectors.EVENT_READ, LOGS[1])
                deadline = time.monotonic() + timeout
                while process.poll() is None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        report["status"] = "timed_out"
                        break
                    # select can return immediately once both pipes close.
                    if selector.get_map():
                        drain(selector, streams, counts, limits_hit, min(remaining, 0.1))
                    else:
                        time.sleep(min(remaining, 0.05))
                # Close out helpers in the same process group before taking evidence.
                kill_group(process)
                cleanup_requested = True
                drain_deadline = time.monotonic() + 0.5
                while selector.get_map() and time.monotonic() < drain_deadline:
                    drain(selector, streams, counts, limits_hit, 0.05)
        finally:
            # Do not signal the same group twice after a successful SIGKILL.
            # Darwin can reject the redundant signal during process teardown.
            if not cleanup_requested:
                try:
                    kill_group(process)
                except PermissionError as exc:
                    report["cleanup_unconfirmed"] = True
                    report["cleanup_error"] = str(exc)
                    try:
                        process.kill()
                    except (PermissionError, ProcessLookupError):
                        pass
            try:
                report["exit_code"] = process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                report["cleanup_unconfirmed"] = True
            report["truncated_logs"] = sorted(limits_hit)
            for stream in streams.values():
                stream.flush()
                os.fsync(stream.fileno())


def file_records(attempt):
    names = (*LOGS, RESULT)
    return {name: file_identity(attempt / name) for name in names if (attempt / name).is_file()}


def execute(project, run_id):
    with project.exclusive() as lock_fd:
        plan = project.checked_plan(run_id)
        spec = plan["spec"]
        validate_spec(spec)
        intake = project.intake()
        if intake != plan["intake"]:
            raise HarnessError("project intake changed; prepare again against the current constraints")
        resources = intake.get("resources", {})
        if {"max_total_attempts", "max_total_seconds"} & resources.keys():
            budget = project.budget(resources)
            if budget["remaining_attempts"] is not None and budget["remaining_attempts"] <= 0:
                raise HarnessError("project attempt budget exhausted")
            if budget["remaining_seconds"] is not None and (budget["unaccounted_attempts"]
                    or spec["timeout_seconds"] > budget["remaining_seconds"]):
                raise HarnessError("project time budget cannot cover the planned timeout or unaccounted attempts")
        previous = project.attempts(run_id)
        if previous and previous[-1]["status"] == "running":
            raise HarnessError("unreconciled attempt; run recover and inspect the evidence before retrying")
        if any(attempt["verdict"] is not None for attempt in previous):
            raise HarnessError("run already evaluated; prepare a labeled replicate for independent repetition")
        if len(previous) >= spec["max_attempts"]:
            raise HarnessError("attempt budget exhausted; inspect the failure before proposing another plan")
        number = len(previous) + 1
        attempt = project.attempt_path(run_id, number)
        work = attempt / "work"
        report = {"run_id": run_id, "attempt": number, "environment": spec["environment"],
                  "status": "running", "verdict": None, "started": timestamp(),
                  "execution_context": environment_identity(), "exit_code": None,
                  "files": {}, "truncated_logs": [], "directory": str(attempt)}
        report["planned_timeout_seconds"] = spec["timeout_seconds"]
        report["execution_context"]["isolation"] = (
            "bubblewrap" if "bubblewrap" in (intake.get("isolation"), spec.get("isolation")) else "trusted"
        )
        project.save_attempt(report, start=True)
        started = time.monotonic()
        try:
            work.mkdir(parents=True)
            for name, expected in plan["inputs"].items():
                copied = work / name
                copy_file(project.run_path(run_id) / "inputs" / name, copied)
                if file_identity(copied) != expected:
                    raise HarnessError(f"copied input digest mismatch: {name}")
            capture(spec["argv"], work, attempt, spec["timeout_seconds"], lock_fd, report)
            if report.get("cleanup_unconfirmed"):
                report["status"] = "cleanup_unconfirmed"
            elif report["status"] == "timed_out":
                report["error"] = "adapter exceeded the planned time limit"
            elif report["exit_code"] != 0:
                report["status"] = "process_failed"
            else:
                report["status"] = "invalid_result"
                value = read_json(work / RESULT)
                verdict = evaluate(value, spec["expect"])
                copy_file(work / RESULT, attempt / RESULT)
                if value != read_json(attempt / RESULT):
                    raise HarnessError("adapter result changed during evidence capture")
                report.update(status="evaluated", verdict=verdict, metrics=value["metrics"])
        except KeyboardInterrupt:
            report.update(status="interrupted", verdict=None, error="experiment interrupted")
        except (OSError, HarnessError) as exc:
            if report["status"] == "running":
                report["status"] = "launch_failed"
            report["error"] = str(exc)
        try:
            report["files"] = file_records(attempt)
        except (OSError, HarnessError) as exc:
            report.update(status="capture_failed", verdict=None, error=str(exc))
        report.update(finished=timestamp(), elapsed_seconds=round(time.monotonic() - started, 6))
        project.save_attempt(report)
        return report


def recover(project, run_id):
    with project.exclusive():
        project.run_row(run_id)
        attempts = project.attempts(run_id)
        if not attempts or attempts[-1]["status"] != "running":
            return {"run_id": run_id, "reconciled": False, "last_attempt": attempts[-1] if attempts else None}
        last = attempts[-1]
        directory = project.attempt_path(run_id, last["attempt"])
        last.update(status="interrupted", finished=timestamp(), files=file_records(directory),
                    error="executor disappeared; any retained output is diagnostic only")
        project.save_attempt(last)
        return {"run_id": run_id, "reconciled": True, "last_attempt": last}


def verify(project, run_id):
    row = project.run_row(run_id)
    errors = []
    plan = None
    try:
        plan = project.checked_plan(run_id)
    except (OSError, HarnessError) as exc:
        errors.append(str(exc))
    attempts = project.attempts(run_id)
    for report in attempts:
        number = report["attempt"]
        directory = project.attempt_path(run_id, number)
        try:
            if report["status"] != "running" and file_records(directory) != report["files"]:
                raise HarnessError("captured evidence digest mismatch")
            if report["verdict"] is not None and plan:
                result = read_json(directory / RESULT)
                if evaluate(result, plan["spec"]["expect"]) != report["verdict"] or result["metrics"] != report["metrics"]:
                    raise HarnessError("recorded metric or verdict mismatch")
        except (OSError, HarnessError) as exc:
            errors.append(f"attempt {number}: {exc}")
    evidence = project.evidence_records(run_id)
    for record in evidence:
        try:
            expected = {"sha256": record["sha256"], "bytes": record["bytes"]}
            if file_identity(project.state / record["file"]) != expected:
                raise HarnessError("recorded digest mismatch")
        except (OSError, HarnessError) as exc:
            errors.append(f"external evidence {record['id']}: {exc}")
    settled = bool(attempts) and attempts[-1]["status"] != "running"
    return {"run_id": run_id, "plan_sha256": row["plan_sha"],
            "plan_file": str(project.run_path(run_id) / "plan.json"),
            "environment": plan["spec"]["environment"] if plan else None,
            "expectation": plan["spec"]["expect"] if plan else None,
            "integrity": not errors, "settled": settled, "errors": errors,
            "attempts": attempts, "external_evidence": evidence}
