"""Offline inspection of a Git tree and decoded RunMetadata projections."""
import json
import resource
import time
from pathlib import Path

REVISION = "b602f934667b231bd3fc1a4d0dec4cc1962ed618"
APIS = (
    "assets/catalog/proto/v1/asset_catalog.proto",
    "assets/processes/proto/process_asset.proto",
    "executive/proto/executive_service.proto",
    "executive/proto/run_metadata.proto",
    "executive/proto/behavior_tree.proto",
    "skills/proto/skill_registry.proto",
    "resources/proto/resource_registry.proto",
)
STATES = ("ACCEPTED", "PREPARING", "RUNNING", "SUSPENDING", "SUSPENDED",
          "CANCELING", "SUCCEEDED", "FAILED", "CANCELED")


def inventory(index):
    if index.get("sha") != REVISION or index.get("truncated") is not False:
        raise ValueError("Expected the complete pinned Core tree response")
    blobs = {item["path"]: item["sha"] for item in index["tree"]
             if item["type"] == "blob" and item["mode"] == "100644"}
    return {path: blobs.get("intrinsic_apis/intrinsic/" + path) for path in APIS}


def inspect_metadata(metadata):
    state = metadata.get("operationState")
    return {"operation_state": state if state in STATES else "UNKNOWN",
            "reported_mode": metadata.get("simulationMode"),
            "execution_environment": "unverified", "insertion": "unverified"}


def main():
    start = time.monotonic()
    sources = inventory(json.loads(Path("tree.json").read_text()))
    cases = json.loads(Path("cases.json").read_text())
    if not cases:
        raise ValueError("No replay controls")
    failures = sum(not sha for sha in sources.values())
    replay = []
    for metadata, expected in cases:
        result = inspect_metadata(metadata)
        replay.append(result)
        failures += (result["operation_state"] != expected or
                     result["execution_environment"] != "unverified" or
                     result["insertion"] != "unverified")
    observations = {
        "source_revision_reported": REVISION, "source_blobs": sources,
        "host_snapshot": json.loads(Path("host.json").read_text()),
        "synthetic_replay": replay,
        "scope": "Source paths and synthetic metadata only. No endpoint or robot inspected.",
    }
    metrics = {"failed_checks": failures, "inspection_seconds": time.monotonic() - start,
               "linux_process_peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}
    Path("result.json").write_text(json.dumps({"metrics": metrics, "observations": observations}, indent=2))


if __name__ == "__main__":
    main()
