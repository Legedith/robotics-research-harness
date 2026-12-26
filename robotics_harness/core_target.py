"""Run on the Core host over stdin. Only stdlib, no shell command interpolation."""
import hashlib
import fcntl
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys

HOME = Path.home()
LAB = HOME / ".robotics-core-lab"
REVISION = "343496162d5994aab22026ec9172d288aeaadd05"
RESOURCES = {"rs-ur-module-0": "ur5e_hardware_module_core_service.gazebo_hwm_stub_image",
             "rs-icon-0": "generic_realtime_control_service.generic_icon_machine_resource",
             "rs-gazebo-simulator-0": "gazebo_simulator.asset-gzserver-image",
             "rs-motion-planner-service-0": "motion_planner_service.motion-planner-service-image"}


def identity():
    mid = Path("/etc/machine-id").read_text().strip()
    if len(mid) != 32:
        raise ValueError("No stable Linux machine identity")
    return hashlib.sha256(f"{mid}:{os.getuid()}".encode()).hexdigest()


def inspect_host():
    os_info = platform.freedesktop_os_release()
    try:
        cluster = any(p.exists() for p in (HOME / ".kube/config", Path("/etc/rancher/k3s"),
                                            Path("/var/lib/rancher/k3s")))
    except PermissionError:
        cluster = True  # Not safe to assume a fresh host.
    return {"machine": identity(), "os": os_info.get("ID"), "version": os_info.get("VERSION_ID"),
            "arch": platform.machine(), "free_gib": shutil.disk_usage(HOME).free // 2**30,
            "kubectl": bool(shutil.which("kubectl")), "inctl": bool(shutil.which("inctl")),
            "managed": LAB.is_dir(), "cluster": cluster}


def command(*args):
    return subprocess.check_output(args, text=True, timeout=20, stdin=subprocess.DEVNULL).strip()


def check_resources(items):
    pods = {p["metadata"]["name"]: p for p in items}
    if set(pods) != set(RESOURCES) or len(items) != len(RESOURCES):
        raise ValueError("Expected exactly the four isolated lab_world_sim resources")
    identifiers = {}
    for name, marker in RESOURCES.items():
        pod = pods[name]
        if pod["metadata"].get("deletionTimestamp") or not any(
                c["type"] == "Ready" and c["status"] == "True"
                for c in pod["status"].get("conditions", [])):
            raise ValueError(f"{name} not ready")
        primary = name.removesuffix("-0")
        images = {c["name"]: c["image"] for c in pod["spec"]["containers"]}
        running = {c["name"]: c["imageID"] for c in pod["status"]["containerStatuses"] if c["ready"]}
        image = images.get(primary, "")
        path = "localhost:17127/ai.intrinsic." + marker
        if not re.fullmatch(re.escape(path) + "@sha256:[0-9a-f]{64}", image) or running.get(primary) != image:
            raise ValueError(f"Unverified simulator image for {name}")
        identifiers[name] = {"uid": pod["metadata"]["uid"], "image": image}
    return identifiers


def verify_lab(context):
    kubectl = ("kubectl", "--context", context)
    cluster = command(*kubectl, "get", "ns", "kube-system", "-o", "jsonpath={.metadata.uid}")
    if not cluster:
        raise ValueError("Cannot identify Kubernetes cluster")
    items = json.loads(command(*kubectl, "get", "pods", "-n", "app-resources", "-o", "json"))["items"]
    pods = check_resources(items)
    logs = command(*kubectl, "logs", "-n", "app-resources", "rs-ur-module-0", "--tail=500")
    if "GazeboHwmStub 'ur_module'" not in logs or "Successfully connected to simulation-server." not in logs:
        raise ValueError("Missing Gazebo UR stub or simulation server connection evidence")
    return {"cluster": cluster, "pods": pods}


def sdk(omts, source, options):
    # Use the pinned Bazel tool's runfiles, including its exact SDK dependencies.
    if command("git", "-C", omts, "rev-parse", "HEAD") != REVISION:
        raise ValueError("Not the pinned OMTS checkout")
    out = omts / "bazel-bin"
    manifest = (out / "lab_world_sim.dir/solution_manifest.txtpb").read_text()
    modes = re.findall(r"^\s*default_operation_mode\s*:([^\n]*)", manifest, flags=re.M)
    if modes != [" SIMULATION"]:
        raise ValueError("Built manifest is not simulation")
    runfiles = out / "lab_probe/joint_probe.runfiles"
    python = runfiles / "_main/lab_probe/_joint_probe.venv/bin/python3"
    env = {**os.environ, "RUNFILES_DIR": str(runfiles), "PYTHONNOUSERSITE": "1"}
    env.pop("PYTHONPATH", None)
    result = subprocess.run([python, "-", *options],
                            input=source, text=True, cwd=runfiles, env=env, timeout=100,
                            stdout=subprocess.PIPE, check=True)
    return [json.loads(line) for line in result.stdout.splitlines() if line.strip()]


def guarded_sample(payload, runtime, omts):
    # Scope all projects using this lab account to one action at a time.
    folder = HOME / ".robotics-core-actions"
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink() or folder.stat().st_uid != os.getuid() or folder.stat().st_mode & 0o077:
        raise ValueError("Expected private action directory")
    pending = folder / "pending.json"
    token = {k: payload[k] for k in ("owner", "run", "machine")}
    token["cluster"] = runtime["cluster"]
    with (folder / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if pending.exists():
            if json.loads(pending.read_text()) != token:
                raise ValueError("Interrupted action in another run; recover in the originating project")
            if payload["action"] != "ack" and payload["exercise"]:
                raise ValueError("Do not repeat pending action")
        if payload["action"] == "ack":
            pending.unlink(missing_ok=True)
            return {"released": True}
        if LAB.exists() and (LAB / "dedicated").read_text() != payload["owner"]:
            raise ValueError("Reserved by another lab")
        if payload["exercise"]:
            with pending.open("x") as f:
                json.dump(token, f)
                f.flush()
                os.fsync(f.fileno())
        options = ["--exercise"] if payload["exercise"] else []
        if payload.get("fixture"):
            options = ["--sdk-fixture", payload["context"]]
        elif payload.get("controller"):
            options = ["--sdk"]
        rows = sdk(omts, payload["source"], options)
        if verify_lab(payload["context"]) != runtime:
            raise ValueError("Runtime changed during observation")
        return {"rows": rows}


def dispatch(payload):
    action = payload["action"]
    if action == "inspect":
        return inspect_host()
    if identity() != payload["machine"]:
        raise ValueError("Lab machine identity changed")
    if payload.get("vm") and (action in ("verify", "sample", "ack") or payload.get("stage") == "deploy"):
        routes = json.loads(command("ip", "-j", "route", "show", "exact", "192.170.10.100/32"))
        if len(routes) != 1 or routes[0].get("type") != "blackhole":
            raise ValueError("Missing VM block on the example's real-mode address")
    if action == "install":
        LAB.mkdir(exist_ok=True, mode=0o700)
        marker = LAB / "dedicated"
        if LAB.is_symlink() or marker.is_symlink():
            raise ValueError("Invalid dedicated directory")
        if not marker.exists():
            host = inspect_host()
            if any(LAB.iterdir()) or host["cluster"] or host["kubectl"] or host["inctl"]:
                raise ValueError("Will not adopt or replace unmanaged Core/Kubernetes")
            with marker.open("x") as f:
                f.write(payload["owner"])
        if marker.read_text() != payload["owner"]:
            raise ValueError("Dedicated lab belongs to another project")
        for name, content in payload["files"].items():
            path = LAB / name
            if not path.resolve().is_relative_to(LAB) or path.resolve() != path:
                raise ValueError("Invalid provisioning path")
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.read_text() != content:
                raise ValueError("Provisioner differs from installed files; review before upgrading")
            if not path.exists():
                with path.open("x") as f:
                    f.write(content)
        return {"prepared": True}
    if action == "provision":
        if (LAB / "dedicated").read_text() != payload["owner"]:
            raise ValueError("Incorrect lab owner")
        subprocess.run(["flock", "-n", "provision.lock", "bash", "provision.sh", payload["stage"]],
                       cwd=LAB, check=True, stdin=subprocess.DEVNULL, stdout=sys.stderr)
        return {"completed": payload["stage"]}
    runtime = verify_lab(payload["context"])
    if action == "verify":
        return runtime
    if action not in ("sample", "ack") or runtime != payload["runtime"]:
        raise ValueError("Runtime identity changed, inspect before continuing")
    omts = LAB / "omts" if (LAB / "omts").is_dir() else HOME / "omts"
    return guarded_sample(payload, runtime, omts)


if __name__ == "__main__":
    try:
        print(json.dumps(dispatch(globals()["REQUEST"]), allow_nan=False))
    except Exception as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(2)
