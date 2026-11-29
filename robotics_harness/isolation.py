"""Build the dedicated Linux adapter sandbox without exposing the host workspace."""

from pathlib import Path
import shutil
import sys

from .records import HarnessError


def bubblewrap(command, work):
    executable = shutil.which("bwrap")
    if sys.platform != "linux" or not executable:
        raise HarnessError("bubblewrap isolation requires Linux and bwrap")
    roots = [Path(path) for path in ("/usr", "/bin", "/lib", "/lib64", "/etc/ld.so.cache")
             if Path(path).exists()]
    # Preserve a Python virtual environment's paths, without exposing its parent.
    python = Path(sys.executable).absolute()
    if Path(command[0]) == python and sys.prefix != sys.base_prefix:
        roots.append(Path(sys.prefix).resolve())
    target = Path(command[0])
    if not any(target.is_relative_to(root) for root in roots):
        raise HarnessError("sandbox executable must be a system binary or the harness Python interpreter")
    if any(root.is_relative_to(work) for root in roots):
        raise HarnessError("sandbox runtime cannot be inside the writable work directory")
    args = [executable, "--unshare-all", "--die-with-parent", "--cap-drop", "ALL",
            "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    for root in sorted(set(roots), key=lambda path: len(path.parts)):
        args.extend(("--ro-bind", str(root), str(root)))
    args.extend(("--bind", str(work), "/work", "--chdir", "/work", "--", *command))
    return args
