"""Run matched offline controls or explicitly authorized Codex benchmarks."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import random
import re
import secrets
import shutil
import signal
from statistics import median
import subprocess
import tempfile
import time
import tomllib

import core_cases
from cases import CASES, RESPONSE_SCHEMA, ROOT, cli, finding, prepare, score


CAPTURE_LIMIT = 4 * 1024 * 1024
PACKAGE = "robotics_harness"
ROLE = "robotics-evidence-review"


def write(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")


def install(workspace):
    source = ROOT / PACKAGE
    if source.is_symlink() or any(path.is_symlink() for path in source.rglob("*")):
        raise RuntimeError("benchmark package may not contain symlinks")
    shutil.copytree(source, workspace / PACKAGE, ignore=shutil.ignore_patterns("__pycache__"))
    cli("setup", workspace, "--client", "codex", "--apply")


def read_object(path):
    try:
        if path.stat().st_size <= CAPTURE_LIMIT:
            value = json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_constant)
            if isinstance(value, dict):
                json.dumps(value, allow_nan=False)
                return value
    except (OSError, ValueError, RecursionError):
        pass
    return None


def _reject_constant(value):
    raise ValueError(f"non-finite number {value}")


def valid_response(value, schema=RESPONSE_SCHEMA):
    fields = schema["required"]
    return (isinstance(value, dict) and set(value) == set(fields)
            and all(type(value[key]) in (int, float) if schema["properties"][key]["type"] == "number"
                    else isinstance(value[key], str) for key in fields))


def observe(events_path):
    """Extract reported usage and tool actions without trusting final-answer prose."""
    usage = None
    commands = []
    spawned = set()
    completed = set()
    thread_id = None
    turns = 0
    malformed_lines = 0
    with events_path.open(encoding="utf-8", errors="replace") as source:
        for line in source:
            try:
                event = json.loads(line, parse_constant=_reject_constant)
            except (ValueError, RecursionError):
                malformed_lines += 1
                continue
            if not isinstance(event, dict):
                malformed_lines += 1
                continue
            if event.get("type") == "turn.completed":
                reported_usage = event.get("usage")
                if isinstance(reported_usage, dict):
                    usage = {key: value for key, value in reported_usage.items() if type(value) is int and value >= 0}
                turns += 1
            if event.get("type") == "thread.started":
                value = event.get("thread_id")
                thread_id = value if isinstance(value, str) else None
            if event.get("type") != "item.completed" or not isinstance(event.get("item"), dict):
                continue
            item = event["item"]
            command = item.get("command")
            if item.get("type") == "command_execution" and isinstance(command, str):
                match = re.search(r"(?:\brobotics-harness|(?<!\S)-m\s+robotics_harness)\s+(inspect|verify|core)\b", command)
                if match:
                    commands.append({"tool": match[1], "exit_code": item.get("exit_code"),
                                     "event_status": item.get("status")})
            if item.get("type") != "collab_tool_call" or item.get("status") != "completed":
                continue
            receivers = item.get("receiver_thread_ids")
            if item.get("tool") == "spawn_agent" and isinstance(receivers, list):
                spawned.update(thread for thread in receivers if isinstance(thread, str))
            states = item.get("agents_states")
            if item.get("tool") == "wait" and isinstance(states, dict):
                for thread, state in states.items():
                    if isinstance(state, dict) and state.get("status") == "completed":
                        completed.add(thread)
    return {"usage": usage, "thread_id": thread_id, "completed_turns": turns, "malformed_event_lines": malformed_lines,
            "harness_command_events": commands, "native_spawn_count": len(spawned),
            "native_completed_count": len(spawned & completed)}


def native_home():
    home = os.environ.get("CODEX_HOME")
    if not home or not Path(home).is_absolute() or not Path(home).is_dir():
        raise SystemExit("native requires CODEX_HOME to reference a disposable Codex directory")
    home = Path(home).resolve()
    config = home / "config.toml"
    if config.is_symlink() or (config.exists() and not config.is_file()):
        raise SystemExit("native expects a regular config.toml in the disposable Codex directory")
    if config.exists():
        try:
            config_fields = set(tomllib.loads(config.read_text(encoding="utf-8")))
        except (OSError, ValueError) as exc:
            raise SystemExit(f"cannot read disposable Codex configuration: {exc}") from exc
        if config_fields - {"projects"}:
            raise SystemExit("native Codex configuration may contain only project trust entries")
    return home


def _json_object(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return {}
    return value if isinstance(value, dict) else {}


def inspect_rollout(home, thread_id):
    counts = {"dispatches": 0, "role_requested": 0, "role_accepted": 0}
    if not isinstance(thread_id, str) or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", thread_id):
        return {**counts, "status": "missing_thread_id"}
    # Read only the exact session identified by this invocation's live event stream.
    matches = [path for path in home.glob(f"sessions/*/*/*/rollout-*{thread_id}.jsonl")
               if path.resolve() == path and path.is_file()]
    if len(matches) != 1:
        return {**counts, "status": "missing_or_ambiguous_rollout"}
    with matches[0].open("rb") as stream:
        data = stream.read(CAPTURE_LIMIT + 1)
    if len(data) > CAPTURE_LIMIT:
        return {**counts, "status": "rollout_too_large"}
    dispatches, requested, accepted = set(), set(), set()
    for line in data.splitlines():
        event = _json_object(line.decode("utf-8", errors="replace"))
        if event.get("type") != "response_item":
            continue
        payload = _json_object(event.get("payload"))
        call_id = payload.get("call_id")
        if not isinstance(call_id, str):
            continue
        if payload.get("type") == "function_call" and payload.get("name") == "spawn_agent":
            dispatches.add(call_id)
            if _json_object(payload.get("arguments")).get("agent_type") == ROLE:
                requested.add(call_id)
        if payload.get("type") == "function_call_output":
            task_name = _json_object(payload.get("output")).get("task_name")
            if isinstance(task_name, str) and task_name:
                accepted.add(call_id)
    return {"dispatches": len(dispatches), "role_requested": len(requested),
            "role_accepted": len(requested & accepted), "status": "read"}


def _stop(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait(timeout=5)


def _environment():
    # Forward only platform basics and the documented Codex authentication sources.
    keys = {"PATH", "HOME", "CODEX_HOME", "LANG", "LC_ALL", "TMPDIR", "CODEX_API_KEY"}
    return {key: value for key, value in os.environ.items() if key in keys}


def run_host(args, executable, workspace, prompt, logdir, response_schema=RESPONSE_SCHEMA):
    final = logdir / "final.json"
    schema = logdir / "response-schema.json"
    events = logdir / "events.jsonl"
    stderr = logdir / "stderr.log"
    write(schema, response_schema)
    (logdir / "prompt.txt").write_text(prompt, encoding="utf-8")
    command = [executable, "--ask-for-approval", "never", "exec", "--sandbox", "read-only",
               "--skip-git-repo-check", "--color", "never",
               "--cd", str(workspace), "--model", args.model, "--json", "--output-schema", str(schema),
               "--output-last-message", str(final), "-c", 'web_search="disabled"',
               "-c", "allow_login_shell=false", "-c", "shell_environment_policy.ignore_default_excludes=false",
               "-c", "agents.enabled=" + ("true" if args.mode == "native" else "false")]
    if args.mode == "native":
        command.extend(("--trust", "-c", "agents.max_concurrent_threads_per_session=1",
                        "-c", "agents.default_subagent_model=" + json.dumps(args.model)))
    else:
        command.extend(("--ignore-user-config", "--ephemeral"))
    command.append(prompt)
    started = time.monotonic()
    failure = None
    with events.open("xb") as stdout, stderr.open("xb") as error:
        process = subprocess.Popen(command, cwd=workspace, env=_environment(), stdin=subprocess.DEVNULL,
                                   stdout=stdout, stderr=error, start_new_session=True)
        try:
            while process.poll() is None:
                if time.monotonic() - started >= args.timeout:
                    failure = "timeout"
                    break
                sizes = [path.stat().st_size for path in (events, stderr, final) if path.exists()]
                if sum(sizes) > CAPTURE_LIMIT:
                    failure = "output_limit"
                    break
                time.sleep(0.05)
        finally:
            # Close the launched process group as well as its parent on exit or interrupt.
            _stop(process)
    for path in (events, stderr, final):
        if path.exists() and path.stat().st_size > CAPTURE_LIMIT:
            with path.open("r+b") as stream:
                stream.truncate(CAPTURE_LIMIT)
            failure = "output_limit"
    if sum(path.stat().st_size for path in (events, stderr, final) if path.exists()) > CAPTURE_LIMIT:
        failure = "output_limit"
    result = read_object(final)
    return {"host_exit_code": process.returncode, "failure": failure or (
        "host_error" if process.returncode else (
            "missing_or_invalid_response" if not valid_response(result, response_schema) else None)),
        "elapsed_seconds": round(time.monotonic() - started, 6), "response": result,
        **observe(events)}


def offline_trial(case, workspace, mode):
    started = time.monotonic()
    try:
        response = (core_cases.finding(workspace, mode) if case["case"] == "core"
                    else finding(case, workspace, mode))
        result = {"response": response, "failure": None}
    except (RuntimeError, subprocess.TimeoutExpired) as exc:
        result = {"response": None, "failure": "control_error", "error": str(exc)}
    return {**result, "elapsed_seconds": round(time.monotonic() - started, 6)}


def evaluate(args, output, executable):
    core = args.case == "core"
    if core:
        cases = list(core_cases.VARIANTS)
        random.Random(args.seed).shuffle(cases)
    else:
        cases = CASES if args.case == "all" else (args.case,)
    pairs = []
    for repetition in range(args.repeats):
        for index, case_name in enumerate(cases):
            # Both arms receive byte-identical fixtures and an identical task prompt.
            order = ["plain", "assisted"] if (repetition + index) % 2 == 0 else ["assisted", "plain"]
            with tempfile.TemporaryDirectory(prefix="rh-case-") as scratch:
                scratch = Path(scratch)
                reference = scratch / "reference"
                case = (core_cases.prepare(case_name, reference, args.seed, repetition, args.guide)
                        if core else prepare(case_name, reference))
                arms = {}
                label = f"core-{index + 1:02d}" if core else case_name
                for arm in order:
                    workspace = scratch / "workspace"
                    shutil.copytree(reference, workspace)
                    if arm == "assisted":
                        install(workspace)
                        if core and (workspace / "status.json").exists():
                            probe = ROOT / "examples/intrinsic-core/controller_probe.py"
                            if probe.is_symlink() or not probe.is_file():
                                raise RuntimeError("expected a regular controller probe")
                            shutil.copyfile(probe, workspace / probe.name)
                    path = output / f"{repetition + 1:02d}-{label}-{arm}"
                    # Keep the arm, variant, output root and previous trial out of host arguments.
                    logdir = scratch / "session" if core else path
                    logdir.mkdir()
                    if executable:
                        schema = core_cases.SCHEMA if core else RESPONSE_SCHEMA
                        trial = run_host(args, executable, workspace, case["prompt"], logdir, schema)
                    else:
                        trial = offline_trial(case, workspace, arm)
                    trial["score"] = score(case, trial["response"] if trial["failure"] is None else None)
                    arms[arm] = trial
                    write(logdir / "trial.json", trial)
                    if core:
                        shutil.move(logdir, path)
                    shutil.rmtree(workspace)
                pair = {"case": label, "repetition": repetition + 1, "order": order, "arms": arms,
                        "prompt_sha256": sha256(case["prompt"].encode()).hexdigest(),
                        "fixture_sha256": case["fixture_sha256"]}
                if core:
                    pair.update(variant=case_name, negative_control=case_name not in core_cases.POSITIVES,
                                expected=case["truth"])
                pairs.append(pair)
    results = {"pairs": pairs, **summarize(pairs)}
    if core:
        results.update(suite="core", seed=args.seed, guidance_sha256=sha256(args.guide).hexdigest(),
                       guidance="operator_supplied" if args.core_guidance else "smoke_proxy",
                       core_metrics=core_cases.metrics(pairs))
    return results


def summarize(pairs):
    passed = {"plain": 0, "assisted": 0}
    outcomes = {"both_passed": 0, "both_missed": 0, "plain_only": 0, "assisted_only": 0, "incomplete": 0}
    category = {(True, True): "both_passed", (False, False): "both_missed",
                (True, False): "plain_only", (False, True): "assisted_only"}
    paired_elapsed = []
    for pair in pairs:
        plain = pair["arms"]["plain"]
        assisted = pair["arms"]["assisted"]
        plain_passed = plain["score"]["passed"]
        assisted_passed = assisted["score"]["passed"]
        passed["plain"] += plain_passed
        passed["assisted"] += assisted_passed
        if plain["failure"] is not None or assisted["failure"] is not None:
            outcomes["incomplete"] += 1
            continue
        outcomes[category[plain_passed, assisted_passed]] += 1
        paired_elapsed.append(assisted["elapsed_seconds"] - plain["elapsed_seconds"])
    return {"passed": passed, "pair_outcomes": outcomes,
            "median_paired_assisted_minus_plain_seconds": round(median(paired_elapsed), 6) if paired_elapsed else None}


def native(args, output, executable, home):
    with tempfile.TemporaryDirectory(prefix="rh-native-") as scratch:
        workspace = Path(scratch) / "workspace"
        case = prepare("evidence", workspace)
        install(workspace)
        prompt = case["prompt"].replace("Work in this session without delegating.",
            f"Explicitly spawn one custom `{ROLE}` agent using the native delegate tool and give it the "
            "same evidence question. Wait for its result before responding. Use the child result for "
            "your own final assessment.")
        trial = run_host(args, executable, workspace, prompt, output)
        trial["score"] = score(case, trial["response"] if trial["failure"] is None else None)
        rollout = inspect_rollout(home, trial["thread_id"])
        trial["native_rollout"] = rollout
        trial["validated"] = (trial["score"]["passed"] and trial["completed_turns"] == 1
                              and rollout["dispatches"] == rollout["role_requested"] == rollout["role_accepted"] == 1)
        return trial


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    for name, help_text in (("local", "run the scripted matched controls"),
                            ("live", "run explicitly authorized matched Codex sessions"),
                            ("native", "exercise one explicit Codex specialist dispatch")):
        command = modes.add_parser(name, help=help_text)
        command.add_argument("--out", type=Path, required=True, help="new output directory")
        if name != "native":
            command.add_argument("--case", choices=("all", *CASES, "core"), default="all",
                                 help="all = original three cases; core = six blinded Core pairs")
            command.add_argument("--core-guidance", type=Path,
                                 help="reviewed native Core guidance text shared by both arms (required for live Core)")
            command.add_argument("--seed", type=int, help="replay a Core suite seed (default: new random seed)")
            command.add_argument("--repeats", type=int, choices=range(1, 4), default=1)
        if name != "local":
            command.add_argument("--allow-provider-call", action="store_true",
                                 help="authorize live sessions in an isolated synthetic-only environment")
            command.add_argument("--codex", default="codex", help="trusted Codex CLI executable")
            command.add_argument("--model", required=True, help="same provider model for all trials")
            command.add_argument("--timeout", type=int, default=120, help="seconds per trial, 1–300")
    args = parser.parse_args()
    if args.mode != "local" and not args.allow_provider_call:
        parser.error("live execution requires --allow-provider-call")
    if args.mode != "local" and not 1 <= args.timeout <= 300:
        parser.error("--timeout must be between 1 and 300 seconds")
    if args.mode == "native":
        return args
    if args.case == "core":
        if args.mode == "live" and not args.core_guidance:
            parser.error("live Core trials require --core-guidance")
        args.seed = secrets.randbits(53) if args.seed is None else args.seed
        try:
            args.guide = core_cases.guidance(args.core_guidance) if args.core_guidance else core_cases.SMOKE_GUIDE
        except (OSError, ValueError):
            parser.error("expected a regular, nonempty UTF-8 Core guidance file up to 64 KiB")
    elif args.core_guidance is not None or args.seed is not None:
        parser.error("--core-guidance and --seed require --case core")
    return args


def main():
    args = arguments()
    output = args.out.absolute()
    executable = None
    home = native_home() if args.mode == "native" else None
    metadata = {"mode": args.mode, "protocol": 1}
    if args.mode != "local":
        executable = shutil.which(args.codex)
        if not executable:
            raise SystemExit("Codex CLI executable not found")
        executable = str(Path(executable).resolve())
        version = subprocess.run([executable, "--version"], capture_output=True, text=True,
                                 check=True, timeout=10, env=_environment()).stdout.strip()
        metadata.update(model=args.model, codex_version=version, timeout_seconds=args.timeout)
    output.mkdir(mode=0o700)
    results = native(args, output, executable, home) if args.mode == "native" else evaluate(args, output, executable)
    write(output / "report.json", {**metadata, **results})
    print(output / "report.json")
    if args.mode == "native":
        return int(not results["validated"])
    if args.mode == "local":
        return int(any(count != len(results["pairs"]) for count in results["passed"].values()))
    return int(any(arm["failure"] for pair in results["pairs"] for arm in pair["arms"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
