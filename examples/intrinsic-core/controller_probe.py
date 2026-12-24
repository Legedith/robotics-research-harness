"""Read-only ICON capability check for the pinned lab's arm and ft_sensor."""

import json
import math
import time


def assess(slots, features, candidates):
    # ListCompatibleParts reports a union across slots, not valid assignments.
    missing = {
        key: sorted(set(required) - set(features.get(key, ())))
        for key, required in slots.items()
    }
    return {
        "missing_features": missing,
        "candidate_parts": sorted(candidates),
        "interfaces_match": bool(slots)
        and not any(missing.values())
        and set(slots) <= set(features) & set(candidates),
    }


def main():
    import grpc

    api, service = grpc.protos_and_services("intrinsic/icon/proto/v1/service.proto")
    icon = service.IconApiStub(grpc.insecure_channel("127.0.0.1:24854"))
    parts = icon.GetConfig(api.GetConfigRequest(), timeout=3).part_configs
    features = {p.name: list(p.feature_interfaces) for p in parts}
    actions = icon.ListActionSignatures(api.ListActionSignaturesRequest(), timeout=3)
    reports = {}
    for action in actions.action_signatures:
        name = action.action_type_name
        if name not in {
            "intrinsic.cartesian_impedance_action",
            "intrinsic.cartesian_admittance_action",
            "intrinsic.force_primitive",
            "intrinsic.tare_force_torque_sensor",
        }:
            continue
        request = api.ListCompatiblePartsRequest(action_type_names=[name])
        candidates = icon.ListCompatibleParts(request, timeout=3).parts
        slots = {
            key: slot.required_feature_interfaces
            for key, slot in action.part_slot_infos.items()
        }
        report = assess(slots, features, candidates)
        for key, missing in report["missing_features"].items():
            field = action.part_slot_infos[key].DESCRIPTOR.fields_by_name[
                "required_feature_interfaces"
            ]
            report["missing_features"][key] = [
                field.enum_type.values_by_number[i].name for i in missing
            ]
        reports[name] = report

    stamps = []
    for _ in range(3):
        status = icon.GetStatus(api.GetStatusRequest(), timeout=3).part_status
        ft = status["ft_sensor"]
        wrench = ft.wrench_at_ft
        if not ft.HasField("wrench_at_ft") or not all(
            math.isfinite(getattr(wrench, axis))
            for axis in ("x", "y", "z", "rx", "ry", "rz")
        ):
            raise SystemExit("Missing or invalid wrench")
        stamps.append([status["arm"].timestamp_ns, ft.timestamp_ns])
        time.sleep(0.2)
    fresh = all(0 < a < b < c for a, b, c in zip(*stamps))
    print(
        json.dumps(
            {
                "actions": reports,
                "arm_ft_ns": stamps,
                "advancing": fresh,
                "motion_authorized": False,
            }
        )
    )
    return (
        0
        if fresh
        and any(
            r["interfaces_match"] and "arm" in r["missing_features"]
            for r in reports.values()
        )
        else 1
    )


if __name__ == "__main__":
    raise SystemExit(main())
