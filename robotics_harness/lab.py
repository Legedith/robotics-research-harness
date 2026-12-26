"""Agent-facing setup, reuse and commissioning for disposable Intrinsic Core labs."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import time
import uuid

from . import core, core_report, core_target, core_vm, product
from .records import HarnessError, digest, read_json, write_json
from .store import Project, init_project

PROVISION = ("dependencies", "runtime", "sources", "build", "deploy")
DEFAULT_GOAL = "Set up Intrinsic Core and verify simulated motion"
GIB = 2**30


def register(commands):
    lab = commands.add_parser("lab", help="commission, inspect or resume an Intrinsic Core simulation lab")
    lab.add_argument("operation", choices=("doctor", "setup", "status", "stop", "author", "task",
                                           "replay", "learn", "recover", "fixture"))
    lab.add_argument("--run", help="reviewed, interrupted run ID for recovery without motion")
    lab.add_argument("--project", type=Path, default=Path(".core-lab"))
    lab.add_argument("--backend", choices=("auto", "existing", "vm", "native", "offline"), default="auto")
    lab.add_argument("--ssh", help="trusted SSH destination (known host required)")
    lab.add_argument("--ssh-config", type=Path, help="trusted OpenSSH configuration")
    lab.add_argument("--context", default="default")
    lab.add_argument("--dedicated-sim", action="store_true",
                     help="attest this target is reserved for simulation with physical routes disconnected")
    lab.add_argument("--goal", help="Label for the selected recipe; does not generate a new behavior")
    lab.add_argument("--radians", type=float, default=.08, help="wrist excursion toward zero (0.025 to 0.08)")
    lab.add_argument("--check-only", action="store_true", help="inspect without provisioning or commanding motion")


def host_info(root):
    parent = root.resolve()
    while not parent.exists():
        parent = parent.parent
    try:
        ram = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / GIB
    except (OSError, ValueError, AttributeError):
        ram = 0
    available = ram
    if Path("/proc/meminfo").exists():
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                available = int(line.split()[1]) / 2**20
    return {"cpu": os.cpu_count(), "platform": platform.system() + " " + platform.machine(),
            "disk_gib": round(shutil.disk_usage(parent).free / GIB, 2),
            "ram_gib": round(ram, 2), "available_gib": round(available, 2),
            "volume": str(parent), "gpu_present": Path("/dev/dri").exists() or bool(shutil.which("nvidia-smi")),
            "local_tools": {tool: bool(shutil.which(tool)) for tool in ("kubectl", "inctl", "bazel", "ssh")},
            "vm_missing": core_vm.requirements()}


def choose(args, info, saved):
    """Don't fall through from an existing or requested target to a different one."""
    if args.ssh_config and not args.ssh:
        raise HarnessError("--ssh-config requires --ssh")
    if args.ssh and not re.fullmatch(r"[\w][\w.@-]*", args.ssh, re.ASCII):
        raise HarnessError("Use a trusted SSH alias, optionally user@host")
    backend = args.backend
    if backend == "auto":
        if args.ssh:
            backend = "existing"
        elif saved.get("ssh"):
            raise HarnessError("Re-supply the trusted SSH destination; never infer a remote target")
        elif saved.get("backend") in ("vm", "native", "existing"):
            backend = saved["backend"]
        elif args.check_only or info["local_tools"]["inctl"]:
            backend = "existing"
        else:
            backend = "vm"
    if args.ssh and backend not in ("existing", "native"):
        raise HarnessError("SSH is for existing or dedicated native targets")
    if args.check_only and backend in ("native", "vm"):
        raise HarnessError("Use existing --check-only to inspect a running target, or lab status")
    if backend == "native" and not args.dedicated_sim:
        raise HarnessError("Native installation requires a fresh dedicated host and --dedicated-sim")
    reasons = []
    if backend == "vm" and not saved.get("vm_started"):
        reasons = list(info["vm_missing"])
        if info["available_gib"] < 10.5:
            reasons.append("Need 10.5 GiB available to start the 9 GiB guest with host headroom")
        if info["disk_gib"] < 104:
            reasons.append("Need 104 GiB free on the project volume for a new VM")
        if reasons and args.backend == "auto" and not saved.get("backend"):
            backend = "offline"
    return backend, reasons


def ssh_args(args):
    if not args.ssh:
        return []
    config = ["-F", str(args.ssh_config.resolve())] if args.ssh_config else []
    return ["ssh", *config, "-o", "StrictHostKeyChecking=yes", "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=12", "-o", "ClearAllForwardings=yes", "-o", "ForwardAgent=no", args.ssh]


def save(path, data):
    tmp = path.with_name(uuid.uuid4().hex + ".tmp")
    write_json(tmp, data)
    tmp.replace(path)


def run_python(prefix, source, args, log, timeout=120):
    # Remote arguments are fixed or validated; all other input travels over stdin.
    argv = [*prefix, "python3" if prefix else sys.executable, "-", *args]
    with log.open("ab") as err:
        result = subprocess.run(argv, input=source.encode(), stdout=subprocess.PIPE, stderr=err,
                                timeout=timeout)
    if result.returncode and not args:
        cause = ("SSH connection failed; verify host key and noninteractive login"
                 if prefix and result.returncode == 255 else "Target command failed")
        raise HarnessError(f"{cause} ({result.returncode}); inspect {log}")
    try:
        data = json.loads(result.stdout)
        if not isinstance(data, dict):
            raise HarnessError(f"Invalid response from target; inspect {log}")
        if result.returncode and not (data.get("issues") or data.get("error")):
            raise HarnessError(f"Non-zero exit with no diagnostic; inspect {log}")
        return data
    except ValueError as exc:
        raise HarnessError(f"Expected one JSON response from target; inspect {log}") from exc


class Session:
    def __init__(self, project, args, base, config):
        self.project, self.args, self.base, self.config = project, args, base, config
        self.run = base / uuid.uuid4().hex
        self.run.mkdir(mode=0o700)
        self.prefix = ssh_args(args)
        self.state = {"status": "running", "goal": args.goal, "backend": args.backend,
                      "operation": args.operation, "environment": host_info(project.root),
                      "run": self.run.name, "stages": [], "issues": [], "next": "",
                      "started": datetime.now(timezone.utc).isoformat(),
                      "report": str(self.run / "report.html"), "motion_verified": False}

    def checkpoint(self):
        save(self.run / "state.json", self.state)
        save(self.base / "latest.json", self.state)

    @contextmanager
    def stage(self, name):
        record = {"name": name, "status": "running", "seconds": 0, "detail": ""}
        self.state["stages"].append(record)
        self.checkpoint()
        start = time.monotonic()
        try:
            yield record
            record["status"] = "passed"
        except BaseException:
            record["status"] = "failed"
            raise
        finally:
            record["seconds"] = round(time.monotonic() - start, 3)
            self.checkpoint()

    def bind(self, **items):
        for key, value in items.items():
            if key in self.config and self.config[key] != value:
                raise HarnessError(f"Lab {key} changed; use a separate project or restore original target")
        self.config.update(items)
        save(self.base / "binding.json", self.config)

    def guest(self, action, **options):
        payload = {"action": action, "context": self.args.context, "owner": self.config["owner"],
                   "run": self.args.run or self.run.name,
                   "machine": self.config.get("machine"), "vm": self.state["backend"] == "vm", **options}
        source = "REQUEST = " + repr(payload) + "\n" + Path(core_target.__file__).read_text()
        log = self.run / (options.get("stage", action) + ".log")
        return run_python(self.prefix, source, [], log, 21600 if action == "provision" else 150)

    def evidence(self, name, record, stage, environment):
        path = self.run / (name + ".json")
        write_json(path, record)
        ev = self.project.evidence(stage, environment, path, f"Core lab {self.run.name}: {name}", None)
        self.state.setdefault("evidence", {})[name] = ev["id"]

    def replay(self):
        kit = self.kit()
        with self.stage("Recorded contact contrast") as step:
            free, pad = (json.loads((kit / name).read_text()) for name in ("free.json", "pad.json"))
            report, issues = core.contact_pair(free, pad)
            control, _ = core.contact_pair(free, free)
            self.state["contact"] = report
            self.evidence("contact", {"pair": report, "negative": control}, "outcome", "offline")
            if issues or control["contrast_matched"]:
                raise HarnessError("Recorded pair or negative control failed")
            step["detail"] = "Recorded comparison passed; duplicate free trace rejected. No live simulation."

    def kit(self):
        folder = self.run / "kit"
        if not folder.exists():
            product.export_core_lab(folder)
        return folder / "examples/intrinsic-core"

    def provision(self, host):
        if (host["os"], host["version"], host["arch"]) != ("ubuntu", "26.04", "x86_64"):
            raise HarnessError("Provisioning requires dedicated Ubuntu 26.04 x86-64")
        if not host["managed"] and (host["cluster"] or host["kubectl"] or host["inctl"]):
            raise HarnessError("Existing installation detected; inspect via --backend existing")
        if not host["managed"] and host["free_gib"] < 60:
            raise HarnessError("Insufficient home volume capacity for a cold build")
        script = Path(__file__).with_name("resources") / "core/provision.sh"
        sources = {"provision.sh": script.read_text()}
        for name in ("world_sim.bazel", "BUILD.probe", "joint_probe.py"):
            sources["kit/examples/intrinsic-core/" + name] = (self.kit() / name).read_text()
        with self.stage("Bind installer"):
            self.bind(installer=digest(sources))
            self.guest("install", files=sources)
        for name in PROVISION:
            with self.stage(name) as step:
                if name in self.config.get("completed", []):
                    step["detail"] = "Completed on this target; runtime checks follow."
                    continue
                self.guest("provision", stage=name)
                self.config.setdefault("completed", []).append(name)
                save(self.base / "binding.json", self.config)

    def connect(self, backend):
        if backend == "vm":
            with self.stage("Start managed VM"):
                self.prefix = core_vm.ensure_vm(self.base / "vm")
                self.bind(vm_started=True)
        with self.stage("Identify target"):
            host = self.guest("inspect")
            self.state["target"] = host
            if self.config.get("machine", host["machine"]) != host["machine"]:
                raise HarnessError("Lab machine identity changed")
            if not self.args.check_only and (backend != "existing" or self.args.dedicated_sim):
                self.bind(machine=host["machine"], backend=backend, ssh=self.args.ssh, context=self.args.context)
        managed = backend in ("native", "vm")
        if managed and self.args.operation != "recover":
            self.provision(host)
        with self.stage("Core registry and services") as step:
            # Services can still be starting after the deploy tool returns.
            # Retry only read-only inventory, never SDK actions or installers.
            attempts = 6 if managed and self.args.operation == "setup" else 1
            for attempt in range(attempts):
                if attempt:
                    time.sleep(5)
                snap = run_python(self.prefix, Path(core.__file__).read_text(),
                                  ["--live", self.args.context], self.run / "inventory.log")
                if not snap.get("issues") and "inventory" in snap:
                    break
                self.evidence(f"readiness-{attempt + 1}", snap, "loaded", "unknown")
            if snap.get("issues") or "inventory" not in snap:
                step["detail"] = snap.get("next", "Check the local Core gateway.")
                raise HarnessError("Core not ready: " + str(snap.get("error") or snap.get("issues"))
                                   + ". " + step["detail"])
            self.evidence("inventory", snap, "loaded", "unknown")
            inventory = snap["inventory"]
            self.state["skills"] = inventory["skills"]
            self.state["warnings"] = snap.get("warnings", [])
            step["detail"] = f"{len(inventory['skills'])} registered skills"
        if self.args.check_only or (backend == "existing" and not self.args.dedicated_sim):
            self.state.update(status="inspected", next="Registry only. Verify a dedicated simulation before motion.")
            return
        if "ai.intrinsic.move_robot" not in inventory["skills"]:
            raise HarnessError("No move_robot skill in this runtime")
        with self.stage("Verify simulated resources"):
            runtime = self.guest("verify")
            self.bind(cluster=runtime["cluster"],
                      images={key: info["image"] for key, info in runtime["pods"].items()})
            self.evidence("resources", runtime, "loaded", "simulation")
        with self.stage("Confirm ICON clocks and controller slots") as step:
            source = (self.kit() / "controller_probe.py").read_text()
            report, = self.guest("sample", runtime=runtime, source=source,
                                 controller=True, exercise=False)["rows"]
            self.evidence("controller", report, "loaded", "simulation")
            if not report.get("advancing"):
                raise HarnessError("Stale controller timestamps; do not command motion")
            self.state["controller"] = report
            unavailable = [name for name, info in report["actions"].items() if not info["interfaces_match"]]
            step["detail"] = ("Incompatible: " + ", ".join(unavailable) if unavailable
                              else "Arm and sensor timestamps advancing")
        if self.args.operation == "fixture":
            self.fixture(runtime)
            return
        self.exercise(runtime)

    def author(self):
        kit = self.kit()
        code = (kit / "joint_probe.py").read_text()
        if code.count("EXCURSION_RAD = 0.08") != 1:
            raise HarnessError("Cannot identify the wrist parameter in the native template")
        code = code.replace("EXCURSION_RAD = 0.08", f"EXCURSION_RAD = {self.args.radians!r}")
        task = self.run / "task"
        task.mkdir()
        (task / "joint_probe.py").write_text(code)
        shutil.copyfile(kit / "BUILD.probe", task / "BUILD")
        self.state.update(task_directory=str(task), radians=self.args.radians)
        self.evidence("recipe", {"goal": self.args.goal, "radians": self.args.radians,
                                  "source": code}, "source", "offline")
        return code

    def exercise(self, runtime):
        if self.args.operation == "recover":
            source = (self.kit() / "joint_probe.py").read_text()
        else:
            with self.stage("Author native wrist task"):
                source = self.author()
        with self.stage("Read stable joint baseline"):
            rows = self.guest("sample", runtime=runtime, source=source, exercise=False)["rows"]
            self.evidence("baseline", {"rows": rows}, "executed", "simulation")
            if len(rows) != 2 or rows[1]["icon_ns"] <= rows[0]["icon_ns"] or math.dist(
                    rows[0]["measured_rad"], rows[1]["measured_rad"]) > .002:
                raise HarnessError("Unstable baseline")
        if self.args.operation == "recover":
            self.release(runtime)
            self.state.update(status="recovered", next="Stable baseline checked. No movement requested.")
            return
        # A setup rerun is a readiness check. Never pass off previous motion
        # as a fresh measurement, or reuse it across pod replacements.
        signature = digest({"runtime": runtime, "source": source})
        prior = self.config.get("commissioned")
        if (self.args.operation == "setup" and prior and prior["signature"] == signature
                and math.dist(rows[-1]["measured_rad"], prior["home"]) <= .002):
            self.state.update(status="ready", prior_run=prior["run"],
                              next=f"Fresh baseline matches run {prior['run']}. No motion repeated. "
                                   "Use lab task for a new trial.")
            return
        with self.stage("Measure turn and return") as step:
            self.config["motion_pending"] = self.run.name
            save(self.base / "binding.json", self.config)
            rows = self.guest("sample", runtime=runtime, source=source, exercise=True)["rows"]
            with (self.run / "wrist.jsonl").open("x") as trace:
                for row in rows:
                    trace.write(json.dumps(row, allow_nan=False) + "\n")
            result = core.check_wrist(rows, self.args.radians)
            self.state["wrist"] = rows
            self.evidence("wrist", {"rows": rows, "result": result}, "outcome", "simulation")
            if not result["matched"]:
                raise HarnessError("Wrist motion did not match the target or return")
            if self.args.operation == "setup":
                self.config["commissioned"] = {"run": self.run.name, "signature": signature,
                                               "home": rows[0]["measured_rad"]}
            self.release(runtime)
            step["detail"] = f"Measured {result['wrist_delta_rad']:.5f} rad and confirmed return."
            self.state.update(status="verified", motion_verified=True, metrics=result,
                              next="Choose a new goal. Wrist travel does not establish assembly.")

    def release(self, runtime):
        self.guest("ack", runtime=runtime)
        self.config.pop("motion_pending")
        save(self.base / "binding.json", self.config)

    def fixture(self, runtime):
        with self.stage("Compare aligned pin with rim control") as step:
            source = (self.kit() / "contact_probe.py").read_text()
            self.config["motion_pending"] = self.run.name
            save(self.base / "binding.json", self.config)
            result, = self.guest("sample", runtime=runtime, source=source,
                                 exercise=True, fixture=True)["rows"]
            self.evidence("fixture", result, "outcome", "simulation")
            if result.get("cleanup") is not True:
                raise HarnessError("Fixture cleanup unconfirmed; inspect simulator")
            self.release(runtime)
            samples = result["positions_m"]
            if len(samples) != 3 or not result["geometry_matched"]:
                raise HarnessError("Gravity controls did not settle at expected positions")
            delta = 1000 * (samples[-1]["pin_offset"][2] - samples[-1]["pin_aligned"][2])
            step["detail"] = f"Aligned pin settled {delta:.3f} mm below offset control. Scene reset."
            self.state.update(status="verified", geometry_verified=True, height_difference_mm=delta,
                              next="Gravity only. Recheck the arm baseline after reset; no insertion claim.")

    def run_lab(self):
        args = self.args
        if args.operation == "stop":
            if not self.config.get("vm_started") or self.config.get("backend", "vm") != "vm":
                raise HarnessError("No owned VM in this project")
            core_vm.stop_vm(self.base / "vm")
            self.state.update(status="stopped", backend="vm", next="Run lab setup to resume.")
            return
        if args.operation in ("replay", "author"):
            self.state["backend"] = "offline"
            if args.operation == "replay":
                self.replay()
            else:
                with self.stage("Generate native example"):
                    self.author()
            self.state.update(status="offline", next="No live workcell tested.")
            return
        backend, reasons = choose(args, self.state["environment"], self.config)
        self.state["backend"] = backend
        if backend in ("vm", "native") and args.context != "default":
            raise HarnessError("Provisioning requires the managed default context")
        if backend != "offline":
            for key, value in (("backend", backend), ("context", args.context), ("ssh", args.ssh)):
                if key in self.config and self.config[key] != value:
                    raise HarnessError(f"Lab {key} changed; use a separate project or restore original target")
        if args.operation in ("task", "recover", "fixture") and (
                backend == "offline" or (backend == "existing" and not args.dedicated_sim)):
            raise HarnessError("This operation needs a dedicated simulation, not offline or inspection mode")
        pending = self.config.get("motion_pending")
        if args.operation == "recover":
            if not pending or args.run != pending:
                raise HarnessError("Supply the exact pending run ID after reviewing the interrupted action")
        elif pending and not args.check_only:
            raise HarnessError(f"Review interrupted run {pending}; lab recover --run {pending} before retrying")
        if reasons:
            self.state["issues"] = reasons
        if backend == "offline":
            if args.goal == DEFAULT_GOAL:
                self.state["goal"] = "Offline fallback: compare recorded free and pad contact traces"
            self.replay()
            self.state.update(status="offline", next="Live setup not verified. Use a dedicated Core host or provision a VM.")
        elif reasons:
            raise HarnessError("VM prerequisites unmet")
        else:
            self.connect(backend)

    def execute(self):
        try:
            self.run_lab()
        except KeyboardInterrupt:
            self.state["issues"].append("Interrupted by operator")
            self.state.update(status="interrupted", next="Review the last stage before resuming.")
        except (OSError, ValueError, KeyError, TypeError, HarnessError, subprocess.SubprocessError) as exc:
            self.state["issues"].append(str(exc) or type(exc).__name__)
            self.state.update(status="blocked", next="Inspect the failed step and private logs, correct the cause, then resume.")
            self.project.note("failure", f"Core lab {self.run.name}: {exc}", None, None)
        finally:
            if self.config.get("motion_pending"):
                self.state["pending_run"] = self.config["motion_pending"]
                self.state["next"] = ("Inspect the pending action and simulator. Only after review, "
                                      f"use lab recover --run {self.config['motion_pending']} with the same target.")
            self.checkpoint()
            (self.run / "report.html").write_text(core_report.render(self.state), encoding="utf-8")
        return self.state, int(bool(self.state["issues"]))


def dispatch(args):
    if not args.goal:
        args.goal = {"author": "Generate a native wrist task", "task": "Measure a simulated wrist turn and return",
                     "replay": "Compare recorded free and pad contact traces",
                     "fixture": "Compare aligned and offset pins under gravity",
                     "recover": "Check a stable baseline after interruption", "stop": "Stop this project's VM"
                     }.get(args.operation, DEFAULT_GOAL)
    if args.check_only and args.operation not in ("setup", "doctor"):
        raise HarnessError("--check-only applies only to setup or doctor")
    if args.run and args.operation != "recover":
        raise HarnessError("--run applies only to recover")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]*", args.context):
        raise HarnessError("Invalid Kubernetes context")
    if not math.isfinite(args.radians) or not .025 <= args.radians <= .08:
        raise HarnessError("Choose an excursion from 0.025 to 0.08 rad")
    root = args.project.resolve()
    base = root / ".harness" / "core"
    if args.operation in ("stop", "replay", "learn", "author"):
        allowed = ("auto", "vm") if args.operation == "stop" else ("auto", "offline")
        if args.ssh or args.ssh_config or args.backend not in allowed or args.dedicated_sim:
            raise HarnessError(f"Unexpected target options for lab {args.operation}")
    if args.operation == "status":
        if not (base / "latest.json").is_file():
            raise HarnessError("No lab run yet. Start with lab doctor and lab setup.")
        return read_json(base / "latest.json"), 0
    if args.operation == "doctor":
        info = host_info(root)
        saved = read_json(base / "binding.json") if (base / "binding.json").exists() else {}
        backend, reasons = choose(args, info, saved)
        return {"environment": info, "backend": backend, "issues": reasons,
                "pending_run": saved.get("motion_pending")}, int(bool(reasons))
    if args.operation in ("stop", "recover") and not (base / "binding.json").is_file():
        raise HarnessError("No target bound to this project")
    if not (root / ".harness").exists():
        init_project(root, args.goal, "Verify the declared Core simulation task from independent observations")
    if args.operation == "learn":
        from .core_lesson import learn
        with Project(root) as project:
            return learn(project), 0
    with Project(root) as project, project.exclusive():
        base.mkdir(exist_ok=True, mode=0o700)
        config = read_json(base / "binding.json") if (base / "binding.json").exists() else {"owner": uuid.uuid4().hex}
        return Session(project, args, base, config).execute()
