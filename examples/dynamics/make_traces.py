"""Print synthetic encoder counts from the closed-form flywheel equation."""

import json
import math
from pathlib import Path


HERE = Path(__file__).resolve().parent
REFERENCE_INERTIA_KG_M2 = 0.02  # Half the mass times the squared radius of a solid disc.
REFERENCE_CASES = {
    "A": (0.085, 1.0),  # Damping in N·m·s/rad and motor torque multiplier.
    "B": (0.025, 1.0),
    "C": (0.025, 0.55),
}


def encoder_counts(route, sample_period, encoder_step, damping, torque_scale):
    angle = route["initial_angle_rad"]
    speed = route["initial_speed_rad_s"]
    decay = math.exp(-damping * sample_period / REFERENCE_INERTIA_KG_M2)
    counts = []
    for segment in route["segments"]:
        steady_speed = torque_scale * segment["torque_command_nm"] / damping
        for _ in range(segment["intervals"]):
            displacement = (speed - steady_speed) * (1 - decay) * REFERENCE_INERTIA_KG_M2 / damping
            angle += steady_speed * sample_period + displacement
            speed = steady_speed + (speed - steady_speed) * decay
            counts.append(round(angle / encoder_step))
    return counts


def main():
    protocol = json.loads((HERE / "protocol.json").read_text(encoding="utf-8"))
    traces = {
        case: {
            name: encoder_counts(route, protocol["sample_period_s"], protocol["encoder_step_rad"],
                                 damping, torque_scale)
            for name, route in protocol["routes"].items()
        }
        for case, (damping, torque_scale) in REFERENCE_CASES.items()
    }
    # Keep each route on its own line for convenient inspection and diffing.
    cases = []
    for label, routes in traces.items():
        readings = ",\n".join(f"    {json.dumps(name)}: {json.dumps(counts)}" for name, counts in routes.items())
        cases.append(f'  {json.dumps(label)}: {{\n{readings}\n  }}')
    print("{\n" + ",\n".join(cases) + "\n}")


if __name__ == "__main__":
    main()
