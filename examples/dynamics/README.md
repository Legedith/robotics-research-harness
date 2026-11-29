# Diagnosing flywheel lag with MuJoCo

A motor-driven joint turns more slowly than its nominal simulation predicts. Should you investigate drag at the joint or reduced torque from the motor? Both changes can improve a fit to the same driven trace. Start the wheel spinning, switch the drive off, and record its angle as it slows. Excess viscous damping changes this coast-down. Reduced motor torque has no effect when the command is zero.

## Run the example

From the repository root on Linux, create a disposable Python environment. The example was tested with CPython 3.12.3 and MuJoCo 3.3.7 on Linux x86-64. MuJoCo 3.3.7 also distributes Linux wheels for CPython 3.11. The adapter advances physics on the CPU without opening a viewer or a rendering context. [MuJoCo 3.3.7 wheels](https://pypi.org/project/mujoco/3.3.7/#files) · [MuJoCo Python API](https://mujoco.readthedocs.io/en/3.3.7/python.html)

```sh
dynamics_env=$(mktemp -d)
uv venv --python 3.12 "$dynamics_env"
dynamics_python="$dynamics_env/bin/python"
uv pip install --python "$dynamics_python" 'mujoco==3.3.7'

project_dir=$(mktemp -d)
"$dynamics_python" -m robotics_harness init "$project_dir" \
  --task 'Distinguish excess flywheel damping from reduced motor torque' \
  --success 'Match the injected diagnoses and verify the coast-down and stationary controls'
"$dynamics_python" -m robotics_harness prepare "$project_dir" examples/dynamics/experiment.json
```

Copy the `run_id` from `prepare` and substitute it for `RUN_ID`. Inspect `result.json` in the `directory` printed by `run`. On a dependency failure, that directory contains the installation diagnostic in `stderr.log`.

```sh
"$dynamics_python" -m robotics_harness run "$project_dir" RUN_ID
"$dynamics_python" -m robotics_harness verify "$project_dir" RUN_ID
```

## Comparison and evidence

The model is a solid disk with a 0.2 m radius and a 1 kg mass. MuJoCo advances the hinge at 2 ms per step, and the adapter reads the hinge angle every 40 ms. The frozen encoder traces come from a separate standard-library generator that integrates the exact equation `I·dω/dt = s·τ − b·ω` for each constant torque command. Here `I` is the disk inertia, `s` is the motor torque multiplier, `τ` is commanded torque, `b` is viscous damping, and `ω` is angular velocity. The generator quantizes angles to 0.001 rad. [Model](flywheel.xml) · [Trace generator](make_traces.py) · [Encoder counts](encoder-traces.json) · [MuJoCo XML reference](https://mujoco.readthedocs.io/en/3.3.7/XMLreference.html#body-joint)

Each case uses the same starts, torque commands and sample times for every candidate. The two fault candidates fit just one parameter each against the driven trace. The nominal baseline uses the XML settings. A reversing trial and an unpowered coast from a known initial speed supply held-out angles. Neither trial contributes to the fits. A stationary zero-torque control checks how little can be learned with no motion. [Protocol and thresholds](protocol.json) · [Experiment specification](experiment.json)

| Case | Nominal RMSE | Fit extra damping | Fit reduced torque | Diagnosis |
| --- | ---: | ---: | ---: | --- |
| A | 0.68509 rad | 0.00029 rad | 0.67600 rad | Extra damping |
| B | 0.00031 rad | 0.00031 rad | 0.00031 rad | Nominal |
| C | 0.09647 rad | 0.58548 rad | 0.00029 rad | Reduced torque |

The table pools the angle residuals from the two held-out trials. The rule keeps the nominal diagnosis if its root mean square error (RMSE) is at most 0.003 rad. A fault model must meet the same limit and lead the next candidate by at least 0.01 rad. Other results are reported as ambiguous.

- In case A, reducing torque improves the driven error from 1.139 rad to 0.103 rad. That fit predicts the same coast as the nominal model and both have 0.943 rad of coast error. The extra-damping model recovers 0.085 N·m·s/rad and has 0.00030 rad of coast error.
- Case B retains the nominal settings. Case C recovers a torque multiplier of 0.55. Its unpowered coast agrees with the nominal prediction, while the reversing trial rules out the nominal torque.
- The stationary trace agrees with all three models in every case. A still joint cannot distinguish these two fault mechanisms.

`result.json` records the simulator version, fitted parameters, per-trial errors, and the measured and predicted angle series for each candidate. To reproduce the frozen traces without MuJoCo, run the generator and compare its output with the checked-in counts.

```sh
"$dynamics_python" examples/dynamics/make_traces.py | diff - examples/dynamics/encoder-traces.json
"$dynamics_python" -m unittest discover -s tests -p test_dynamics.py -v
```

The experiment uses synthetic observations, known inertia and initial speed, and a joint with linear drag. Its thresholds and parameter ranges apply to this bench. Real measurements would require independent checks of initial speed, timing, inertia, friction and actuator behavior before drawing a hardware diagnosis.
