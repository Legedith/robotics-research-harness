"""Read offline ROS bag storage indexes and declared URDF joint topology."""

from collections import Counter, defaultdict
from contextlib import closing
from graphlib import CycleError, TopologicalSorter
import os
from pathlib import Path, PurePosixPath
import sqlite3
import sys
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

from .diagnostics import load_bytes
from .records import JSON_LIMIT, HarnessError, copy_file, file_identity, text_field


MAX_SHARDS = 64
MAX_TOPICS = 4096
MAX_LINKS = 4096
JOINT_TYPES = ("fixed", "continuous", "revolute", "prismatic", "planar", "floating")


def integer(value, field, *, signed=False):
    minimum = -(2**63) if signed else 0
    if type(value) is not int or not minimum <= value < 2**63:
        raise HarnessError(f"{field} must be a {'signed' if signed else 'nonnegative'} 64-bit integer")
    return value


def mapping(value, field):
    if not isinstance(value, dict):
        raise HarnessError(f"{field} must be a mapping")
    return value


def topic_key(name, message_type, serialization):
    for value, field in ((name, "name"), (message_type, "type"), (serialization, "serialization format")):
        text_field(value, f"topic {field}")
        if len(value) > 1024:
            raise HarnessError(f"topic {field} exceeds 1024 characters")
    return name, message_type, serialization


def topic_entry(key, count):
    name, message_type, serialization = key
    return {"name": name, "type": message_type, "serialization_format": serialization, "message_count": count}


def load_bag_metadata(path):
    try:
        import yaml
    except ImportError as exc:
        raise HarnessError("install the optional 'rosbag' extra to read metadata.yaml, or inspect a .db3 directly") from exc

    class MetadataLoader(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            result = super().construct_mapping(node, deep=deep)
            if len(result) != len(node.value):
                raise HarnessError("metadata.yaml has duplicate mapping keys")
            return result

    raw, identity = load_bytes(path, JSON_LIMIT)
    try:
        metadata = yaml.load(raw, Loader=MetadataLoader)
    except (yaml.YAMLError, ValueError, RecursionError) as exc:
        raise HarnessError(f"cannot decode rosbag2 metadata.yaml: {exc}") from exc
    doc = mapping(metadata, "rosbag2 metadata")
    info = mapping(doc.get("rosbag2_bagfile_information"), "rosbag2_bagfile_information")
    storage = info.get("storage_identifier")
    text_field(storage, "storage_identifier")
    paths = info.get("relative_file_paths")
    if not isinstance(paths, list) or not 1 <= len(paths) <= MAX_SHARDS:
        raise HarnessError(f"relative_file_paths must list 1–{MAX_SHARDS} storage files")
    for name in paths:
        text_field(name, "relative storage path")
        relative = PurePosixPath(name)
        if relative.is_absolute() or str(relative) != name or not relative.parts or ".." in relative.parts or "\\" in name:
            raise HarnessError(f"invalid relative storage path: {name!r}")
    if len(set(paths)) != len(paths):
        raise HarnessError("relative_file_paths contains duplicate storage files")

    topics = info.get("topics_with_message_count")
    if not isinstance(topics, list) or len(topics) > MAX_TOPICS:
        raise HarnessError(f"topics_with_message_count must be a list of at most {MAX_TOPICS} topics")
    counts = {}
    for raw_topic in topics:
        raw_topic = mapping(raw_topic, "topic entry")
        topic = mapping(raw_topic.get("topic_metadata"), "topic_metadata")
        key = topic_key(topic.get("name"), topic.get("type"), topic.get("serialization_format"))
        if key in counts:
            raise HarnessError(f"metadata has repeated topic declaration for {key[0]!r}")
        counts[key] = integer(raw_topic.get("message_count"), "topic message_count")

    duration = mapping(info.get("duration"), "duration")
    start = mapping(info.get("starting_time"), "starting_time")
    compression = info.get("compression_mode", "")
    if not isinstance(compression, str):
        raise HarnessError("metadata compression_mode must be a string")
    return {
        "source": identity, "storage_identifier": storage, "relative_file_paths": paths,
        "version": integer(info.get("version"), "version"), "compression_mode": compression,
        "message_count": integer(info.get("message_count"), "message_count"),
        "duration_ns": integer(duration.get("nanoseconds"), "duration.nanoseconds"),
        "starting_time_ns": integer(start.get("nanoseconds_since_epoch"), "starting_time.nanoseconds_since_epoch", signed=True),
        "topics": [topic_entry(key, count) for key, count in sorted(counts.items())],
    }


def storage_stamp(path):
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = path.with_name(path.name + suffix)
        if sidecar.exists() or sidecar.is_symlink():
            raise HarnessError(f"close and finalize the SQLite bag before inspection: {sidecar.name} exists")
    info = path.lstat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def read_sqlite_index(database):
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema = OFF")
        db.execute("PRAGMA query_only = ON")
        tables = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_schema WHERE type = 'table' AND name IN ('topics', 'messages')"
        )}
        if tables != {"topics", "messages"}:
            raise HarnessError("expected rosbag2 SQLite topics and messages tables")
        topics = db.execute("SELECT id, name, type, serialization_format FROM topics ORDER BY id LIMIT ?",
                            (MAX_TOPICS + 1,)).fetchall()
        if len(topics) > MAX_TOPICS:
            raise HarnessError(f"SQLite shard exceeds {MAX_TOPICS} topics")
        counts = {integer(row[0], "topic ID"): [0, None, None] for row in topics}
        if len(counts) != len(topics):
            raise HarnessError("SQLite shard has duplicate topic IDs")
        for topic_id, count, start, end, invalid in db.execute(
            "SELECT topic_id, count(*), min(timestamp), max(timestamp), "
            "sum(typeof(timestamp) <> 'integer') FROM messages GROUP BY topic_id"
        ):
            if type(topic_id) is not int or topic_id not in counts:
                raise HarnessError("SQLite shard has messages with an unknown topic ID")
            if invalid:
                raise HarnessError("SQLite shard has non-integer message timestamps")
            counts[topic_id] = [count, start, end]
    return [(topic_key(name, kind, serialization), counts[topic_id])
            for topic_id, name, kind, serialization in topics]


def inspect_shard(path):
    if path.resolve() != path:
        raise HarnessError(f"bag storage path contains a symlink: {path}")
    stamp = storage_stamp(path)
    with TemporaryDirectory(prefix="harness-rosbag-") as work:
        snapshot = Path(work) / "recording.db3"
        copy_file(path, snapshot)
        if storage_stamp(path) != stamp:
            raise HarnessError(f"bag storage changed during inspection: {path.name}")
        identity = file_identity(snapshot)
        try:
            entries = read_sqlite_index(snapshot)
        except sqlite3.Error as exc:
            raise HarnessError(f"cannot read the rosbag2 SQLite index in {path.name}: {exc}") from exc
    return identity, entries


def aggregate_index(entries):
    counts, starts, ends = Counter(), {}, {}
    for key, (count, start, end) in entries:
        if key not in counts and len(counts) == MAX_TOPICS:
            raise HarnessError(f"bag exceeds {MAX_TOPICS} distinct topic definitions")
        counts[key] += count
        if count:
            starts[key] = min(start, starts.get(key, start))
            ends[key] = max(end, ends.get(key, end))
    first = min(starts.values(), default=None)
    last = max(ends.values(), default=None)
    return {"message_count": sum(counts.values()), "first_timestamp_ns": first, "last_timestamp_ns": last,
            "duration_ns": last - first if first is not None else None,
            "topics": [{**topic_entry(key, count), "first_timestamp_ns": starts.get(key),
                        "last_timestamp_ns": ends.get(key)} for key, count in sorted(counts.items())]}


def compare_metadata(declared, observed):
    fields = ["message_count"]
    if observed["message_count"]:
        fields.extend(("starting_time_ns", "duration_ns"))
    observed = {**observed, "starting_time_ns": observed["first_timestamp_ns"]}
    differences = [{"field": field, "declared": declared[field], "observed": observed[field]}
                   for field in fields if declared[field] != observed[field]]
    topic_counts = []
    for view in (declared, observed):
        topic_counts.append({(row["name"], row["type"], row["serialization_format"]): row["message_count"]
                             for row in view["topics"]})
    claimed, indexed = topic_counts
    for key in sorted(claimed.keys() | indexed.keys()):
        if claimed.get(key) != indexed.get(key):
            name, message_type, serialization = key
            differences.append({"field": "topic_message_count", "name": name, "type": message_type,
                                "serialization_format": serialization,
                                "declared": claimed.get(key), "observed": indexed.get(key)})
    return differences


def rosbag(path, metadata_only=False):
    path = Path(os.path.abspath(path))
    # macOS exposes these standard directories through system-owned aliases.
    # Normalize only the known aliases, not arbitrary bag or shard symlinks.
    if sys.platform == "darwin":
        for name in ("var", "tmp", "etc"):
            alias = Path("/") / name
            canonical = Path("/private") / name
            if (path.is_relative_to(alias) and alias.is_symlink()
                    and alias.resolve() == canonical):
                path = canonical / path.relative_to(alias)
                break
    if path.is_dir():
        path = path / "metadata.yaml"
    declared = None
    if path.suffix in (".yaml", ".yml"):
        if path.resolve() != path:
            raise HarnessError(f"bag metadata path contains a symlink: {path}")
        declared = load_bag_metadata(path)
        storage = declared["storage_identifier"]
        names = declared["relative_file_paths"]
        if metadata_only or storage != "sqlite3" or declared["compression_mode"].lower() == "file":
            reason = "requested" if metadata_only else (
                "unsupported_storage" if storage != "sqlite3" else "compressed_storage_files"
            )
            return {"format": "rosbag2", "coverage": "metadata_only", "reason": reason, "declared": declared}
        parent = path.parent
    elif path.suffix == ".db3" and not metadata_only:
        names, parent = [path.name], path.parent
    else:
        raise HarnessError("provide a rosbag2 directory, metadata.yaml, or a finalized SQLite .db3 file")

    shards = []

    def read_entries():
        for name in names:
            if Path(name).suffix != ".db3":
                raise HarnessError(f"expected a .db3 file in SQLite metadata: {name}")
            identity, rows = inspect_shard(parent / name)
            shards.append({"path": name, "source": identity, "message_count": sum(values[0] for _, values in rows)})
            yield from rows

    observed = aggregate_index(read_entries())
    return {"format": "rosbag2", "coverage": "sqlite_index", "timestamp_scope": "storage_index_nanoseconds",
            "shards": shards, "observed": observed, "declared": declared,
            "differences": compare_metadata(declared, observed) if declared is not None else None}


def urdf(path):
    raw, identity = load_bytes(path, JSON_LIMIT)
    try:
        xml = raw.decode("utf-8-sig")
        if "<!DOCTYPE" in xml:
            raise HarnessError("URDF document type declarations are unsupported")
        robot = ElementTree.fromstring(xml)
    except (ElementTree.ParseError, UnicodeError) as exc:
        raise HarnessError(f"cannot decode URDF: {exc}") from exc
    if robot.tag != "robot":
        raise HarnessError("expected a URDF <robot> document")
    if any(node.tag.startswith("{http://www.ros.org/wiki/xacro}") for node in robot.iter()):
        raise HarnessError("provide an expanded URDF from xacro before inspection")
    robot_name = robot.get("name")
    text_field(robot_name, "robot name")
    link_elements, joint_elements = robot.findall("link"), robot.findall("joint")
    if not 1 <= len(link_elements) <= MAX_LINKS or len(joint_elements) > MAX_LINKS:
        raise HarnessError(f"expected 1–{MAX_LINKS} links and at most {MAX_LINKS} joints")

    link_names = [node.get("name") for node in link_elements]
    joint_names = [node.get("name") for node in joint_elements]
    for value in (*link_names, *joint_names):
        text_field(value, "link or joint name")
        if "${" in value or "$(" in value:
            raise HarnessError("provide an expanded URDF before inspecting link and joint names")
    issues = [{"kind": f"duplicate_{label}", "name": name}
              for label, names in (("link", link_names), ("joint", joint_names))
              for name, count in sorted(Counter(names).items()) if count > 1]
    dependencies = {name: set() for name in link_names}
    owners = defaultdict(list)
    joints = []
    for node in joint_elements:
        name, joint_type = node.get("name"), node.get("type")
        if joint_type not in JOINT_TYPES:
            issues.append({"kind": "unknown_joint_type", "joint": name, "type": joint_type})
        refs = {}
        for role in ("parent", "child"):
            targets = node.findall(role)
            link = targets[0].get("link") if len(targets) == 1 else None
            if link not in dependencies:
                issues.append({"kind": f"invalid_{role}_link", "joint": name, "link": link})
            refs[role] = link
        parent, child = refs["parent"], refs["child"]
        joints.append({"name": name, "type": joint_type, **refs})
        if parent in dependencies and child in dependencies:
            dependencies[child].add(parent)
            owners[child].append(name)
    for child, joint_owners in owners.items():
        if len(joint_owners) > 1:
            issues.append({"kind": "multiple_parent_joints", "link": child, "joints": joint_owners})
    roots = sorted(name for name, parents in dependencies.items() if not parents)
    if len(roots) != 1:
        issues.append({"kind": "root_count", "count": len(roots)})
    try:
        tuple(TopologicalSorter(dependencies).static_order())
    except CycleError as exc:
        issues.append({"kind": "kinematic_cycle", "links": exc.args[1]})
    return {"format": "urdf", "coverage": "declared_topology", "source": identity, "robot": robot_name,
            "links": sorted(dependencies), "joints": joints, "root_links": roots,
            "issues": issues, "assessment": "invalid" if issues else "tree"}


def register(commands):
    base = commands.add_parser("artifact", help="inspect saved ROS bag storage and URDF files offline")
    kinds = base.add_subparsers(dest="artifact_kind", required=True)
    bag = kinds.add_parser("rosbag", help="summarize rosbag2 indexed timestamps, topics and declared metadata")
    bag.add_argument("file", type=Path)
    bag.add_argument("--metadata-only", action="store_true", help="read metadata without opening shards")
    robot = kinds.add_parser("urdf", help="inspect declared link and joint topology in expanded URDF")
    robot.add_argument("file", type=Path)


def dispatch(args):
    if args.artifact_kind == "rosbag":
        return rosbag(args.file, args.metadata_only), 0
    return urdf(args.file), 0
