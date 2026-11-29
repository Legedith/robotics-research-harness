"""Offline 2D alignment of mobile-robot odometry and delayed fixes."""

import argparse
import json
import math
import random
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Fix:
    recorded_at: float
    first: tuple[float, float]
    average: tuple[float, float]


@dataclass(frozen=True)
class Fit:
    delay_s: float
    translation_m: tuple[float, float]
    calibration_rmse_m: float
    near_best_delay_span_s: float


def calibration_route(time):
    return (0.41 * time + 0.34 * math.sin(1.7 * time), 0.45 * math.cos(1.2 * time))


def heldout_arc(time):
    return (0.30 * time + 0.40 * math.sin(1.3 * time), 0.58 * math.cos(1.6 * time))


def heldout_slalom(time):
    return (0.28 * time + 0.28 * math.cos(2.0 * time), 0.33 * math.sin(2.3 * time))


def straight_route(time):
    return (0.42 * time, -0.07 * time)


def average_point(points):
    return tuple(sum(axis) / len(axis) for axis in zip(*points, strict=True))


def make_fixes(route, seed, delay_s, count):
    rng = random.Random(seed)
    translation = (0.19, -0.10)
    fixes = []
    for index in range(count):
        time = 0.37 + index * 0.18
        center = route(time)
        repeated = [
            tuple(
                value + bias + rng.gauss(0, 0.045)
                for value, bias in zip(center, translation, strict=True)
            )
            for _ in range(12)
        ]
        fixes.append(Fix(time + delay_s, repeated[0], average_point(repeated)))
    return fixes


def pair_residuals(route, fixes, delay_s, *, repeat=True):
    points = [fix.average if repeat else fix.first for fix in fixes]
    return [
        tuple(a - b for a, b in zip(point, route(fix.recorded_at - delay_s), strict=True))
        for point, fix in zip(points, fixes, strict=True)
    ]


def rms_residual(residuals, translation):
    squared_errors = sum(math.dist(residual, translation) ** 2 for residual in residuals)
    return math.sqrt(squared_errors / len(residuals))


def fit(route, fixes, *, fit_delay, fit_translation):
    delays = [step * 0.04 for step in range(-15, 16)] if fit_delay else [0.0]
    candidates = []
    for delay in delays:
        residuals = pair_residuals(route, fixes, delay)
        translation = average_point(residuals) if fit_translation else (0.0, 0.0)
        candidates.append((delay, translation, rms_residual(residuals, translation)))

    best_delay, translation, rmse = min(candidates, key=lambda candidate: candidate[2])
    plausible = [delay for delay, _, error in candidates if error <= rmse + 0.002]
    return Fit(best_delay, translation, rmse, max(plausible) - min(plausible))


def compare_holdout(route, fixes, fits):
    res = {
        "single_fix": rms_residual(pair_residuals(route, fixes, 0.0, repeat=False), (0.0, 0.0)),
        "repeated_fixes": rms_residual(pair_residuals(route, fixes, 0.0), (0.0, 0.0)),
    }
    for name, fitted in fits.items():
        residuals = pair_residuals(route, fixes, fitted.delay_s)
        res[name] = rms_residual(residuals, fitted.translation_m)
    return res


def study_arm(arm, offset):
    delay = 0.36
    training = make_fixes(calibration_route, seed=482 + offset, delay_s=delay, count=32)
    fitted = (fit(calibration_route, training, fit_delay=True, fit_translation=True)
              if arm == "joint" else Fit(0.0, (0.0, 0.0), 0.0, 0.0))
    holdout = {}
    for name, route, seed in (("arc", heldout_arc, 812), ("slalom", heldout_slalom, 1050)):
        fixes = make_fixes(route, seed=seed + offset, delay_s=delay, count=26)
        residuals = pair_residuals(route, fixes, fitted.delay_s)
        holdout[name] = rms_residual(residuals, fitted.translation_m)
    metrics = {"worst_holdout_rmse_m": max(holdout.values()), "failed_checks": 0}
    return {"metrics": metrics, "observations": {"arm": arm, "seed_offset": offset, "holdout_rmse_m": holdout}}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--arm", choices=("repeated", "joint"))
    cli.add_argument("--seed-offset", type=int, default=0)
    args = cli.parse_args()
    if args.arm:
        result = study_arm(args.arm, args.seed_offset)
        Path("result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(f"{args.arm} worst held-out RMSE {result['metrics']['worst_holdout_rmse_m']:.4f} m")
        return
    if args.seed_offset:
        cli.error("--seed-offset requires --arm")
    injected_delay = 0.36
    training = make_fixes(calibration_route, seed=482, delay_s=injected_delay, count=32)
    fits = {
        "translation_only": fit(calibration_route, training, fit_delay=False, fit_translation=True),
        "clock_only": fit(calibration_route, training, fit_delay=True, fit_translation=False),
        "clock_and_translation": fit(calibration_route, training, fit_delay=True, fit_translation=True),
    }
    combined = fits["clock_and_translation"]
    holdouts = {}
    for name, route, seed in (("arc", heldout_arc, 812), ("slalom", heldout_slalom, 1050)):
        fixes = make_fixes(route, seed=seed, delay_s=injected_delay, count=26)
        holdouts[name] = compare_holdout(route, fixes, fits)

    straight_training = make_fixes(straight_route, seed=482, delay_s=injected_delay, count=32)
    straight_fit = fit(straight_route, straight_training, fit_delay=True, fit_translation=True)
    zero_delay_training = make_fixes(calibration_route, seed=482, delay_s=0.0, count=32)
    zero_delay_fit = fit(calibration_route, zero_delay_training, fit_delay=True, fit_translation=True)
    zero_delay_holdout = make_fixes(heldout_arc, seed=812, delay_s=0.0, count=26)
    zero_delay_results = compare_holdout(
        heldout_arc, zero_delay_holdout, {"translation_corrected": zero_delay_fit}
    )

    combined_errors = [result["clock_and_translation"] for result in holdouts.values()]
    matched_baselines = [
        min(error for name, error in result.items() if name != "clock_and_translation")
        for result in holdouts.values()
    ]

    checks = {
        "clock_offset_recovered": abs(combined.delay_s - injected_delay) <= 0.04,
        "turning_route_identifies_delay": combined.near_best_delay_span_s <= 0.12,
        "holdout_beats_all_matched_baselines": all(
            error < baseline for error, baseline in zip(combined_errors, matched_baselines, strict=True)
        ),
        "holds_for_both_routes": max(combined_errors) < 0.035,
        "straight_travel_is_underconstrained": straight_fit.near_best_delay_span_s >= 0.80,
        "zero_delay_control_stays_zero": abs(zero_delay_fit.delay_s) <= 0.04,
        "spatial_offset_persists_after_averaging": zero_delay_results["repeated_fixes"] > 0.15,
    }
    metrics = {
        "estimated_delay_s": combined.delay_s,
        "delay_error_s": abs(combined.delay_s - injected_delay),
        "best_uncorrected_holdout_rmse_m": min(result["repeated_fixes"] for result in holdouts.values()),
        "worst_corrected_holdout_rmse_m": max(combined_errors),
        "turning_delay_span_s": combined.near_best_delay_span_s,
        "straight_delay_span_s": straight_fit.near_best_delay_span_s,
        "zero_delay_control_estimated_s": zero_delay_fit.delay_s,
        "failed_checks": sum(not passed for passed in checks.values()),
    }
    observations = {
        "checks": checks,
        "holdout_rmse_m": holdouts,
        "estimated_translation_m": combined.translation_m,
        "zero_delay_control_rmse_m": zero_delay_results,
        "evidence_scope": "Synthetic position fixes and analytic odometry reference. No physical data or motion.",
    }
    Path("result.json").write_text(
        json.dumps({"metrics": metrics, "observations": observations}, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        f"Estimated delay {combined.delay_s:.2f} s. "
        f"Worst corrected holdout RMSE {metrics['worst_corrected_holdout_rmse_m']:.4f} m. "
        f"Straight-travel delay span {straight_fit.near_best_delay_span_s:.2f} s."
    )


if __name__ == "__main__":
    main()
