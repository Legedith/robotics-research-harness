# Mobile-robot clock and position diagnosis

A mobile robot's position fixes disagree with its 2D odometry reference. The experiment compares a timestamp offset, a fixed spatial offset, and random position noise as explanations. The different motion conditions test when those explanations can be distinguished.

Run the [experiment specification](experiment.json) through the harness. The script also runs directly with Python 3.10 or later and uses the standard library. From the repository root, use a temporary working directory for its output.

```sh
example_dir="$PWD/examples/mobile"
run_dir="$(mktemp -d)"
(cd "$run_dir" && python3 "$example_dir/experiment.py")
cat "$run_dir/result.json"
```

## Calibrate, then score independent routes

A single calibration route supplies all fitted parameters. It contains turns and changes in velocity. The code freezes each candidate fit and scores it against two holdout routes with different motion and noise seeds. Every candidate sees the same holdout timestamps, reference positions and noisy samples. The single-fix baseline uses the first reading from each set of 12 repeated readings.

| Condition | Arc RMSE | Slalom RMSE |
| --- | ---: | ---: |
| Single fix | 0.2889 m | 0.2654 m |
| Repeated fixes | 0.2942 m | 0.2565 m |
| Translation correction | 0.2804 m | 0.2254 m |
| Clock correction | 0.2044 m | 0.2055 m |
| Clock and translation correction | 0.0197 m | 0.0177 m |

The joint fit recovers the injected 0.36 s offset on a grid with 0.04 s spacing. It also keeps both holdout errors below the specified 0.035 m bound. Averaging the fixes has a much smaller and inconsistent effect on the uncorrected residual, as expected when two systematic offsets dominate.

- The constant-velocity control makes a time offset equivalent to a fixed translation along the direction of travel. All offsets across the 1.20 s search range meet the same near-best criterion. Choosing one of those offsets would exceed the evidence available in that motion.
- The zero-delay control uses the same seeds and retains the spatial bias. Its fitted delay is zero and averaging leaves a 0.2109 m holdout residual. This gives the analysis a case where introducing a clock adjustment is unnecessary.

The `turning_delay_span_s` and `straight_delay_span_s` metrics summarize grid candidates within 0.002 m RMSE of the best calibration fit. They depend on the grid and chosen tolerance. The thresholds would need to be justified again when measurements, timing resolution, or routes change. The assumed reference trajectory is analytic and available at any timestamp. A real localization experiment needs an independently justified reference and timebase to study effects such as odometry drift, interpolation error and clock-rate error.
