"""Private, simulation-only Core guest. No host package management or device sharing."""

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import stat
import subprocess
import tempfile
import time
import uuid

from .records import HarnessError, file_identity, read_json, write_json


QEMU = "qemu-system-x86_64"
RELEASE = "https://cloud-images.ubuntu.com/releases/26.04/release/"
IMAGE = "ubuntu-26.04-server-cloudimg-amd64.img"
# Canonical UEC Image Automatic Signing Key, not the installation ISO key.
PUBLISHER = "D2EB44626FDDC30B513D5BB71A5D6C4C7DB87C81"
KEYRING = Path("/usr/share/keyrings/ubuntu-cloudimage-keyring.gpg")
GIB = 1 << 30
DISK = 96 * GIB
FIXED = ("id_ed25519", "known_hosts", "seed.img")


def requirements() -> list[str]:
    missing = []
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        missing.append("Linux x86-64")
    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        missing.append("read/write access to /dev/kvm")
    tools = [QEMU, "qemu-img", "genisoimage", "ssh", "ssh-keygen", "curl", "gpgv"]
    if not KEYRING.is_file():
        tools.append("gpg")
    return missing + [tool for tool in tools if not shutil.which(tool)]


def _private(path, kind=stat.S_ISREG):
    info = path.lstat()
    if (not kind(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
            or (kind == stat.S_ISREG and info.st_nlink != 1)):
        raise HarnessError(f"expected private, owner-only VM state: {path.name}")
    return info


@contextmanager
def _locked(root, create):
    try:
        if create:
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
        _private(root, stat.S_ISDIR)
        root = root.resolve()
        if re.search(r'["\\%\r\n]|\$\{', str(root)):
            raise HarnessError("unsupported characters in SSH state path")
        fd = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield root / "guest"
        finally:
            os.close(fd)
    except BlockingIOError as exc:
        raise HarnessError("Core VM setup or shutdown already in progress") from exc
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise HarnessError(f"Core VM operation failed: {exc}") from exc


def _run(cwd, *args, timeout=120):
    result = subprocess.run(args, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
                            timeout=timeout, umask=0o077)
    if result.returncode:
        reason = result.stderr.decode(errors="replace").strip()[-500:]
        raise HarnessError(f"{args[0]} failed ({result.returncode}): {reason}")
    return result.stdout


class _FetchError(HarnessError):
    def __init__(self, returncode, reason):
        self.returncode = returncode
        super().__init__(f"curl failed ({returncode}): {reason}")


def _fetch(work, url, target, resume=False, large=False):
    args = ["curl", "--disable", "--fail", "--silent", "--show-error", "--location",
            "--proto", "=https", "--connect-timeout", "20", "--max-filesize",
            str(2 * GIB if large else 2 ** 20)]
    if resume:
        args.extend(("--continue-at", "-"))
    args.extend(("--output", str(target), url))
    result = subprocess.run(args, cwd=work, stdin=subprocess.DEVNULL, capture_output=True,
                            timeout=1800 if large else 90, umask=0o077)
    if result.returncode:
        reason = result.stderr.decode(errors="replace").strip()[-500:]
        raise _FetchError(result.returncode, reason)


def _checksum(work):
    for name in ("SHA256SUMS", "SHA256SUMS.gpg"):
        _fetch(work, RELEASE + name, name)
    ring = KEYRING
    if not ring.is_file():
        _fetch(work, "https://keyserver.ubuntu.com/pks/lookup?op=get&search=0x" + PUBLISHER,
               "publisher.asc")
        ring = work / "publisher.gpg"
        _run(work, "gpg", "--no-options", "--batch", "--homedir", str(work),
             "--dearmor", "--output", str(ring), "publisher.asc")
    status = _run(work, "gpgv", "--homedir", str(work), "--keyring", str(ring),
                  "--status-fd", "1", "SHA256SUMS.gpg", "SHA256SUMS")
    if not any(line.split()[:3] == [b"[GNUPG:]", b"VALIDSIG", PUBLISHER.encode()]
               for line in status.splitlines()):
        raise HarnessError("Ubuntu cloud checksum signature does not match the pinned publisher")
    sums = (work / "SHA256SUMS").read_text(encoding="ascii")
    matches = re.findall(r"^([0-9a-f]{64}) [ *]" + re.escape(IMAGE) + "$", sums, re.M)
    if len(matches) != 1:
        raise HarnessError("expected one signed Ubuntu 26.04 amd64 cloud image checksum")
    return matches[0]


def _disk(work, guest):
    expected = _checksum(work)
    # Keep partial bytes outside staging, keyed by the authenticated digest.
    part = work.parent / (expected + ".part")
    if not part.exists():
        part.touch(mode=0o600, exist_ok=False)
    _private(part)
    with part.open("rb") as src:
        valid = hashlib.file_digest(src, "sha256").hexdigest() == expected
    if not valid:
        try:
            _fetch(work, RELEASE + IMAGE, part, resume=True, large=True)
        except _FetchError as exc:
            # A completed but invalid partial can make a byte-range request
            # fail permanently (HTTP 416 / curl exit 33). Preserve partials on
            # ordinary network failures and retry only this terminal range case.
            if exc.returncode != 33:
                raise
            part.unlink()
            part.touch(mode=0o600, exist_ok=False)
            _fetch(work, RELEASE + IMAGE, part, large=True)
        with part.open("rb") as src:
            valid = hashlib.file_digest(src, "sha256").hexdigest() == expected
        if not valid:
            part.unlink()
            raise HarnessError("Ubuntu cloud image SHA256 mismatch")
    _run(work, "qemu-img", "convert", "-f", "qcow2", "-O", "raw", str(part),
         str(guest / "disk.raw"), timeout=600)
    with (guest / "disk.raw").open("r+b") as disk:
        if not 0 < os.fstat(disk.fileno()).st_size <= DISK:
            raise HarnessError("unexpected Ubuntu cloud disk size")
        disk.truncate(DISK)
    part.unlink()


def _seed(work, guest, identity):
    for key in ("client", "host"):
        _run(work, "ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "", "-f", key)
    (work / "client").rename(guest / "id_ed25519")
    host = (work / "host.pub").read_text().strip()
    (guest / "known_hosts").write_text(f"core-{identity} {host}\n")
    config = {
        "users": [{"name": "harness", "groups": ["adm"], "shell": "/bin/bash", "lock_passwd": True,
                   "sudo": "ALL=(ALL) NOPASSWD:ALL",
                   "ssh_authorized_keys": [(work / "client.pub").read_text().strip()]}],
        "ssh_pwauth": False, "disable_root": True, "allow_public_ssh_keys": False,
        "ssh_keys": {"ed25519_private": (work / "host").read_text(), "ed25519_public": host},
        # The pinned example ships a real-mode address too. Block it inside
        # the guest before k3s can start, including after a VM reboot.
        "write_files": [{
            "path": "/etc/systemd/system/k3s.service.d/10-simulation-only.conf",
            "content": "[Service]\nExecStartPre=/usr/sbin/ip route replace blackhole 192.170.10.100/32\n",
        }],
    }
    (work / "user-data").touch(mode=0o600)
    (work / "user-data").write_text("#cloud-config\n" + json.dumps(config) + "\n")
    (work / "meta-data").write_text(f"instance-id: {identity}\nlocal-hostname: core-sim\n")
    _run(work, "genisoimage", "-quiet", "-output", str(guest / "seed.img"),
         "-volid", "cidata", "-joliet", "-rock", "user-data", "meta-data")


def _provision(guest):
    identity = str(uuid.uuid4())
    with tempfile.TemporaryDirectory(dir=guest.parent) as tmp:
        work = Path(tmp)
        stage = work / "guest"
        stage.mkdir(mode=0o700)
        _disk(work, stage)
        _seed(work, stage, identity)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        state = {"uuid": identity, "port": port, "disk": (stage / "disk.raw").stat().st_ino,
                 "files": {name: file_identity(stage / name) for name in FIXED}}
        write_json(stage / "vm.json", state)
        for path in stage.iterdir():
            path.chmod(0o600)
        stage.rename(guest)


def _state(guest):
    _private(guest, stat.S_ISDIR)
    _private(guest / "vm.json")
    state = read_json(guest / "vm.json")
    port = state.get("port")
    disk = _private(guest / "disk.raw")
    if (str(uuid.UUID(str(state.get("uuid")))) != state.get("uuid")
            or type(port) is not int or not 1024 <= port <= 65535
            or disk.st_ino != state.get("disk") or disk.st_size != DISK):
        raise HarnessError("Core VM identity or disk changed")
    for name in FIXED:
        _private(guest / name)
    if state.get("files") != {name: file_identity(guest / name) for name in FIXED}:
        raise HarnessError("Core VM seed or SSH identity changed")
    return state


def _ssh(guest, state):
    return ["ssh", "-F", "/dev/null", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
            "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
            "-o", "ClearAllForwardings=yes", "-o", "ForwardAgent=no",
            "-o", "StrictHostKeyChecking=yes", "-o", "GlobalKnownHostsFile=/dev/null",
            "-o", f'UserKnownHostsFile="{guest / "known_hosts"}"',
            "-o", "HostKeyAlias=core-" + state["uuid"], "-o", "UpdateHostKeys=no",
            "-i", str(guest / "id_ed25519"), "-p", str(state["port"]), "harness@127.0.0.1"]


def _qmp(stream, command):
    stream.write(json.dumps({"execute": command}).encode() + b"\r\n")
    stream.flush()
    while True:
        reply = json.loads(stream.readline(65536))
        if isinstance(reply, dict) and "return" in reply:
            return reply["return"]
        if not isinstance(reply, dict) or "event" not in reply:
            raise HarnessError(f"QEMU monitor rejected {command}")


def _running(guest, state, stop=False):
    # Relative QEMU socket names also work under long project paths. Never use a PID file.
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(5)
        fd = os.open(guest, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            _private(guest / "control.sock", stat.S_ISSOCK)
            sock.connect(f"/proc/self/fd/{fd}/control.sock")
        except (FileNotFoundError, ConnectionRefusedError):
            return False
        finally:
            os.close(fd)
        with sock.makefile("rwb") as stream:
            greeting = json.loads(stream.readline(65536))
            if not isinstance(greeting, dict) or "QMP" not in greeting:
                raise HarnessError("unexpected Core VM monitor")
            _qmp(stream, "qmp_capabilities")
            if _qmp(stream, "query-uuid") != {"UUID": state["uuid"]}:
                raise HarnessError("Core VM monitor identity mismatch")
            if stop:
                _qmp(stream, "system_powerdown")
                sock.settimeout(90)
                while stream.readline(65536):
                    pass
            return True


def _start(guest, state):
    _run(guest, QEMU, "-no-user-config", "-nodefaults", "-accel", "kvm", "-cpu", "host",
         "-smp", "6", "-m", "9216", "-display", "none", "-daemonize", "-uuid", state["uuid"],
         "-qmp", "unix:control.sock,server=on,wait=off",
         "-drive", "file=disk.raw,format=raw,if=virtio,discard=unmap",
         "-drive", "file=seed.img,format=raw,if=virtio,readonly=on",
         "-nic", f"user,model=virtio-net-pci,hostfwd=tcp:127.0.0.1:{state['port']}-:22")
    if not _running(guest, state):
        raise HarnessError("Core VM did not start")


def _ready(guest, state):
    ssh = _ssh(guest, state)
    deadline = time.monotonic() + 240
    while time.monotonic() < deadline:
        try:
            result = subprocess.run(ssh + ["cloud-init status --wait"], stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=30)
        except subprocess.TimeoutExpired:
            continue
        if result.returncode != 255:
            if result.returncode:
                raise HarnessError("Core VM cloud-init failed")
            actual = _run(guest, *ssh, "sudo -n cat /var/lib/cloud/data/instance-id", timeout=15)
            if actual.strip() != state["uuid"].encode():
                raise HarnessError("Core VM cloud-init instance identity mismatch")
            return ssh
        if b"Host key verification failed" in result.stderr:
            raise HarnessError("Core VM SSH host key verification failed")
        time.sleep(2)
    raise HarnessError("timed out waiting for authenticated Core VM SSH and cloud-init")


def _space(path, allocated=0):
    # Budget for every remaining sparse block, including after a restart.
    if shutil.disk_usage(path).free < max(0, DISK - allocated) + 8 * GIB:
        raise HarnessError("insufficient backing volume space for 96 GiB disk and 8 GiB reserve")


def _available_ram():
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            match = re.fullmatch(r"MemAvailable:\s+(\d+)\s+kB", line)
            if match:
                return int(match[1]) * 1024
    raise HarnessError("cannot determine available host RAM from /proc/meminfo")


def ensure_vm(root: Path) -> list[str]:
    """Provision once, then start or reconnect to this root's simulation VM."""
    missing = requirements()
    if missing:
        raise HarnessError("Core VM requires: " + ", ".join(missing))
    with _locked(root, create=True) as guest:
        if not guest.exists() and not guest.is_symlink():
            _space(guest.parent)
            _provision(guest)
        state = _state(guest)
        _space(guest, (guest / "disk.raw").stat().st_blocks * 512)
        if _running(guest, state):
            return _ready(guest, state)
        if _available_ram() < 10.5 * GIB:
            raise HarnessError("need 10.5 GiB available RAM to start the 9 GiB Core VM")
        _start(guest, state)
        try:
            return _ready(guest, state)
        except (HarnessError, OSError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
            try:
                _running(guest, state, stop=True)
            except (HarnessError, OSError, ValueError) as shutdown:
                raise HarnessError(f"{exc}; VM shutdown unconfirmed: {shutdown}") from exc
            raise


def stop_vm(root: Path) -> None:
    """Ask only this guest to power off via ACPI. Never force termination."""
    if not root.exists() and not root.is_symlink():
        return
    with _locked(root, create=False) as guest:
        if guest.exists() or guest.is_symlink():
            _running(guest, _state(guest), stop=True)
