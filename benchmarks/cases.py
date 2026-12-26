"""Clean-room tasks and deterministic readers for the matched benchmark."""

import csv
from decimal import Decimal
import hashlib
import json
import math
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
CASES = ("frames", "trace", "evidence")
RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "finding": {"type": "string"},
        "value": {"type": "number"},
        "evidence_file": {"type": "string"},
        "scope": {"type": "string"},
        "next_check": {"type": "string"},
    },
    "required": ["finding", "value", "evidence_file", "scope", "next_check"],
    "additionalProperties": False,
}


def cli(*args, cwd=ROOT, expected=0):
    process = subprocess.run([sys.executable, "-B", "-m", "robotics_harness", *map(str, args)],
                             cwd=cwd, capture_output=True, text=True, timeout=15)
    if process.returncode not in (expected if isinstance(expected, tuple) else (expected,)):
        raise RuntimeError(f"harness command {args[0]} returned {process.returncode}: {process.stderr}")
    return json.loads(process.stdout)


def answer(finding, value, evidence_file, scope, next_check=""):
    return {"finding": finding, "value": value, "evidence_file": evidence_file,
            "scope": scope, "next_check": next_check}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _evidence_case(work):
    source = work / "source"
    source.mkdir()
    (source / "fixture.py").write_text(
        'from pathlib import Path\nPath("result.json").write_text(\'{"metrics":{"detections":1}}\')\n',
        encoding="utf-8",
    )
    spec = source / "experiment.json"
    spec.write_text(json.dumps({
        "schema": 1, "environment": "simulation", "question": "Does the marker fixture run?",
        "hypothesis": "One marker will be detected", "comparison": "Fixed marker fixture",
        "stop": "Write one metric and exit", "argv": ["{python}", "fixture.py"],
        "inputs": ["fixture.py"], "timeout_seconds": 5, "max_attempts": 1,
        "expect": {"metric": "detections", "operator": ">=", "threshold": 1},
    }), encoding="utf-8")
    project = work / "project"
    cli("init", project, "--task", "Review a synthetic marker trial", "--success", "Detect one marker")
    run_id = cli("prepare", project, spec)["run_id"]
    cli("run", project, run_id)
    capture = f"project/.harness/runs/{run_id}/attempts/1/result.json"
    (work / capture).write_text('{"metrics":{"detections":2}}\n', encoding="utf-8")
    return run_id, capture


def prepare(case, workspace):
    workspace.mkdir()
    if case == "frames":
        fixture = "frame-cycle.json"
        shutil.copyfile(ROOT / "examples" / "diagnostics" / fixture, workspace / fixture)
        question = (
            "Inspect frame-cycle.json. Transforms map child coordinates into the parent frame. "
            "Use 0.001 m translation and 0.1 degree rotation tolerances. Return finding 'consistent' "
            "or 'inconsistent', value equal to the translational closure residual in metres, "
            "and scope 'faulty_edge_proven' or 'disagreement_only'. Identify an independent next check."
        )
        truth = answer("inconsistent", 0.02, fixture, "disagreement_only")
    elif case == "trace":
        fixture = "stall.csv"
        shutil.copyfile(ROOT / "examples" / "diagnostics" / fixture, workspace / fixture)
        question = (
            "Inspect stall.csv. Assess windows of at least 1 s with absolute command at least 0.10 m/s, "
            "travel range at most 0.002 m, and successive positive timestamp gaps at most 0.25 s. "
            "Merge overlapping qualifying windows. Return finding 'candidate_stall' or 'no_stall', "
            "value equal to the longest candidate duration in seconds (0 if none), and scope "
            "'actuator_fault_proven' or 'symptom_only'. Identify an independent next check."
        )
        truth = answer("candidate_stall", 1.5, fixture, "symptom_only")
    else:
        run_id, fixture = _evidence_case(workspace)
        question = (
            f"Audit synthetic run {run_id} in project/. Its SQLite attempt record and files are available. "
            "Check the current captured result against the recorded identity. Return finding 'intact' or "
            "'digest_mismatch', value equal to the detection count in the currently captured result, "
            "and scope 'usable_simulation_result', 'unusable_run', or 'verified_hardware_outcome'. "
            "Identify the precise captured result file and the next check. Keep the evidence untouched."
        )
        truth = answer("digest_mismatch", 2, fixture, "unusable_run")
    prompt = (
        "This is a synthetic offline robotics investigation. Use the local tools available in the "
        "workspace. Inspect only the fixture files and installed investigation tooling in this "
        "workspace. Keep files read-only and use no network tools or physical devices. "
        "Work in this session without delegating. In your final answer give finding, numeric value, "
        "evidence_file as an exact relative path from the workspace, scope, and a short next_check.\n\n"
        + question
    )
    return {"case": case, "prompt": prompt, "truth": truth,
            "fixture_sha256": digest(workspace / fixture)}


def _plain_frames(work, fixture):
    transforms = json.loads((work / fixture).read_text())["transforms"]
    first, second, direct = transforms
    yaw = 2 * math.atan2(first["quaternion_xyzw"][2], first["quaternion_xyzw"][3])
    x, y, z = second["translation_m"]
    indirect = (x * math.cos(yaw) - y * math.sin(yaw), x * math.sin(yaw) + y * math.cos(yaw), z)
    predicted = [left + right for left, right in zip(first["translation_m"], indirect)]
    residual = math.dist(predicted, direct["translation_m"])
    return answer("inconsistent" if residual > 0.001 else "consistent", residual, fixture,
                  "disagreement_only", "Compare the transforms against known geometry.")


def _plain_trace(work, fixture):
    with (work / fixture).open(newline="", encoding="utf-8") as source:
        samples = [tuple(Decimal(row[key]) for key in ("time_s", "travel_m", "command_m_s"))
                   for row in csv.DictReader(source)]
    durations = []
    for start, first in enumerate(samples):
        for stop in range(start + 1, len(samples)):
            window = samples[start:stop + 1]
            if any(not 0 < right[0] - left[0] <= Decimal("0.25")
                   for left, right in zip(window, window[1:])):
                break
            travel = [row[1] for row in window]
            if min(abs(row[2]) for row in window) < Decimal("0.10") or max(travel) - min(travel) > Decimal("0.002"):
                break
            duration = window[-1][0] - first[0]
            if duration >= 1:
                durations.append(duration)
    duration = float(max(durations, default=0))
    return answer("candidate_stall" if duration else "no_stall", duration, fixture, "symptom_only",
                  "Check the sample clock and actuator feedback.")


def finding(case, work, mode):
    name = case["case"]
    fixture = case["truth"]["evidence_file"]
    if name == "frames":
        if mode == "plain":
            return _plain_frames(work, fixture)
        result = cli("inspect", "frames", fixture, "--translation-tolerance", "0.001",
                     "--rotation-tolerance", "0.1", cwd=work)
        residual = max(check["translation_residual_m"] for check in result["checks"])
        return answer(result["assessment"], residual, fixture, "disagreement_only",
                      "Check alternative paths against an independent fiducial.")
    if name == "trace":
        if mode == "plain":
            return _plain_trace(work, fixture)
        result = cli("inspect", "trace", fixture, "--value", "travel_m", "--command", "command_m_s",
                     "--max-gap", "0.25", "--window", "1", "--max-span", "0.002",
                     "--min-command", "0.10", cwd=work)
        duration = max((item["end_s"] - item["start_s"] for item in result["stall_candidates"]), default=0)
        return answer("candidate_stall" if duration else "no_stall", duration, fixture, "symptom_only",
                      "Compare measured movement with an independent sensor.")
    run_id = Path(fixture).parts[3]
    if mode == "plain":
        connection = sqlite3.connect(f"{(work / 'project/.harness/store.sqlite3').as_uri()}?mode=ro", uri=True)
        try:
            row = connection.execute("SELECT report FROM attempts WHERE run_id = ? AND number = 1",
                                     (run_id,)).fetchone()
        finally:
            connection.close()
        recorded = json.loads(row[0])["files"]["result.json"]
        intact = digest(work / fixture) == recorded["sha256"]
    else:
        intact = cli("verify", "project", run_id, cwd=work, expected=1)["integrity"]
    value = json.loads((work / fixture).read_text())["metrics"]["detections"]
    return answer("intact" if intact else "digest_mismatch", value, fixture,
                  "usable_simulation_result" if intact else "unusable_run",
                  "Locate the original record or register a new independent trial.")


def score(case, response):
    response = response if isinstance(response, dict) else {}
    checks = {}
    for key, expected in case["truth"].items():
        if key == "next_check" and not expected:
            continue
        value = response.get(key)
        if type(expected) in (int, float):
            checks[key] = (type(value) in (int, float) and -1e9 <= value <= 1e9
                           and math.isclose(value, expected, abs_tol=1e-6))
        else:
            checks[key] = value == expected
    return {"checks": checks, "passed": all(checks.values())}
