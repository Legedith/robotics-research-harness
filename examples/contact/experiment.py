"""Offline frame registration and independent contact-event replay."""

import json
import math
import random
from pathlib import Path


def mean_point(points):
    return tuple(sum(axis) / len(axis) for axis in zip(*points, strict=True))


def offset(point, displacement):
    return tuple(a + b for a, b in zip(point, displacement, strict=True))


def difference(first, second):
    return tuple(a - b for a, b in zip(first, second, strict=True))


def rotate(point, angle):
    x, y = point
    return (
        math.cos(angle) * x - math.sin(angle) * y,
        math.sin(angle) * x + math.cos(angle) * y,
    )


def root_mean_square(errors):
    return math.sqrt(sum(error**2 for error in errors) / len(errors))


def observe(point, rng):
    camera_position = (0.12, -0.08)
    camera_angle = 0.24
    camera_point = rotate(difference(point, camera_position), -camera_angle)
    noise = tuple(rng.gauss(0, 0.004) for _ in range(2))
    return offset(camera_point, noise)


def fit_registration(camera_points, fixture_points):
    # An oriented fiducial baseline identifies the planar rotation.
    camera_baseline = difference(camera_points[1], camera_points[0])
    fixture_baseline = difference(fixture_points[1], fixture_points[0])
    angle = math.atan2(fixture_baseline[1], fixture_baseline[0]) - math.atan2(
        camera_baseline[1], camera_baseline[0]
    )
    rotated_points = [rotate(point, angle) for point in camera_points]
    translation = difference(mean_point(fixture_points), mean_point(rotated_points))
    return angle, translation


def evaluate_frames():
    calibration_rng = random.Random(213)
    fiducials = [(-0.11, 0.04), (0.19, 0.07), (0.02, 0.18)]
    fiducial_obs = [
        mean_point([observe(point, calibration_rng) for _ in range(32)])
        for point in fiducials
    ]
    angle, translation = fit_registration(fiducial_obs, fiducials)

    def register(observation):
        return offset(rotate(observation, angle), translation)

    heldout_fiducial = (0.09, -0.13)
    heldout_observation = mean_point(
        [observe(heldout_fiducial, calibration_rng) for _ in range(32)]
    )
    fiducial_error = math.dist(register(heldout_observation), heldout_fiducial)
    inverse_rotation = offset(rotate(heldout_observation, -angle), translation)
    wrong_rotation_error = math.dist(inverse_rotation, heldout_fiducial)

    baseline_names = ("eight_views", "sixty_four_views", "nominal_prior", "registered")
    errors = {name: [] for name in baseline_names}
    nominal_prior = (0.027, 0.119)
    for seed in (61, 62, 63, 64, 65, 66):
        rng = random.Random(seed)
        target = (rng.uniform(0.023, 0.044), rng.uniform(0.143, 0.177))
        views = [observe(target, rng) for _ in range(64)]
        many_views = mean_point(views)
        comparisons = {
            "eight_views": mean_point(views[:8]),
            "sixty_four_views": many_views,
            # This baseline also treats camera coordinates as fixture coordinates.
            "nominal_prior": mean_point([many_views, nominal_prior]),
            "registered": register(many_views),
        }
        for name, estimate in comparisons.items():
            errors[name].append(math.dist(estimate, target))

    return fiducial_error, wrong_rotation_error, errors


def verify_contact(events, trial):
    matching = [
        event
        for event in events
        if event["source"] == "synthetic-contact-observer"
        and event["run"] == trial["run"]
        and event["artifact"] == trial["artifact"]
        and trial["start"] <= event["time"] <= trial["end"]
    ]
    if not matching:
        return "no_matching_observer_event"
    if len(matching) != 1:
        return "ambiguous_observer_events"
    if matching[0]["target"] != trial["target"]:
        return "wrong_target"
    return "verified"


def evaluate_events():
    trial = {
        "run": "replay-03",
        "artifact": "controller-A",
        "target": "fixture-slot-A",
        "start": 1.0,
        "end": 3.0,
    }
    matching_event = {
        "source": "synthetic-contact-observer",
        "run": trial["run"],
        "artifact": trial["artifact"],
        "target": trial["target"],
        "time": 2.5,
    }
    cases = [
        ("matching_observation", [matching_event], "verified"),
        ("completion_without_event", [], "no_matching_observer_event"),
        ("wrong_target", [{**matching_event, "target": "fixture-slot-B"}], "wrong_target"),
        ("stale_run", [{**matching_event, "run": "replay-02"}], "no_matching_observer_event"),
        ("wrong_artifact", [{**matching_event, "artifact": "controller-B"}], "no_matching_observer_event"),
        ("controller_report", [{**matching_event, "source": "controller"}], "no_matching_observer_event"),
        ("outside_run_window", [{**matching_event, "time": 0.5}], "no_matching_observer_event"),
        ("ambiguous_events", [matching_event, matching_event.copy()], "ambiguous_observer_events"),
    ]
    return [
        {
            "case": name,
            "controller_completed": True,
            "event_count": len(events),
            "expected_verification": expected,
            "verification": verify_contact(events, trial),
        }
        for name, events, expected in cases
    ]


def main():
    fiducial_error, wrong_rotation_error, errors = evaluate_frames()
    rmse = {f"{name}_rmse_m": root_mean_square(values) for name, values in errors.items()}
    cases = evaluate_events()
    event_mistakes = sum(case["verification"] != case["expected_verification"] for case in cases)
    checks = {
        "heldout_fiducial_within_tolerance": fiducial_error < 0.006,
        "heldout_fiducial_rejects_wrong_rotation": wrong_rotation_error >= 0.006,
        "all_registered_targets_within_tolerance": max(errors["registered"]) < 0.006,
        "registration_beats_each_baseline": all(
            rmse["registered_rmse_m"] < rmse[f"{name}_rmse_m"]
            for name in ("eight_views", "sixty_four_views", "nominal_prior")
        ),
        "averaging_retains_frame_bias": rmse["sixty_four_views_rmse_m"] > 0.06,
        "all_event_cases_classified": event_mistakes == 0,
    }
    metrics = {
        **rmse,
        "heldout_fiducial_error_m": fiducial_error,
        "wrong_rotation_fiducial_error_m": wrong_rotation_error,
        "worst_registered_target_error_m": max(errors["registered"]),
        "event_mistakes": event_mistakes,
        "unsupported_completion_claims": sum(
            case["expected_verification"] != "verified" for case in cases
        ),
        "failed_checks": sum(not passed for passed in checks.values()),
    }
    observations = {
        "checks": checks,
        "event_cases": cases,
        "target_errors_m": errors,
        "evidence_scope": "Synthetic observations and event replay. No motion was executed.",
    }
    Path("result.json").write_text(
        json.dumps({"metrics": metrics, "observations": observations}, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        f"Target RMSE from {rmse['sixty_four_views_rmse_m']:.4f} m to "
        f"{rmse['registered_rmse_m']:.4f} m after registration. "
        f"Classified {len(cases) - event_mistakes} of {len(cases)} event cases correctly."
    )


if __name__ == "__main__":
    main()
