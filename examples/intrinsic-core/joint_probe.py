"""OMTS minimal_sim only. Baseline-only unless --exercise is explicitly supplied."""

import argparse
import json
import math
import time

from intrinsic.icon.python import icon_api
from intrinsic.util.grpc import connection
from intrinsic.solutions import behavior_tree as bt
from intrinsic.solutions import deployments
from intrinsic.world.proto import object_world_service_pb2_grpc
from intrinsic.world.python.object_world_client import ObjectWorldClient
from intrinsic.world.python.object_world_resources import JointConfiguration


EXCURSION_RAD = 0.08


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--exercise", action="store_true")
    mode.add_argument("--inventory", action="store_true")
    args = parser.parse_args()
    solution = deployments.connect(address="localhost:17080")
    if solution.simulator is None:
        raise RuntimeError("Core did not report simulation")
    if args.inventory:
        contracts = {}
        for name, skill in solution.skills.get_skill_ids_and_classes():
            info = skill.skill_info
            contracts[name] = {
                "parameter_type": info.parameter_message_full_name,
                "slots": sorted(info.resource_selectors),
            }
        print(json.dumps({"contracts": contracts, "sdk_reports_simulation": True}))
        return
    icon = icon_api.Client.connect_with_params(connection.ConnectionParams("localhost:17080", "icon"))
    sim = ObjectWorldClient("sim_world", object_world_service_pb2_grpc.ObjectWorldServiceStub(
        solution.grpc_channel))

    def check_scene():
        for world in (solution.world, sim):
            if sorted(world.list_object_names()) != ["root", "ur_module"]:
                raise RuntimeError("Expected an empty UR5e lab in both worlds")

    check_scene()
    last_stamp = None

    def sample(phase):
        nonlocal last_stamp
        arm = solution.world.get_kinematic_object("ur_module")
        q = list(arm.joint_positions)
        state = icon.get_status().part_status["arm"]
        sensed = [joint.position_sensed for joint in state.joint_states
                  if joint.HasField("position_sensed")]
        if len(q) != 6 or len(sensed) != 6 or not all(math.isfinite(x) for x in q + sensed):
            raise RuntimeError("Expected six finite joint positions")
        if last_stamp is not None and state.timestamp_ns <= last_stamp:
            raise RuntimeError("Stale ICON sample")
        last_stamp = state.timestamp_ns
        print(json.dumps({"phase": phase, "monotonic_ns": time.monotonic_ns(),
                          "icon_ns": last_stamp, "world_rad": q, "measured_rad": sensed}), flush=True)
        if math.dist(sensed, q) > 0.01:
            raise RuntimeError("ICON and world disagree")
        return sensed

    home = sample("baseline")
    time.sleep(0.4)
    if math.dist(home, sample("baseline")) > 0.002:
        raise RuntimeError("Unstable initial pose")
    if not args.exercise:
        return
    # Only the commissioned empty lab and its reference configuration.
    if not .025 <= EXCURSION_RAD <= .08 or math.dist(
            home, [-1.45, -1.18, -2.15, -1.35, 1.57, -.5]) > .02:
        raise RuntimeError("Unexpected wrist request or starting configuration")
    turn = home.copy()
    turn[-1] += -EXCURSION_RAD if home[-1] > 0 else EXCURSION_RAD
    move = solution.skills.ai.intrinsic.move_robot
    segment = move.intrinsic_proto.skills.MotionSegment
    for phase, target in (("turn", turn), ("return", home)):
        check_scene()
        action = move(motion_segments=[segment(joint_position=JointConfiguration(target),
                      motion_type=segment.MotionType.JOINT)],
                      arm_part=solution.world.ur_module)
        solution.executive.run(bt.Task(action=action, name=phase), silence_outputs=True)
        for _ in range(3):
            time.sleep(0.25)
            measured = sample(phase)
        if math.dist(measured, target) > 0.01:
            raise RuntimeError("Observed pose differs from commanded pose")


if __name__ == "__main__":
    main()
