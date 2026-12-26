"""Read-only Intrinsic Core inventory. Also runs standalone inside a lab VM."""

import argparse
import ast
from datetime import datetime, timezone
import json
import math
from pathlib import Path
from statistics import median
import subprocess
import sys
from urllib.parse import urlsplit


def solutions(build):
    """Read literal declarations only. Never evaluate BUILD files."""
    tree = ast.parse(build.read_text(encoding="utf-8"))
    targets = {}
    for node in tree.body:
        if not isinstance(node, ast.Expr) or not isinstance(node.value, ast.Call):
            continue
        call = node.value
        if not isinstance(call.func, ast.Name) or call.func.id != "intrinsic_solution":
            continue
        fields = {k.arg: k.value for k in call.keywords}
        def literal(key):
            value = fields.get(key)
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                return value.value
            return None
        name = literal("name")
        if name:
            if name in targets:
                raise ValueError("Duplicate solution name")
            targets[name] = literal("default_operation_mode")
    return targets


def query(*args):
    try:
        result = subprocess.run(args, timeout=20, check=True, capture_output=True,
                                stdin=subprocess.DEVNULL)
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        hint = ("Check kubectl config get-contexts and namespace access."
                if args[0] == "kubectl" else "Check inctl and localhost:17080.")
        raise ValueError(f"{args[0]}: {type(exc).__name__}. {hint}") from exc


def inventory(context):
    # Do not combine pods from a remote cluster with the local skill registry.
    config = query("kubectl", "config", "view", "-o", "json")
    contexts = {c["name"]: c["context"]["cluster"] for c in config["contexts"]}
    clusters = {c["name"]: c["cluster"] for c in config["clusters"]}
    if context not in contexts:
        raise ValueError("Unknown context. Check kubectl config get-contexts.")
    cluster = clusters[contexts[context]]
    server = urlsplit(cluster["server"])
    if server.hostname not in ("127.0.0.1", "::1", "localhost") or cluster.get("proxy-url"):
        raise ValueError("Run this probe on the Core host with a loopback Kubernetes context.")
    pods = query("kubectl", "--context", context, "get", "pods", "-n",
                 "app-intrinsic-app-chart", "-o", "json")["items"]
    services = {}
    for prefix in ("executive", "gzserver"):
        matches = [p for p in pods if p["metadata"]["name"].startswith(prefix + "-")
                   and not p["metadata"].get("deletionTimestamp")]
        if len(matches) != 1:
            services[prefix] = "missing" if not matches else "ambiguous"
            continue
        pod = matches[0]
        ready = any(c["type"] == "Ready" and c["status"] == "True"
                    for c in pod["status"].get("conditions", []))
        sleeping = any(arg in ("--sleep", "--sleep=true")
                       for container in pod["spec"]["containers"]
                       for arg in container.get("args", []))
        services[prefix] = "sleep_flag" if sleeping else "ready" if ready else "not_ready"
    resources = query("kubectl", "--context", context, "get", "pods", "-n",
                      "app-resources", "-o", "json")["items"]
    restarts = []
    for pod in resources:
        for container in pod["status"].get("containerStatuses", []):
            if container.get("restartCount", 0):
                last = container.get("lastState", {}).get("terminated", {})
                restarts.append({"pod": pod["metadata"]["name"], "container": container["name"],
                                 "restarts": container["restartCount"], "reason": last.get("reason"),
                                 "finished_at": last.get("finishedAt")})
    skills = query("inctl", "skill", "list", "--address", "localhost:17080", "-o", "json")["skills"]
    if not isinstance(skills, list) or not all(isinstance(s, dict) and "id" in s for s in skills):
        raise ValueError("Unexpected skill registry response")
    return {"context": context, "gateway": "localhost:17080", "services": services,
            "skills": [skill["id"] for skill in skills],
            "versions": {s["id"]: s["idVersion"] for s in skills if s.get("idVersion")},
            "resource_restarts": restarts,
            "observed_at": datetime.now(timezone.utc).isoformat()}


def assess(snapshot, required):
    services, skills = snapshot["services"], snapshot["skills"]
    if not isinstance(services, dict) or not isinstance(skills, list) or not all(
            isinstance(s, str) and s.strip() for s in skills):
        raise ValueError("Invalid inventory")
    issues = []
    for name in ("executive", "gzserver"):
        if services.get(name) != "ready":
            issues.append(f"{name}: {services.get(name, 'unknown')}")
    if not skills:
        issues.append("empty skill registry")
    missing = sorted(set(required) - set(skills))
    if missing:
        issues.append("missing required skills")
    warnings = []
    if snapshot.get("resource_restarts"):
        warnings.append("Resource restart recorded. Check ICON clock and sensed joints again before motion.")
    return {"issues": issues, "warnings": warnings, "missing_skills": missing,
            "next": ("Inspect solution deployment and service arguments before retrying."
                     if issues else "Verify simulation mode and scene independently before motion.")}


def check_wrist(rows, excursion_rad=0.08):
    """Validate the fixed UR5e probe protocol independently of Executive status."""
    expected = ["baseline"] * 2 + ["turn"] * 3 + ["return"] * 3
    if [r["phase"] for r in rows] != expected:
        raise ValueError("Expected two baseline, three turn and three return readings")
    times = [r["monotonic_ns"] for r in rows]
    if not all(type(t) is int and t >= 0 for t in times) or any(
            b - a < 100_000_000 for a, b in zip(times, times[1:])):
        raise ValueError("Stale, out-of-order or too closely spaced samples")
    poses = [r["measured_rad"] for r in rows]
    world = [r["world_rad"] for r in rows]
    stamps = [r["icon_ns"] for r in rows]
    if not all(type(t) is int and t >= 0 for t in stamps) or any(
            b <= a for a, b in zip(stamps, stamps[1:])):
        raise ValueError("ICON time did not advance")
    if not all(isinstance(q, list) and len(q) == 6 and all(
            type(x) in (float, int) and -7 < x < 7 for x in q) for q in poses + world):
        raise ValueError("Expected six finite UR5e joint readings in radians")
    home = poses[0]
    if not .025 <= excursion_rad <= .08:
        raise ValueError("Unsupported wrist excursion")
    turn = home[:-1] + [home[-1] + (-excursion_rad if home[-1] > 0 else excursion_rad)]
    baseline = math.dist(home, poses[1])
    excursion = max(math.dist(turn, q) for q in poses[2:5])
    back = max(math.dist(home, q) for q in poses[5:])
    disagreement = max(math.dist(a, b) for a, b in zip(poses, world))
    return {"matched": baseline <= 0.002 and max(excursion, back, disagreement) <= 0.01,
            "worst_world_disagreement_rad": disagreement,
            "baseline_drift_rad": baseline, "worst_turn_error_rad": excursion,
            "worst_return_error_rad": back, "wrist_delta_rad": poses[4][-1] - home[-1]}


def compare_contracts(process, contracts):
    if not isinstance(contracts, dict):
        raise ValueError("Expected SDK contracts by skill ID")
    differences = []
    for skill, variants in process["signatures"].items():
        if skill not in contracts:
            differences.append({"skill": skill, "reason": "not in SDK inventory"})
            continue
        actual = contracts[skill]
        slots = actual["slots"]
        if not isinstance(slots, list) or not all(isinstance(slot, str) for slot in slots):
            raise ValueError("Expected SDK resource slot names")
        for variant in variants:
            if not variant["parameter_type"] or variant["parameter_type"] != actual["parameter_type"]:
                differences.append({"skill": skill, "reason": "parameter type unknown or different",
                                    "sdk": actual["parameter_type"], "export": variant["parameter_type"]})
            if set(variant["slots"]) != set(slots):
                differences.append({"skill": skill, "reason": "resource slots differ",
                                    "sdk": sorted(slots), "export": sorted(variant["slots"])})
    return differences


def contact_pair(free, pad):
    """Contrast the lab's paired admittance recordings, not arbitrary assembly tasks."""
    def summarize(rows):
        if not isinstance(rows, list) or len(rows) < 20:
            raise ValueError("Need at least 20 samples per trial")
        for row in rows:
            if (not isinstance(row, list) or len(row) != 7 or type(row[0]) is not int
                    or row[0] < 0 or not all(type(v) in (float, int) and abs(v) < 1e9 for v in row[1:])):
                raise ValueError("Expected [icon_ns, x_m, y_m, z_m, fx_N, fy_N, fz_N]")
        if any(not 0 < b[0] - a[0] <= 100_000_000 for a, b in zip(rows, rows[1:])):
            raise ValueError("Stale, reversed or discontinuous ICON timestamps")
        end = rows[-1][0]
        if not 1_200_000_000 <= end - rows[0][0] <= 2_000_000_000:
            raise ValueError("Expected a complete 1.2 to 2 second lab trial")
        tail = [r for r in rows if end - r[0] <= 400_000_000]
        zs = [r[3] for r in tail]
        return {"descent_mm": 1000 * (rows[0][3] - median(zs)),
                "tail_span_mm": 1000 * (max(zs) - min(zs)),
                "tail_sensor_z_n": median(r[6] for r in tail),
                "max_xy_mm": 1000 * max(math.dist(r[1:3], rows[0][1:3]) for r in rows)}

    a, b = summarize(free), summarize(pad)
    delta = a["descent_mm"] - b["descent_mm"]
    reaction = b["tail_sensor_z_n"] - a["tail_sensor_z_n"]
    issues = []
    if math.dist(free[0][1:4], pad[0][1:4]) > .00025:
        issues.append("Starting positions differ; reset alone may not restore the arm")
    if any(r["max_xy_mm"] > .5 or r["tail_span_mm"] > .1 for r in (a, b)):
        issues.append("Lateral drift or unsettled depth; inspect the fixture and trace")
    if not (b["descent_mm"] > 0 and delta > .5):
        issues.append("No clear depth contrast; check for repeated traces or absent collision")
    if reaction <= .5:
        issues.append("No sustained sensor Z contrast; check frame, bias and contact")
    return {"free": a, "pad": b, "depth_difference_mm": delta,
            "sensor_z_difference_n": reaction, "contrast_matched": not issues}, issues


def options(parser):
    parser.add_argument("--contact-pair", nargs=2, type=Path, metavar=("FREE", "PAD"),
                        help="compare recorded lab admittance trials offline")
    parser.add_argument("--paths", action="store_true", help="include structural task paths, not execution order")
    parser.add_argument("--contracts", type=Path, help="compare --process with a saved SDK inventory")
    parser.add_argument("--wrist-trace", type=Path, help="replay the minimal_sim joint probe JSONL")
    parser.add_argument("--radians", type=float, help="expected excursion for --wrist-trace (default 0.08)")
    parser.add_argument("--process", type=Path, help="inventory a binary BehaviorTree (core extra)")
    parser.add_argument("--build", type=Path, help="local BUILD file to inspect without executing it")
    parser.add_argument("--target", help="literal intrinsic_solution name in --build")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--live", metavar="KUBE_CONTEXT", help="query this context and local inctl gateway")
    source.add_argument("--snapshot", type=Path, help="replay a saved core report offline")
    parser.add_argument("--require", action="append", default=[], metavar="SKILL_ID")


def register(commands):
    options(commands.add_parser("core", help="inspect Intrinsic Core solution and simulation inventory"))


def dispatch(args):
    report = {"runtime_mode": "unverified", "task_outcome": "unverified",
              "motion_authorized": False, "issues": []}
    try:
        if args.radians is not None and not args.wrist_trace:
            raise ValueError("--radians requires --wrist-trace")
        if args.contact_pair:
            if (args.wrist_trace or args.live or args.snapshot or args.process or args.build
                    or args.target or args.require or args.contracts or args.paths):
                raise ValueError("Replay the contact pair separately")
            report["source"] = "contact_replay"
            report["contact"], report["issues"] = contact_pair(
                *(json.loads(path.read_text()) for path in args.contact_pair))
            return report, int(bool(report["issues"]))
        if args.wrist_trace:
            if args.live or args.snapshot or args.process or args.build or args.target or args.require or args.contracts or args.paths:
                raise ValueError("Replay --wrist-trace separately from the inventory")
            rows = [json.loads(line) for line in args.wrist_trace.read_text().splitlines()]
            report["source"] = "wrist_replay"
            expected = .08 if args.radians is None else args.radians
            report["motion"] = check_wrist(rows, expected)
            report["expected_radians"] = expected
            if not report["motion"]["matched"]:
                report["issues"].append("joint observations do not match the probe")
            return report, int(bool(report["issues"]))
        if not (args.live or args.snapshot or args.build or args.process):
            raise ValueError("Specify --build, --process, --live or --snapshot")
        required = list(args.require)
        if args.contracts and not args.process:
            raise ValueError("--contracts needs --process")
        if args.paths and not args.process:
            raise ValueError("--paths needs --process")
        if args.process:
            if not __package__:
                raise ValueError("Run the packaged harness for --process.")
            from .core_process import inspect
            report["process"] = inspect(args.process, include_paths=args.paths)
            required.extend(report["process"]["skill_calls"])
            if report["process"]["opaque_code_tasks"]:
                report["issues"].append("code tasks need manual dependency review")
            if args.contracts:
                contracts = json.loads(args.contracts.read_text(encoding="utf-8"))["contracts"]
                report["contract_differences"] = compare_contracts(report["process"], contracts)
                if report["contract_differences"]:
                    report["issues"].append("SDK contract review required")
        if args.target and not args.build:
            raise ValueError("--target needs --build")
        if args.build:
            targets = solutions(args.build)
            report["declared_defaults"] = targets
            if not targets or (args.target and args.target not in targets):
                report["issues"].append("solution declaration not resolved")
            elif args.target and targets[args.target] != "sim":
                report["issues"].append("selected target does not explicitly default to sim")
        if args.live or args.snapshot:
            report["source"] = "live" if args.live else "replay"
            snap = (inventory(args.live) if args.live else
                    json.loads(args.snapshot.read_text(encoding="utf-8"))["inventory"])
            result = assess(snap, required)
            report["inventory"] = snap
            report["issues"].extend(result.pop("issues"))
            report.update(result)
        else:
            report["source"] = "replay" if args.contracts else "declarations_only"
            if args.require:
                raise ValueError("--require needs a registry source")
            report["next"] = "Check the intended cluster context and localhost gateway with --live."
        if args.build and (not targets or (args.target and targets.get(args.target) != "sim")):
            report["next"] = "Inspect the BUILD declaration and select a simulation target."
    except (OSError, SyntaxError, ValueError, KeyError, TypeError, AttributeError,
            subprocess.SubprocessError) as exc:
        report["error"] = type(exc).__name__
        report["next"] = str(exc) if type(exc) is ValueError else "Check input format, CLI tools, context and gateway."
        return report, 2
    return report, int(bool(report["issues"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    options(parser)
    result, code = dispatch(parser.parse_args())
    print(json.dumps(result, indent=2))
    sys.exit(code)
