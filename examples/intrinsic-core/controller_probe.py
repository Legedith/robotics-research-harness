"""Read-only ICON capability check for the pinned lab's arm and ft_sensor."""

import json
import math
import sys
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
    if sys.argv[1:] == ["--sdk"]:
        from intrinsic.icon.python import icon_api
        from intrinsic.util.grpc import connection

        icon = icon_api.Client.connect_with_params(connection.ConnectionParams("localhost:17080", "icon"))
        return collect(icon.get_config().part_configs, icon.list_action_signatures(),
                       icon.list_compatible_parts, icon.get_status)

    import grpc
    api, service = grpc.protos_and_services("intrinsic/icon/proto/v1/service.proto")
    icon = service.IconApiStub(grpc.insecure_channel("127.0.0.1:24854"))
    return collect(icon.GetConfig(api.GetConfigRequest(), timeout=3).part_configs,
                   icon.ListActionSignatures(api.ListActionSignaturesRequest(), timeout=3).action_signatures,
                   lambda names: icon.ListCompatibleParts(
                       api.ListCompatiblePartsRequest(action_type_names=names), timeout=3).parts,
                   lambda: icon.GetStatus(api.GetStatusRequest(), timeout=3))


def collect(parts, actions, compatible_parts, get_status):
    features = {p.name: list(p.feature_interfaces) for p in parts}
    reports = {}
    for action in actions:
        name = action.action_type_name
        if name not in {
            "intrinsic.cartesian_impedance_action",
            "intrinsic.cartesian_admittance_action",
            "intrinsic.force_primitive",
            "intrinsic.tare_force_torque_sensor",
        }:
            continue
        candidates = compatible_parts([name])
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
        status = get_status().part_status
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
    if sys.argv[1:] == ["--sdk"]:
        return 0 if fresh else 1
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
