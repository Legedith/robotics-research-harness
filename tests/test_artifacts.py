"""Inspect independently written URDF and rosbag2 storage fixtures."""

from contextlib import closing
import hashlib
from importlib.util import find_spec
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from textwrap import dedent
import unittest


ROOT = Path(__file__).resolve().parents[1]
CLI = [sys.executable, "-B", "-m", "robotics_harness"]


class ArtifactsTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def command(self, *arguments, code=0, no_site=False):
        executable = [CLI[0], "-S", *CLI[1:]] if no_site else CLI
        process = subprocess.run([*executable, "artifact", *map(str, arguments)], cwd=ROOT,
                                 capture_output=True, text=True, check=False, timeout=10)
        self.assertEqual(process.returncode, code, process.stderr or process.stdout)
        return json.loads(process.stdout) if code == 0 else process.stderr

    def database(self, name, rows):
        path = self.root / name
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.executescript("""
                CREATE TABLE topics (id INTEGER PRIMARY KEY, name TEXT NOT NULL, type TEXT NOT NULL,
                                     serialization_format TEXT NOT NULL, offered_qos_profiles TEXT NOT NULL);
                CREATE TABLE messages (id INTEGER PRIMARY KEY, topic_id INTEGER NOT NULL,
                                       timestamp INTEGER NOT NULL, data BLOB NOT NULL);
                INSERT INTO topics VALUES (5, '/tf', 'tf2_msgs/msg/TFMessage', 'cdr', '');
                INSERT INTO topics VALUES (6, '/clock', 'rosgraph_msgs/msg/Clock', 'cdr', '');
            """)
            connection.executemany("INSERT INTO messages(topic_id, timestamp, data) VALUES (?, ?, ?)",
                                   [(*row, b"opaque bytes") for row in rows])
        return path

    def write(self, name, value):
        path = self.root / name
        path.write_text(dedent(value).lstrip(), encoding="utf-8")
        return path

    def metadata(self, *, storage="sqlite3", files="[part0.db3, part1.db3]", count=3):
        return self.write("metadata.yaml", f"""
            rosbag2_bagfile_information:
              version: 8
              storage_identifier: {storage}
              duration:
                nanoseconds: 80
              starting_time:
                nanoseconds_since_epoch: 100
              message_count: {count}
              topics_with_message_count:
                - topic_metadata:
                    name: /tf
                    type: tf2_msgs/msg/TFMessage
                    serialization_format: cdr
                  message_count: 3
                - topic_metadata:
                    name: /clock
                    type: rosgraph_msgs/msg/Clock
                    serialization_format: cdr
                  message_count: 0
              compression_mode: ''
              relative_file_paths: {files}
            """)

    def test_sqlite_storage_index_and_file_identity_without_ros_or_yaml(self):
        bag = self.database("portable #1.db3", [(5, 140), (5, 100)])
        content = bag.read_bytes()
        result = self.command("rosbag", bag, no_site=True)
        self.assertEqual(result["coverage"], "sqlite_index")
        self.assertEqual(result["timestamp_scope"], "storage_index_nanoseconds")
        self.assertIsNone(result["declared"])
        counts = {topic["name"]: topic["message_count"] for topic in result["observed"]["topics"]}
        self.assertEqual(counts, {"/tf": 2, "/clock": 0})
        self.assertEqual((result["observed"]["first_timestamp_ns"], result["observed"]["last_timestamp_ns"]), (100, 140))
        self.assertEqual(result["shards"][0]["source"], {"sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content)})
        self.assertEqual(bag.read_bytes(), content)
        self.assertEqual(list(self.root.iterdir()), [bag])

    def test_bag_symlink_is_rejected(self):
        bag = self.database("original.db3", [(5, 100)])
        alias = self.root / "alias.db3"
        alias.symlink_to(bag)
        self.assertIn("contains a symlink", self.command("rosbag", alias, code=2))
        directory = self.root / "linked-directory"
        directory.symlink_to(self.root, target_is_directory=True)
        self.assertIn("contains a symlink", self.command("rosbag", directory / bag.name, code=2))

    def test_missing_yaml_dependency_reports_direct_database_path(self):
        message = self.command("rosbag", self.metadata(), code=2, no_site=True)
        self.assertIn("optional 'rosbag' extra", message)
        self.assertIn(".db3 directly", message)

    def test_sqlite_rejects_unfinalized_storage_and_unknown_topic(self):
        bag = self.database("unfinalized.db3", [(9, 120)])
        wal = bag.with_name(bag.name + "-wal")
        wal.write_bytes(b"active fixture")
        self.assertIn("finalize", self.command("rosbag", bag, code=2))
        wal.unlink()
        self.assertIn("unknown topic ID", self.command("rosbag", bag, code=2))

    @unittest.skipUnless(find_spec("yaml"), "optional rosbag metadata dependency is absent")
    def test_split_sqlite_reconciles_declared_counts_with_observed_shards(self):
        self.database("part0.db3", [(5, 100), (5, 120)])
        self.database("part1.db3", [(5, 180)])
        manifest = self.metadata()
        valid = self.command("rosbag", self.root)
        self.assertEqual(valid["differences"], [])
        self.assertEqual(valid["observed"]["duration_ns"], 80)
        self.assertEqual([part["message_count"] for part in valid["shards"]], [2, 1])
        manifest = self.metadata(count=9)
        altered = self.command("rosbag", manifest)
        self.assertEqual(altered["differences"], [{"field": "message_count", "declared": 9, "observed": 3}])
        self.assertEqual(self.command("rosbag", manifest, "--metadata-only")["coverage"], "metadata_only")

    @unittest.skipUnless(find_spec("yaml"), "optional rosbag metadata dependency is absent")
    def test_mcap_metadata_only_and_bad_relative_paths(self):
        manifest = self.metadata(storage="mcap", files="[unopened.mcap]")
        result = self.command("rosbag", manifest)
        self.assertEqual((result["coverage"], result["declared"]["message_count"]), ("metadata_only", 3))
        self.assertNotIn("observed", result)
        manifest = self.metadata(files="[../outside.db3]")
        self.assertIn("invalid relative storage path", self.command("rosbag", manifest, code=2))

    def test_urdf_reports_tree_and_identifies_multiple_parents_and_cycle(self):
        model = self.write("arm.urdf", """
            <robot name="arm">
              <link name="base"/><link name="wrist"/><link name="tool"/>
              <joint name="rotation" type="continuous"><parent link="base"/><child link="wrist"/></joint>
              <joint name="mount" type="fixed"><parent link="wrist"/><child link="tool"/></joint>
            </robot>
            """)
        result = self.command("urdf", model)
        self.assertEqual((result["assessment"], result["root_links"]), ("tree", ["base"]))
        model = self.write("bad.urdf", """
            <robot name="bad">
              <link name="base"/><link name="wrist"/><link name="tool"/>
              <joint name="fwd" type="fixed"><parent link="wrist"/><child link="tool"/></joint>
              <joint name="back" type="fixed"><parent link="tool"/><child link="wrist"/></joint>
              <joint name="second" type="fixed"><parent link="base"/><child link="wrist"/></joint>
              <joint name="orphan" type="fixed"><parent link="base"/><child link="missing"/></joint>
            </robot>
            """)
        result = self.command("urdf", model)
        self.assertEqual(result["assessment"], "invalid")
        self.assertEqual({issue["kind"] for issue in result["issues"]},
                         {"kinematic_cycle", "invalid_child_link", "multiple_parent_joints"})

    def test_urdf_refuses_to_expand_xacro_or_xml_entities(self):
        xacro = self.write("model.xacro", """
            <robot name="x" xmlns:xacro="http://www.ros.org/wiki/xacro"><xacro:link/></robot>
            """)
        self.assertIn("expanded URDF", self.command("urdf", xacro, code=2))
        external = self.write("external.urdf", '<!DOCTYPE robot SYSTEM "file:///nonexistent"><robot name="x"/>')
        self.assertIn("document type declarations", self.command("urdf", external, code=2))
