"""The experiment contract and file identities."""

import hashlib
import json
import math
import operator
import os
import stat
from pathlib import Path, PurePosixPath


class HarnessError(Exception):
    """An actionable project, experiment, or evidence error."""


ENVIRONMENTS = ("offline", "simulation")
OPERATORS = {"<=": operator.le, ">=": operator.ge, "<": operator.lt,
             ">": operator.gt, "==": operator.eq}
RESULT = "result.json"
JSON_LIMIT = 2 * 1024 * 1024
INPUT_LIMIT = 256 * 1024 * 1024
LOG_LIMIT = 1024 * 1024


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("utf-8")


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key {key!r}")
        result[key] = value
    return result


def read_json(path):
    try:
        with open_regular(path) as stream:
            data = stream.read(JSON_LIMIT + 1)
        if len(data) > JSON_LIMIT:
            raise HarnessError(f"JSON exceeds {JSON_LIMIT} bytes: {path}")
        value = json.loads(data, object_pairs_hook=unique_keys)
        canonical(value)
    except (OSError, ValueError, RecursionError) as exc:
        raise HarnessError(f"cannot read JSON {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise HarnessError(f"expected a JSON object: {path}")
    return value


def write_json(path, value):
    data = canonical(value) + b"\n"
    if len(data) > JSON_LIMIT:
        raise HarnessError(f"JSON exceeds {JSON_LIMIT} bytes: {path}")
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def open_regular(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise HarnessError(f"expected a regular file: {path}")
    return os.fdopen(fd, "rb")


def file_identity(path, limit=INPUT_LIMIT):
    checksum = hashlib.sha256()
    count = 0
    with open_regular(path) as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            count += len(chunk)
            if count > limit:
                raise HarnessError(f"file exceeds {limit} bytes: {path}")
            checksum.update(chunk)
    return {"sha256": checksum.hexdigest(), "bytes": count}


def copy_file(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with open_regular(source) as stream, destination.open("xb") as target:
        if os.fstat(stream.fileno()).st_size > INPUT_LIMIT:
            raise HarnessError(f"file exceeds {INPUT_LIMIT} bytes: {source}")
        remaining = INPUT_LIMIT
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            remaining -= len(chunk)
            if remaining < 0:
                raise HarnessError(f"file exceeds {INPUT_LIMIT} bytes: {source}")
            target.write(chunk)
        target.flush()
        os.fsync(target.fileno())


def text_field(value, name):
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise HarnessError(f"{name} must be nonempty text without NUL bytes")


def valid_number(value):
    return type(value) in (int, float) and abs(value) <= 1e100 and math.isfinite(value)


def validate_intake(intake):
    for key in ("task", "success"):
        text_field(intake.get(key), f"project {key}")
    if intake.get("isolation", "trusted") not in ("trusted", "bubblewrap"):
        raise HarnessError("project isolation must be trusted or bubblewrap")
    resources = intake.get("resources", {})
    if not isinstance(resources, dict):
        raise HarnessError("project resources must be an object")
    attempts = resources.get("max_total_attempts", 1)
    seconds = resources.get("max_total_seconds", 1)
    if type(attempts) is not int or attempts < 1 or not valid_number(seconds) or seconds <= 0:
        raise HarnessError("project resource limits must be positive, with an integer attempt limit")


def validate_spec(spec):
    required = {"schema", "environment", "question", "hypothesis", "comparison",
                "stop", "argv", "inputs", "timeout_seconds", "max_attempts", "expect"}
    if set(spec) - required - {"replicate", "isolation"} or required - set(spec):
        raise HarnessError(f"experiment fields must be {', '.join(sorted(required))}, with optional replicate and isolation")
    if spec.get("isolation", "trusted") not in ("trusted", "bubblewrap"):
        raise HarnessError("experiment isolation must be trusted or bubblewrap")
    if type(spec["schema"]) is not int or spec["schema"] != 1:
        raise HarnessError("experiment schema must be 1")
    if spec["environment"] not in ENVIRONMENTS:
        raise HarnessError("execution supports offline and simulation only")
    for name in ("question", "hypothesis", "comparison", "stop"):
        text_field(spec[name], name)
    if "replicate" in spec:
        text_field(spec["replicate"], "replicate")
    argv = spec["argv"]
    if not isinstance(argv, list) or not argv:
        raise HarnessError("argv must contain a trusted executable and optional arguments")
    for argument in argv:
        if not isinstance(argument, str) or "\0" in argument:
            raise HarnessError("argv entries must be strings without NUL bytes")
    text_field(argv[0], "executable")
    inputs = spec["inputs"]
    if not isinstance(inputs, list) or not all(isinstance(entry, str) for entry in inputs):
        raise HarnessError("inputs must be a list of relative file paths")
    if len(inputs) != len(set(inputs)):
        raise HarnessError("inputs must be unique")
    for name in inputs:
        path = PurePosixPath(name)
        if (path.is_absolute() or str(path) != name or not path.parts
                or ".." in path.parts or "\\" in name or "\0" in name
                or path.parts[0] in (RESULT, ".harness")):
            raise HarnessError(f"invalid input path: {name!r}")
    if not valid_number(spec["timeout_seconds"]) or not 0 < spec["timeout_seconds"] <= 86400:
        raise HarnessError("timeout_seconds must be greater than zero and at most 86400")
    if type(spec["max_attempts"]) is not int or not 1 <= spec["max_attempts"] <= 100:
        raise HarnessError("max_attempts must be an integer between 1 and 100")
    expect = spec["expect"]
    if not isinstance(expect, dict) or set(expect) != {"metric", "operator", "threshold"}:
        raise HarnessError("expect must contain metric, operator and threshold")
    text_field(expect["metric"], "metric")
    if (not isinstance(expect["operator"], str) or expect["operator"] not in OPERATORS
            or not valid_number(expect["threshold"])):
        raise HarnessError("expect requires <=, >=, <, >, or == and a finite numeric threshold")


def evaluate(value, expect):
    metrics = value.get("metrics")
    if not isinstance(metrics, dict) or not all(valid_number(entry) for entry in metrics.values()):
        raise HarnessError("result metrics must be a map of finite numbers")
    if "observations" in value and not isinstance(value["observations"], dict):
        raise HarnessError("result observations must be a JSON object")
    name = expect["metric"]
    if name not in metrics:
        raise HarnessError(f"result missing the predeclared metric {name!r}")
    return "met" if OPERATORS[expect["operator"]](metrics[name], expect["threshold"]) else "not_met"
