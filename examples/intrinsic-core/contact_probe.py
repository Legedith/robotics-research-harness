"""Two gravity-only controls for an isolated Core Gazebo lab. No robot commands."""

import argparse
from contextlib import contextmanager
import json
import math
import re
import select
import subprocess
import time
from types import SimpleNamespace

CASES = {"aligned": (0.6, 0, 0.42), "offset": (-0.6, 0.04, 0.45)}


def check(positions):
    for case, (y, dx, z) in CASES.items():
        for name, expected in [
            ("socket_" + case, (1.8, y, 0.4)),
            ("pin_" + case, (1.8 + dx, y, z)),
        ]:
            if (
                name not in positions
                or not math.dist(positions[name], expected) <= 0.001
            ):
                return False
    return True


def create(m, spawn, name, y, offset=None):
    r = m.SpawnObjectRequest(name=name)
    r.parent_t_object.orientation.w = 1
    pos = r.parent_t_object.position
    pos.x, pos.y, pos.z = 1.8 + (offset or 0), y, 0.4 if offset is None else 0.49
    scene = r.scene_object
    scene.name = name
    scene.simulation_spec.is_static = offset is None
    e = scene.entities.add(name="body")
    e.parent_t_this.orientation.w = 1

    def box(x, y, z, a, b, c):
        gs = e.link.geometry_component.named_geometries["Intrinsic_Collision"]
        geo = gs.named_geometries["shape" + str(len(gs.named_geometries))]
        geo.ref_t_shape.trs.SetInParent()
        shape = geo.geometry.inline_geometry_data.exact_geometry.primitive_set.primitives.add()
        shape.ref_t_shape.trs.SetInParent()
        # Keep primitive transforms identity: Gazebo otherwise falls back to meshes.
        t = geo.ref_t_shape.trs.translation
        t.x, t.y, t.z = x, y, z
        size = shape.shape.box.size
        size.x, size.y, size.z = a, b, c

    if offset is None:
        box(0, 0, -0.005, 0.14, 0.14, 0.01)
        for sign in (-1, 1):
            box(sign * 0.043, 0, 0.015, 0.054, 0.14, 0.03)
            box(0, sign * 0.043, 0.015, 0.032, 0.054, 0.03)
    else:
        box(0, 0, 0, 0.02, 0.02, 0.04)
        ph = e.link.physics_component
        ph.mass_kg = 0.06
        ph.this_t_center_of_mass.orientation.w = 1
        ph.inertia.rows = ph.inertia.cols = 3
        ph.inertia.values.extend([1e-5, 0, 0, 0, 1e-5, 0, 0, 0, 4e-6])
    spawn.SpawnObject(r, timeout=5)


@contextmanager
def spawner(context):
    """Forward only the pinned lab's internal Gazebo spawner for this trial."""
    import grpc
    from google.protobuf import descriptor_pb2, descriptor_pool, message_factory
    from intrinsic.math.proto import pose_pb2
    from intrinsic.scene.proto.v1 import scene_object_pb2

    # The Bazel SDK runfiles have the nested types, but no spawner client.
    # Project only the three fields used from gazebo/proto/spawner_service.proto.
    desc = descriptor_pb2.FileDescriptorProto(name="lab_spawn.proto", package="lab", syntax="proto3")
    request = desc.message_type.add(name="Request")
    for name, number, cls in (("parent_t_object", 2, pose_pb2.Pose),
                              ("scene_object", 3, scene_object_pb2.SceneObject)):
        desc.dependency.append(cls.DESCRIPTOR.file.name)
        request.field.add(name=name, number=number, type=11, type_name="." + cls.DESCRIPTOR.full_name)
    request.field.add(name="name", number=5, type=9)
    descriptor = descriptor_pool.Default().Add(desc).message_types_by_name["Request"]
    messages = SimpleNamespace(SpawnObjectRequest=message_factory.GetMessageClass(descriptor))
    kube = ["kubectl", "--context", context, "-n", "app-resources"]
    pod = "rs-gazebo-simulator-0"
    logs = subprocess.check_output([*kube, "logs", pod, "--limit-bytes=4194304"],
                                   text=True, timeout=15)
    if "Starting spawner service on: 0.0.0.0:12395" not in logs:
        raise RuntimeError("Cannot confirm the pinned spawner endpoint")
    command = [*kube, "port-forward", "--address=127.0.0.1", "pod/" + pod, ":12395"]
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as child:
        try:
            if not select.select([child.stdout], [], [], 15)[0]:
                raise RuntimeError("Timed out starting Gazebo forward")
            match = re.fullmatch(r"Forwarding from 127\.0\.0\.1:(\d+) -> 12395", child.stdout.readline().strip())
            if not match or child.poll() is not None:
                raise RuntimeError("Unexpected Gazebo forward")
            with grpc.insecure_channel("127.0.0.1:" + match[1]) as channel:
                call = channel.unary_unary("/xfa.simulation.SpawnerService/SpawnObject",
                                           request_serializer=lambda msg: msg.SerializeToString())
                yield messages, SimpleNamespace(SpawnObject=call)
        finally:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()


def sdk_fixture(context):
    from intrinsic.solutions import deployments
    from intrinsic.world.proto import object_world_service_pb2_grpc as rpc
    from intrinsic.world.python.object_world_client import ObjectWorldClient

    solution = deployments.connect(address="localhost:17080")
    if solution.simulator is None:
        raise RuntimeError("No SDK simulation handle")
    sim = ObjectWorldClient("sim_world", rpc.ObjectWorldServiceStub(solution.grpc_channel))
    empty = {"root", "ur_module"}
    if set(sim.list_object_names()) != empty or set(solution.world.list_object_names()) != empty:
        raise RuntimeError("Expected both worlds to be empty except for the UR5e")
    names = [kind + case for case in CASES for kind in ("socket_", "pin_")]
    with spawner(context) as (messages, service):
        for case, (y, dx, _) in CASES.items():
            create(messages, service, "socket_" + case, y)
            create(messages, service, "pin_" + case, y, dx)
    time.sleep(1)
    samples = []
    for _ in range(3):
        time.sleep(.25)
        samples.append({name: list(sim.get_object(name).parent_t_this.translation) for name in names})
    if set(sim.list_object_names()) != empty.union(names) or set(solution.world.list_object_names()) != empty:
        raise RuntimeError("Unexpected objects; refusing to reset")
    solution.simulator.reset()
    if set(sim.list_object_names()) != empty:
        raise RuntimeError("Unconfirmed fixture cleanup")
    print(json.dumps({"positions_m": samples, "geometry_matched": all(map(check, samples)),
                      "cleanup": True, "insertion": "unverified"}))
    return 0


def main():
    import grpc

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spawn-in-disposable-sim", action="store_true")
    parser.add_argument("--sdk-fixture", metavar="DEDICATED_CONTEXT")
    args = parser.parse_args()
    if args.sdk_fixture:
        return sdk_fixture(args.sdk_fixture)
    w, s = grpc.protos_and_services("intrinsic/world/proto/object_world_service.proto")
    client = s.ObjectWorldServiceStub(grpc.insecure_channel("127.0.0.1:24851"))

    def read():
        result = {}
        for obj in client.ListObjects(
            w.ListObjectsRequest(world_id="sim_world", view="FULL"), timeout=3
        ).objects:
            pos = obj.object_component.parent_t_this.position
            result[obj.name] = [pos.x, pos.y, pos.z]
        return result

    if args.spawn_in_disposable_sim:
        if set(read()) != {"root", "ur_module"}:
            raise SystemExit("Expected a clean lab_world_sim; refusing to spawn.")
        m, svc = grpc.protos_and_services(
            "intrinsic/simulation/gazebo/proto/spawner_service.proto"
        )
        spawn = svc.SpawnerServiceStub(grpc.insecure_channel("127.0.0.1:24852"))
        for case, (y, dx, _) in CASES.items():
            create(m, spawn, "socket_" + case, y)
            create(m, spawn, "pin_" + case, y, dx)
        time.sleep(1)
    samples = []
    for _ in range(3):
        time.sleep(0.25)
        samples.append(
            {k: v for k, v in read().items() if k.startswith(("pin_", "socket_"))}
        )
    matched = all(map(check, samples))
    print(
        json.dumps(
            {
                "positions_m": samples,
                "geometry_matched": matched,
                "insertion": "unverified",
            }
        )
    )
    return 0 if matched else 1


if __name__ == "__main__":
    raise SystemExit(main())
