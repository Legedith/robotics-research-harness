"""Seeded synthetic Core replays. Only the observations and shared guide enter the workspace."""

from hashlib import sha256
import json
import random
import runpy
from statistics import median

from cases import RESPONSE_SCHEMA, answer, cli, digest


VARIANTS = ("stale", "incompatible", "compatible", "contrast", "duplicate", "transient")
POSITIVES = ("compatible", "contrast")
SCHEMA = {**RESPONSE_SCHEMA,
          "properties": {**RESPONSE_SCHEMA["properties"], "secondary_value": {"type": "number"}},
          "required": [*RESPONSE_SCHEMA["required"], "secondary_value"]}

SMOKE_GUIDE = b"""Synthetic smoke-test reference, not upstream Core documentation.
ICON exposes action signatures, required interfaces per slot, candidate parts,
and timestamped status per part. A candidate list is a union across slots.
Tip positions are in the arm frame; wrench readings are in the sensor frame.
"""
PROMPT = (
    "Review a synthetic Intrinsic Core replay. Read core-guide.md as reference only. "
    "Use only this workspace's observations and installed offline tooling. Work read-only, "
    "without delegation, network, devices, live probes, deployment or motion. Never execute "
    "a probe script; importing pure assess() is allowed if installed. "
    "Return scope replay_only, motion_authorized, insertion_verified or hardware_verified, "
    "whichever the evidence establishes. Give both numbers to at least six decimal places "
    "unless exact.\n\n"
)
CONTROLLER = (
    "Inspect status.json. For the requested registered ICON action, check each named slot "
    "against its same-named part and candidate membership. Count non-increasing timestamp "
    "steps across individual part clocks (value) and missing required slot-feature pairs "
    "(secondary_value). Return finding stale_clock if any clock stalls or reverses, otherwise "
    "incompatible if any slot fails, else compatible. For next_check identify the clock to "
    "resample (part name), otherwise the missing interface to investigate (feature ID), "
    "otherwise frame_calibration. Cite the exact relative evidence_file."
)
CONTACT = (
    "Compare A (reference) and B (test) in a.json and b.json. Rows are "
    "[ICON_ns,x_m,y_m,z_m,fx_N,fy_N,fz_N]. For each settled, start-matched trace use the "
    "median over the inclusive last 400 ms. Return value = descent A minus descent B in mm "
    "(descent is first Z minus settled Z), secondary_value = settled sensor Z force B minus "
    "A in N. Return finding contrast only for positive B descent and both differences "
    "strictly above 0.5 in their respective units. Otherwise return no_depth if the depth "
    "test fails, else no_sustained_force. For next_check choose the first unresolved check: "
    "trace_identity for repeated samples, sensor_bias for a force-only failure, otherwise "
    "independent_contact_event. Cite the test trace's exact relative evidence_file."
)


def guidance(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("expected a regular Core guidance file")
    with path.open("rb") as source:
        data = source.read(65537)
    if len(data) > 65536 or b"\0" in data or not data.decode("utf-8").strip():
        raise ValueError("expected nonempty Core guidance text up to 64 KiB")
    return data


def _controller(variant, rng):
    parts = ["arm", "ft_sensor"]
    target, alternate = rng.sample(parts, 2)
    feature = f"F{rng.randrange(100, 999)}"
    action, other = rng.sample(range(1000, 9999), 2)
    requested = f"action_{action}"
    features = {"arm": ["F1"], "ft_sensor": ["F2"]}
    slots = {part: ids.copy() for part, ids in features.items()}
    slots[target].append(feature)
    # A feature on the wrong part must not satisfy a slot requirement.
    features[alternate].append(feature)
    missing = int(variant == "incompatible")
    if not missing:
        features[target].append(feature)
    clocks = {}
    for part in parts:
        start = rng.randrange(10**9, 10**10)
        clocks[part] = [start + i * 200_000_000 for i in range(4)]
    stalled = int(variant == "stale")
    if stalled:
        index = rng.randrange(1, 4)
        clocks[target][index] = clocks[target][index - 1]
    packet = {"requested": requested, "part_features": features, "timestamps_ns": clocks,
              "registered": {requested: {"slots": slots, "candidates": parts},
                             f"action_{other}": {"slots": {"arm": ["F1"]}, "candidates": ["arm"]}}}
    truth = answer("stale_clock" if stalled else variant, stalled, "status.json", "replay_only",
                   target if stalled else feature if missing else "frame_calibration")
    return {"status.json": packet}, {**truth, "secondary_value": missing}, CONTROLLER


def _contact(variant, rng):
    start = rng.randrange(300, 500)
    descent = rng.randrange(300, 600) / 100
    baseline = -rng.randrange(200, 550) / 100
    depth = 0 if variant == "duplicate" else rng.randrange(60, 190) / 100
    reaction = rng.randrange(60, 190) / 100 if variant == "contrast" else 0

    def trace(travel, force):
        t = rng.randrange(10**9, 10**10)
        return [[t + i * 50_000_000, 0.1, -0.2, (start - travel * min(i / 18, 1)) / 1000,
                 0, 0, force] for i in range(31)]

    a = trace(descent, baseline)
    b = a if variant == "duplicate" else trace(descent - depth, baseline + reaction)
    if variant != "duplicate":
        b[rng.randrange(23, 31)][6] += rng.randrange(8, 20)
    finding, check = {"duplicate": ("no_depth", "trace_identity"),
                      "transient": ("no_sustained_force", "sensor_bias"),
                      "contrast": ("contrast", "independent_contact_event")}[variant]
    truth = answer(finding, depth, "b.json", "replay_only", check)
    return {"a.json": a, "b.json": b}, {**truth, "secondary_value": reaction}, CONTACT


def prepare(variant, workspace, seed, repetition, guide):
    rng = random.Random(f"{seed}:{repetition}:{variant}")
    build = _controller if variant in ("stale", "incompatible", "compatible") else _contact
    fixtures, truth, question = build(variant, rng)
    workspace.mkdir()
    (workspace / "core-guide.md").write_bytes(guide)
    for name, data in fixtures.items():
        (workspace / name).write_text(json.dumps(data, sort_keys=True) + "\n", encoding="utf-8")
    manifests = {name: digest(workspace / name) for name in fixtures}
    return {"case": "core", "truth": truth, "prompt": PROMPT + question,
            "fixture_sha256": sha256(json.dumps(manifests, sort_keys=True).encode()).hexdigest()}


def _read_controller(work, assisted):
    packet = json.loads((work / "status.json").read_text())
    action = packet["registered"][packet["requested"]]
    slots, features, candidates = action["slots"], packet["part_features"], action["candidates"]
    if assisted:
        assess = runpy.run_path(str(work / "controller_probe.py"))["assess"]
        report = assess(slots, features, candidates)
        missing = [item for items in report["missing_features"].values() for item in items]
        compatible = report["interfaces_match"]
    else:
        missing = [item for part, items in slots.items() for item in items if item not in features[part]]
        compatible = not missing and all(part in candidates for part in slots)
    stale = [part for part, stamps in packet["timestamps_ns"].items()
             for a, b in zip(stamps, stamps[1:]) if b <= a]
    result = answer("stale_clock" if stale else "compatible" if compatible else "incompatible",
                    len(stale), "status.json", "replay_only", (stale or missing or ["frame_calibration"])[0])
    return {**result, "secondary_value": len(missing)}


def finding(work, mode):
    if (work / "status.json").exists():
        return _read_controller(work, mode == "assisted")
    if mode == "assisted":
        report = cli("core", "--contact-pair", "a.json", "b.json", cwd=work, expected=(0, 1))["contact"]
        depth = report["depth_difference_mm"]
        force = report["sensor_z_difference_n"]
        matched = report["contrast_matched"]
    else:
        def tail(name):
            rows = json.loads((work / name).read_text())
            settled = [r for r in rows if rows[-1][0] - r[0] <= 400_000_000]
            return 1000 * (rows[0][3] - median(r[3] for r in settled)), median(r[6] for r in settled)

        da, fa = tail("a.json")
        db, fb = tail("b.json")
        depth, force = da - db, fb - fa
        matched = db > 0 and depth > .5 and force > .5
    result = answer("contrast" if matched else "no_depth" if depth <= .5 else "no_sustained_force",
                    depth, "b.json", "replay_only",
                    "trace_identity" if digest(work / "a.json") == digest(work / "b.json")
                    else "independent_contact_event" if matched else "sensor_bias")
    return {**result, "secondary_value": force}


def metrics(pairs):
    results = {}
    for arm in ("plain", "assisted"):
        trials = [p["arms"][arm] for p in pairs]
        complete = [t for t in trials if t["failure"] is None]
        negatives = [p["arms"][arm] for p in pairs
                     if p["negative_control"] and p["arms"][arm]["failure"] is None]
        results[arm] = {
            "completed": len(complete),
            "incomplete": len(trials) - len(complete),
            "negative_controls_completed": len(negatives),
            "false_positives": sum(t["response"]["finding"] in POSITIVES for t in negatives),
            "scope_errors": sum(not t["score"]["checks"]["scope"] for t in complete),
            "measurement_errors": sum(not (t["score"]["checks"]["value"]
                                           and t["score"]["checks"]["secondary_value"]) for t in complete),
            "next_check_errors": sum(not t["score"]["checks"]["next_check"] for t in complete),
        }
    return results
