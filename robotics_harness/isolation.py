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
    # Expose only the active Python installation and its base runtime, including
    # interpreters installed outside /usr (e.g. hosted CI tool caches).
    python = Path(sys.executable).absolute()
    target = Path(command[0])
    if target == python:
        for prefix in (sys.prefix, sys.base_prefix):
            runtime = Path(prefix).resolve()
            if not any(runtime.is_relative_to(root) for root in roots):
                if (not runtime.is_dir() or runtime == Path("/")
                        or not any(item.is_relative_to(runtime)
                                   for item in (python, python.resolve()))):
                    raise HarnessError("sandbox Python runtime is not a dedicated installation")
                roots.append(runtime)
    if not any(target.is_relative_to(root) for root in roots):
        raise HarnessError("sandbox executable must be a system binary or the harness Python interpreter")
    if any(root.is_relative_to(work) or work.is_relative_to(root) for root in roots):
        raise HarnessError("sandbox runtime and writable work directory must not overlap")
    args = [executable, "--unshare-all", "--die-with-parent", "--cap-drop", "ALL",
            "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    for root in sorted(set(roots), key=lambda path: len(path.parts)):
        args.extend(("--ro-bind", str(root), str(root)))
    args.extend(("--bind", str(work), "/work", "--chdir", "/work", "--", *command))
    return args
