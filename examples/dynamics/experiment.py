"""Compare flywheel fault hypotheses against frozen encoder traces using MuJoCo."""

import json
import math
from pathlib import Path
import sys
from xml.etree import ElementTree

try:
    import mujoco
except ImportError as exc:
    raise SystemExit(
        f"MuJoCo is unavailable in {sys.executable}: {exc}\n"
        "Install the optional dependency with uv pip install --python <harness-python> "
        "'mujoco==3.3.7', then invoke the harness with that Python."
    ) from None


HERE = Path(__file__).resolve().parent
NOMINAL = "nominal"
DAMPING = "extra_damping"
TORQUE = "reduced_torque"


def predict(model_xml, parameters, route, sample_period):
    damping, torque_scale = parameters
    model_spec = ElementTree.fromstring(model_xml)
    model_spec.find(".//joint[@name='shaft']").set("damping", str(damping))
    model_spec.find(".//motor[@name='drive']").set("gear", str(torque_scale))
    model = mujoco.MjModel.from_xml_string(ElementTree.tostring(model_spec, encoding="unicode"))
    steps = round(sample_period / model.opt.timestep)
    if steps < 1 or not math.isclose(steps * model.opt.timestep, sample_period):
        raise ValueError("encoder sample period must be a multiple of the simulator timestep")
    data = mujoco.MjData(model)
    shaft = data.joint("shaft")
    drive = data.actuator("drive")
    shaft.qpos[0] = route["initial_angle_rad"]
    shaft.qvel[0] = route["initial_speed_rad_s"]
    angles = []
    for segment in route["segments"]:
        drive.ctrl[0] = segment["torque_command_nm"]
        for _ in range(segment["intervals"]):
            mujoco.mj_step(model, data, nstep=steps)
            angles.append(float(shaft.qpos[0]))
    if not math.isclose(float(data.time), len(angles) * sample_period):
        raise ValueError("simulator lost synchronization with the encoder sample times")
    return angles


def squared_errors(reference, predicted):
    return [
        (observed - simulated) ** 2
        for observed, simulated in zip(reference, predicted, strict=True)
    ]


def rmse(errors):
    return math.sqrt(math.fsum(errors) / len(errors))


def diagnose(holdout_rmse, acceptable, required_margin):
    if holdout_rmse[NOMINAL] <= acceptable:
        return NOMINAL
    best, second, _ = sorted(holdout_rmse, key=holdout_rmse.get)
    if holdout_rmse[best] <= acceptable and holdout_rmse[second] - holdout_rmse[best] >= required_margin:
        return best
    return "ambiguous"


def score_case(recordings, protocol, model_xml, nominal, trained_predictions):
    calibration = protocol["calibration"]
    stationary = protocol["stationary_control"]
    holdouts = protocol["holdouts"]
    sample_period = protocol["sample_period_s"]
    encoder_step = protocol["encoder_step_rad"]
    routes = protocol["routes"]
    readings = {name: [count * encoder_step for count in counts] for name, counts in recordings.items()}
    fits = {}
    for hypothesis, candidates in trained_predictions.items():
        scores = {
            parameters: rmse(squared_errors(readings[calibration], angles))
            for parameters, angles in candidates.items()
        }
        fits[hypothesis] = min(scores, key=scores.get)

    trials = {}
    holdout_errors = {hypothesis: [] for hypothesis in fits}
    for name in (calibration, *holdouts, stationary):
        predictions = {}
        errors = {}
        for hypothesis, parameters in fits.items():
            if name == calibration:
                predictions[hypothesis] = trained_predictions[hypothesis][parameters]
            else:
                predictions[hypothesis] = predict(model_xml, parameters, routes[name], sample_period)
            errors[hypothesis] = squared_errors(readings[name], predictions[hypothesis])
            if name in holdouts:
                holdout_errors[hypothesis].extend(errors[hypothesis])
        trials[name] = {
            "time_s": [round(step * sample_period, 12) for step in range(1, len(readings[name]) + 1)],
            "encoder_rad": readings[name],
            "predicted_rad": predictions,
            "rmse_rad": {hypothesis: rmse(values) for hypothesis, values in errors.items()},
        }

    holdout_rmse = {hypothesis: rmse(values) for hypothesis, values in holdout_errors.items()}
    return {
        "diagnosis": diagnose(holdout_rmse, protocol["acceptable_rmse_rad"], protocol["decision_margin_rad"]),
        "parameters": {
            hypothesis: {"damping_nm_s_per_rad": damping, "torque_scale": scale / nominal[1]}
            for hypothesis, (damping, scale) in fits.items()
        },
        "holdout_rmse_rad": holdout_rmse,
        "trials": trials,
    }


def main():
    protocol = json.loads((HERE / "protocol.json").read_text(encoding="utf-8"))
    recordings = json.loads((HERE / "encoder-traces.json").read_text(encoding="utf-8"))
    model_xml = (HERE / "flywheel.xml").read_text(encoding="utf-8")
    model = mujoco.MjModel.from_xml_string(model_xml)
    shaft_dof = model.joint("shaft").dofadr[0]
    nominal = (float(model.dof_damping[shaft_dof]), float(model.actuator("drive").gear[0]))
    grids = {
        NOMINAL: [nominal],
        DAMPING: [(damping, nominal[1]) for damping in protocol["damping_grid_nm_s_per_rad"]],
        TORQUE: [(nominal[0], nominal[1] * factor) for factor in protocol["torque_scale_grid"]],
    }
    calibration = protocol["calibration"]
    calibration_route = protocol["routes"][calibration]
    sample_period = protocol["sample_period_s"]
    trained_predictions = {
        hypothesis: {
            candidate: predict(model_xml, candidate, calibration_route, sample_period)
            for candidate in candidates
        }
        for hypothesis, candidates in grids.items()
    }
    results = {
        name: score_case(traces, protocol, model_xml, nominal, trained_predictions)
        for name, traces in recordings.items()
    }
    expected = protocol["expected_diagnoses"]
    drag_case = next(results[name] for name, diagnosis in expected.items() if diagnosis == DAMPING)
    drag_calibration = drag_case["trials"][calibration]["rmse_rad"]
    drag_coast = drag_case["trials"]["coast"]["rmse_rad"]
    acceptable = protocol["acceptable_rmse_rad"]
    margin = protocol["decision_margin_rad"]
    checks = {
        "diagnoses_match_injected_cases": {name: case["diagnosis"] for name, case in results.items()} == expected,
        "both_fault_fits_reduce_driven_error": (
            max(drag_calibration[DAMPING], drag_calibration[TORQUE]) < drag_calibration[NOMINAL]
        ),
        "coast_down_distinguishes_extra_damping": (
            drag_coast[DAMPING] <= acceptable and drag_coast[TORQUE] - drag_coast[DAMPING] >= margin
        ),
        "motor_scale_does_not_affect_coast_down": all(
            case["trials"]["coast"]["predicted_rad"][NOMINAL] == case["trials"]["coast"]["predicted_rad"][TORQUE]
            for case in results.values()
        ),
        "stationary_control_cannot_distinguish_models": all(
            max(case["trials"][protocol["stationary_control"]]["rmse_rad"].values()) <= acceptable
            for case in results.values()
        ),
    }
    result = {
        "metrics": {
            "failed_checks": sum(not passed for passed in checks.values()),
            "drag_coast_nominal_rmse_rad": drag_coast[NOMINAL],
            "drag_coast_extra_damping_rmse_rad": drag_coast[DAMPING],
            "drag_coast_reduced_torque_rmse_rad": drag_coast[TORQUE],
        },
        "observations": {
            "mujoco_python_version": mujoco.__version__,
            "mujoco_runtime_version": mujoco.mj_versionString(),
            "simulation_timestep_s": float(model.opt.timestep),
            "encoder_step_rad": protocol["encoder_step_rad"],
            "acceptance_limits": {"acceptable_rmse_rad": acceptable, "decision_margin_rad": margin},
            "calibration": calibration,
            "holdouts": protocol["holdouts"],
            "routes": protocol["routes"],
            "cases": results,
            "checks": checks,
        },
    }
    Path("result.json").write_text(json.dumps(result, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
    diagnoses = ", ".join(f"{name}={case['diagnosis']}" for name, case in results.items())
    print(f"MuJoCo {mujoco.mj_versionString()} simulated flywheel diagnoses: {diagnoses}")
    for name, passed in checks.items():
        if not passed:
            print(f"Check failed: {name}", file=sys.stderr)


if __name__ == "__main__":
    main()
