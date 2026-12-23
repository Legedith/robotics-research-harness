"""Read-only Intrinsic Core inventory. Also runs standalone inside a lab VM."""

import argparse
import ast
from datetime import datetime, timezone
import json
from pathlib import Path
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
    skills = query("inctl", "skill", "list", "--address", "localhost:17080", "-o", "json")["skills"]
    if not isinstance(skills, list) or not all(isinstance(s, dict) and "id" in s for s in skills):
        raise ValueError("Unexpected skill registry response")
    return {"context": context, "gateway": "localhost:17080", "services": services,
            "skills": [skill["id"] for skill in skills],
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
    return {"issues": issues, "missing_skills": missing,
            "next": ("Inspect solution deployment and service arguments before retrying."
                     if issues else "Verify simulation mode and scene independently before motion.")}


def options(parser):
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
        if not (args.live or args.snapshot or args.build or args.process):
            raise ValueError("Specify --build, --process, --live or --snapshot")
        required = list(args.require)
        if args.process:
            if not __package__:
                raise ValueError("Run the packaged harness for --process.")
            from .core_process import inspect
            report["process"] = inspect(args.process)
            required.extend(report["process"]["skill_calls"])
            if report["process"]["opaque_code_tasks"]:
                report["issues"].append("code tasks need manual dependency review")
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
            report["source"] = "declarations_only"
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
