"""Offline checks for the Intrinsic Core lab report."""

from html import escape
import json
from pathlib import Path
import unittest
from xml.etree import ElementTree

from robotics_harness.core import contact_pair
from robotics_harness.core_report import render


def wrist(home=1.0):
    phases = ["baseline"] * 2 + ["turn"] * 3 + ["return"] * 3
    rows = []
    for i, phase in enumerate(phases):
        angle = home + (-.08 if home > 0 else .08) if phase == "turn" else home
        joints = [0] * 5 + [angle]
        rows.append(dict(phase=phase, monotonic_ns=i * 250_000_000, icon_ns=i + 1,
                         measured_rad=joints, world_rad=joints.copy()))
    return rows


def chart(document):
    return ElementTree.fromstring(document[document.index("<svg"):document.index("</svg>") + 6])


class CoreReportTests(unittest.TestCase):
    def test_missing_and_partial_inputs(self):
        page = render({})
        for text in ("Intrinsic Core", "No stages recorded", "No wrist samples recorded",
                     "No contact pair recorded", "Evidence limits", "authorize motion"):
            self.assertIn(text, page)
        self.assertNotIn("<svg", page)
        page = render({"wrist": wrist()[:2], "contact": {"pad": {"descent_mm": 0}}})
        self.assertIn("Trace unavailable", page)
        self.assertIn("Contact pair incomplete", page)
        self.assertNotIn("<svg", page)

    def test_setup_and_diagnostics(self):
        page = render(dict(status="blocked", backend="offline", goal="Check the scene",
                           stages=[dict(name="Inventory", status="failed", seconds=0,
                                        detail="Missing service")],
                           issues=["Registry empty"], next="Review deployment",
                           environment=dict(cpu=8, ram_gib=15.5, disk_gib=32, platform="Linux")))
        for text in ("blocked", "offline", "Check the scene", "Inventory", "failed", "0 s",
                     "Missing service", "Registry empty", "Review deployment", "Linux", "15.5 GiB",
                     "32 GiB", "<dd>8</dd>"):
            self.assertIn(text, page)

    def test_pipeline_timing_and_action_specific_compatibility(self):
        page = render({
            "stages": [
                {"name": "Check registry", "status": "passed", "seconds": 2,
                 "detail": "3 skills registered"},
                {"name": "Controller check", "status": "passed", "seconds": 6,
                 "detail": "Impedance is incompatible"},
                {"name": "Unmeasured", "status": "running"},
            ],
            "controller": {"advancing": True, "actions": {
                "intrinsic.cartesian_impedance_action": {
                    "interfaces_match": False,
                    "missing_features": {"arm": ["DYNAMICS"]},
                    "candidate_parts": [],
                },
                "intrinsic.cartesian_admittance_action": {
                    "interfaces_match": True, "missing_features": {"arm": []},
                    "candidate_parts": ["arm"],
                },
            }},
            "wrist": wrist(),
        })
        for text in ("Recorded stage time:", "<b>8 s</b>", "2 s", "6 s", "Not timed",
                     "aria-label=\"Recorded stage duration: 6 s\"",
                     "intrinsic.cartesian_impedance_action", "DYNAMICS",
                     "incompatible", "intrinsic.cartesian_admittance_action", "compatible",
                     "Compatibility is action-specific", "Wrist probe", "Six-joint check"):
            self.assertIn(text, page)
        self.assertEqual(page.count('class="track" role="img"'), 2)
        self.assertNotIn("style=\"width:NaN", page)

    def test_controller_and_stage_text_are_escaped(self):
        attack = '<img src=x onerror="alert(1)">'
        page = render({"stages": [{"name": attack, "status": "failed", "seconds": 1,
                                   "detail": attack}],
                       "controller": {"actions": {attack: {
                           "interfaces_match": False,
                           "missing_features": {attack: [attack]},
                       }}}})
        self.assertEqual(page.count(escape(attack)), 5)
        self.assertNotIn("<img", page)

    def test_untrusted_text_and_invalid_numbers(self):
        attack = """'"><script>alert(1)</script><img src=x>&"""
        rows = wrist()
        rows[0]["measured_rad"][5] = attack
        page = render(dict(status=attack, backend=attack, goal=attack, next=attack, issues=[attack],
                           stages=[dict(name=attack, status=attack, detail=attack, seconds=attack)],
                           environment=dict(platform=attack, ram_gib=attack), wrist=rows,
                           contact={"free": {"descent_mm": 2}, "pad": {"descent_mm": attack}}))
        self.assertEqual(page.count(escape(attack)), 9)
        for tag in ("<script", "<img", "<svg", "<link"):
            self.assertNotIn(tag, page)

    def test_wrist_protocol_and_actual_samples(self):
        for home in (1, -1):
            rows = wrist(home)
            page = render({"wrist": rows})
            for label in ("Measured", "Expected command", "Baseline", "Turn", "Return", "rad"):
                self.assertIn(label, page)
            plot = chart(page)
            self.assertEqual(plot.get("role"), "img")
            points = [float(dot.get("cy")) for dot in plot.findall("circle")]
            self.assertEqual(len(points), 8)
            self.assertEqual(points[0], points[-1])
            self.assertEqual(points[2] > points[0], home > 0)
            rows[2]["measured_rad"][-1] = home
            failed = render({"wrist": rows})
            self.assertIn("failed", failed)
            self.assertEqual(float(chart(failed).findall("circle")[2].get("cy")), points[0])

    def test_recorded_contact_bars_and_negative_control(self):
        lab = Path(__file__).resolve().parents[1] / "examples/intrinsic-core"
        free, pad = (json.loads((lab / name).read_text()) for name in ("free.json", "pad.json"))
        pair, _ = contact_pair(free, pad)
        page = render({"contact": pair})
        plot = chart(page)
        for label in ("Free", "Pad", "Descent (mm)", "Sensor Z (N)", "-3.5599", "-2.1786"):
            self.assertIn(label, plot.get("aria-label"))
        bars = plot.findall("rect")
        self.assertEqual(len(bars), 4)
        self.assertGreater(float(bars[0].get("width")), float(bars[1].get("width")))
        self.assertLess(float(bars[2].get("x")), float(bars[3].get("x")))
        repeated, issues = contact_pair(free, free)
        self.assertIn("failed", render({"contact": repeated, "issues": issues}))
