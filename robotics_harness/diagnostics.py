"""Read-only robotics diagnostics for transforms and sampled traces."""

from collections import deque
import csv
from decimal import Decimal, InvalidOperation
import hashlib
import io
import json
import math
from pathlib import Path
from statistics import median

from .records import HarnessError, JSON_LIMIT, open_regular, text_field, unique_keys, valid_number


def load_bytes(path, limit):
    with open_regular(path) as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise HarnessError(f"input exceeds {limit} bytes: {path}")
    return raw, {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}


def positive(number, name, *, allow_zero=False):
    if not valid_number(number) or number < 0 or (number == 0 and not allow_zero):
        raise HarnessError(f"{name} must be a finite {'nonnegative' if allow_zero else 'positive'} number")


def multiply(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw,
            aw * bw - ax * bx - ay * by - az * bz)


def conjugate(q):
    return (-q[0], -q[1], -q[2], q[3])


def rotate(q, v):
    return multiply(multiply(q, (*v, 0.0)), conjugate(q))[:3]


def compose(a, b):
    at, aq = a
    bt, bq = b
    return tuple(x + y for x, y in zip(at, rotate(aq, bt))), multiply(aq, bq)


def inverse(transform):
    t, q = transform
    qi = conjugate(q)
    return rotate(qi, tuple(-axis for axis in t)), qi


def transform_components(entry):
    if not isinstance(entry, dict) or set(entry) != {"parent", "child", "translation_m", "quaternion_xyzw"}:
        raise HarnessError("each transform requires parent, child, translation_m, and quaternion_xyzw")
    for key in ("parent", "child"):
        text_field(entry[key], f"transform {key}")
    parent, child = entry["parent"], entry["child"]
    if parent == child:
        raise HarnessError("parent and child must name different frames")
    t, q = entry["translation_m"], entry["quaternion_xyzw"]
    for value, width in ((t, 3), (q, 4)):
        if not isinstance(value, list) or len(value) != width or not all(valid_number(x) for x in value):
            raise HarnessError("expected finite XYZ metres and XYZW quaternion")
    norm = math.hypot(*q)
    if abs(norm - 1) > 0.001:
        raise HarnessError(f"quaternion is not unit length on {parent} → {child}")
    return parent, child, (t, tuple(component / norm for component in q))


def frames(path, translation_tolerance, rotation_tolerance):
    positive(translation_tolerance, "translation tolerance", allow_zero=True)
    positive(rotation_tolerance, "rotation tolerance", allow_zero=True)
    raw, source = load_bytes(path, JSON_LIMIT)
    try:
        payload = json.loads(raw, object_pairs_hook=unique_keys)
    except (ValueError, RecursionError) as exc:
        raise HarnessError(f"cannot decode transform graph: {exc}") from exc
    if (not isinstance(payload, dict) or set(payload) != {"transforms"}
            or not isinstance(payload["transforms"], list) or not 1 <= len(payload["transforms"]) <= 4096):
        raise HarnessError("provide a transforms array containing 1–4096 transforms")
    edges = [transform_components(entry) for entry in payload["transforms"]]
    adjacency = {}
    for index, (parent, child, value) in enumerate(edges):
        adjacency.setdefault(parent, []).append((index, child, value))
        adjacency.setdefault(child, []).append((index, parent, inverse(value)))
    tree_edges, poses, components = set(), {}, []
    for root in sorted(adjacency):
        if root in poses:
            continue
        poses[root] = ((0, 0, 0), (0, 0, 0, 1))
        queue, members = deque([root]), []
        while queue:
            parent = queue.popleft()
            members.append(parent)
            for index, child, value in adjacency[parent]:
                if child not in poses:
                    poses[child] = compose(poses[parent], value)
                    tree_edges.add(index)
                    queue.append(child)
        components.append(sorted(members))
    checks = []
    for index, (parent, child, (t, q)) in enumerate(edges):
        if index in tree_edges:
            continue
        estimate_t, estimate_q = compose(inverse(poses[parent]), poses[child])
        distance = math.dist(estimate_t, t)
        rotation_delta = multiply(conjugate(q), estimate_q)
        angle = math.degrees(2 * math.atan2(math.hypot(*rotation_delta[:3]), abs(rotation_delta[3])))
        checks.append({"edge": index + 1, "parent": parent, "child": child,
                       "translation_residual_m": distance, "rotation_residual_deg": angle,
                       "met": distance <= translation_tolerance and angle <= rotation_tolerance})
    inconsistent = sum(not check["met"] for check in checks)
    return {"source": source, "convention": "parent_T_child, metres, XYZW",
            "components": components, "edge_count": len(edges), "checks": checks,
            "inconsistent_closures": inconsistent,
            "coverage": "redundant_paths" if checks else "no_redundant_paths",
            "assessment": "inconsistent" if inconsistent else "consistent" if checks else "unmeasured"}


def stall_windows(samples, gap, window, progress, demand):
    candidates = []
    measured, minima, maxima = deque(), deque(), deque()
    for index, point in enumerate(samples):
        previous = samples[index - 1] if index else None
        if (point is None or previous is None or not 0 < point[0] - previous[0] <= gap
                or abs(point[2]) < demand):
            measured.clear()
            minima.clear()
            maxima.clear()
        if point is None or abs(point[2]) < demand:
            continue
        stamp, value, _ = point
        measured.append((index, stamp))
        for extrema, discard in ((minima, lambda old: old >= value), (maxima, lambda old: old <= value)):
            while extrema and discard(extrema[-1][1]):
                extrema.pop()
            extrema.append((index, value))
        while len(measured) > 1 and measured[1][1] <= stamp - window:
            measured.popleft()
        first_index, first_time = measured[0]
        for extrema in (minima, maxima):
            while extrema[0][0] < first_index:
                extrema.popleft()
        span = maxima[0][1] - minima[0][1]
        if stamp - first_time >= window and span <= progress:
            if candidates and first_index <= candidates[-1]["end_row"] - 2:
                candidates[-1]["end_s"] = float(stamp)
                candidates[-1]["end_row"] = index + 2
                candidates[-1]["qualifying_windows"] += 1
            else:
                candidates.append({"start_s": float(first_time), "end_s": float(stamp),
                                   "start_row": first_index + 2, "end_row": index + 2, "qualifying_windows": 1})
    return candidates


def trace(path, time_name, value_name, command_name, gap, window, progress, demand):
    for number, name in ((gap, "max gap"), (window, "window"), (demand, "minimum command")):
        positive(number, name)
    positive(progress, "minimum progress", allow_zero=True)
    raw, source = load_bytes(path, 16 * 1024 * 1024)
    try:
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""))
        columns = [time_name, value_name] + ([command_name] if command_name else [])
        if (not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames)
                or len(set(columns)) != len(columns) or any(name not in reader.fieldnames for name in columns)):
            raise HarnessError(f"trace must include uniquely named {', '.join(columns)} columns")
        samples = []
        for index, row in enumerate(reader):
            if index >= 100_000:
                raise HarnessError("trace exceeds 100000 records")
            try:
                values = tuple(Decimal(row[name]) for name in columns)
                samples.append(values if all(valid_number(float(value)) for value in values) else None)
            except (ValueError, TypeError, InvalidOperation):
                samples.append(None)
    except (UnicodeError, csv.Error) as exc:
        raise HarnessError(f"cannot read trace CSV: {exc}") from exc
    transitions = [current[0] - previous[0] for previous, current in zip(samples, samples[1:])
                   if current is not None and previous is not None]
    positive_deltas = [delta for delta in transitions if delta > 0]
    # Compare discrete CSV samples in the units written by the producer.
    gap_decimal = Decimal(str(gap))
    candidates = None
    if command_name:
        limits = (gap_decimal, Decimal(str(window)), Decimal(str(progress)), Decimal(str(demand)))
        candidates = stall_windows(samples, *limits)
    return {"source": source, "rows": len(samples), "usable_rows": sum(sample is not None for sample in samples),
            "invalid_rows": sum(sample is None for sample in samples), "duplicate_times": transitions.count(0),
            "backward_steps": sum(delta < 0 for delta in transitions), "large_gaps": sum(delta > gap_decimal for delta in transitions),
            "median_positive_delta_s": float(median(positive_deltas)) if positive_deltas else None,
            "thresholds": {"max_gap_s": gap, "window_s": window, "max_measured_span": progress, "min_command": demand},
            "stall_coverage": "assessed" if command_name else "command_column_required",
            "stall_candidates": candidates}


def register(commands):
    inspect = commands.add_parser("inspect", help="inspect transform closure and trace integrity offline")
    kinds = inspect.add_subparsers(dest="inspect_kind", required=True)
    graph = kinds.add_parser("frames", help="check redundant paths in a transform graph")
    graph.add_argument("file", type=Path)
    graph.add_argument("--translation-tolerance", type=float, default=0.001, help="metres")
    graph.add_argument("--rotation-tolerance", type=float, default=0.1, help="degrees")
    series = kinds.add_parser("trace", help="find time gaps and candidate stalls in CSV")
    series.add_argument("file", type=Path)
    series.add_argument("--time", default="time_s")
    series.add_argument("--value", required=True)
    series.add_argument("--command", dest="command_column")
    series.add_argument("--max-gap", type=float, default=0.25, help="seconds")
    series.add_argument("--window", type=float, default=1.0, help="seconds")
    series.add_argument("--max-span", type=float, default=0.001, help="in the measured value's units")
    series.add_argument("--min-command", type=float, default=0.01, help="in the command's units")


def dispatch(args):
    if args.inspect_kind == "frames":
        return frames(args.file, args.translation_tolerance, args.rotation_tolerance), 0
    return trace(args.file, args.time, args.value, args.command_column, args.max_gap,
                 args.window, args.max_span, args.min_command), 0
