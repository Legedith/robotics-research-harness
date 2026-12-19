"""Stage a Core GitHub tree response and host facts outside the checkout."""
import json
import platform
import shutil
import sys
from pathlib import Path

source = Path(__file__).parent
tree, destination, volume = map(Path, sys.argv[1:])
destination.mkdir(mode=0o700)
for name in ("experiment.json", "inspect_core.py", "cases.json"):
    shutil.copyfile(source / name, destination / name)
shutil.copyfile(tree, destination / "tree.json")
facts = {
    "os": platform.freedesktop_os_release()["PRETTY_NAME"],
    "architecture": platform.machine(),
    "volume_free_bytes": shutil.disk_usage(volume).free,
    "tools_on_path": {key: bool(shutil.which(key)) for key in ("k3s", "inctl", "gh", "git-lfs", "ros2")},
    "memory_kib": {line.split(":")[0]: int(line.split()[1])
                   for line in Path("/proc/meminfo").read_text().splitlines()
                   if line.startswith(("MemAvailable:", "MemTotal:"))},
}
(destination / "host.json").write_text(json.dumps(facts, indent=2))
