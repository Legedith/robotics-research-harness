# Contact observation replay

An estimator receives noisy positions in a camera frame. A controller reports completion on every replay. The experiment asks what evidence supports a target position and what evidence establishes that the intended contact occurred.

Run the [experiment specification](experiment.json) through the harness. The script also runs directly with Python 3.10 or later and uses the standard library. From the repository root, use a temporary working directory for its output.

```sh
example_dir="$PWD/examples/contact"
run_dir="$(mktemp -d)"
(cd "$run_dir" && python3 "$example_dir/experiment.py")
cat "$run_dir/result.json"
```

## Compare the estimates and claims

Six holdout targets each have 64 noisy observations. The first eight are a subset of the same samples. The nominal fixture prior shrinks the error while still using the camera coordinates directly. The registered estimate uses a transform fitted on three surveyed fiducials and checked on a fourth fiducial held out from the fit.

| Condition | Target RMSE |
| --- | ---: |
| First eight observations | 0.1128 m |
| All 64 observations | 0.1124 m |
| All 64 with nominal prior | 0.0441 m |
| All 64 registered to the fixture frame | 0.00058 m |

The fitted transform passes the synthetic 0.006 m tolerance on the held-out fiducial and each holdout target. Applying the fitted rotation in the opposite direction fails the fiducial check. The retained per-target errors let a reader challenge the result if a method improves the average by sacrificing a particular target.

Each of the eight event cases reports controller completion. Only one contains exactly one observer event with the expected run, artifact, target, source and time window. A missing or unmatched event leaves the contact claim unsupported. The replay also tests a wrong target and an ambiguous duplicate. The `event_cases` and `checks` fields show which evidence led to each classification.

The fixture, observations and observer events are generated in [experiment.py](experiment.py). Source labels represent the trust boundary in this replay. A physical experiment needs an independent measurement channel, a way to associate its observations with a specific run, and a tolerance justified by that task. This example establishes software behavior for the encoded cases. It contains no hardware data or motion commands.
