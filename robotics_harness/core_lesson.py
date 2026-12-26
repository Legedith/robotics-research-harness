"""Frozen, offline regression exercise using the actual ICON slot checker."""
from argparse import Namespace
from pathlib import Path
import shutil
import uuid

from . import capability, product
from .records import HarnessError
from .report import write_report
from .runner import execute, verify

# Synthetic minimization of the live failure; not a saved controller inventory.
DRIVER = """import json
from selector import assess

features = {"arm": ["position"], "ft_sensor": ["wrench"]}
cases = [
    ({"arm": ["position", "dynamics"], "ft_sensor": ["wrench"]}, ["arm", "ft_sensor"], False),
    ({"arm": ["position"], "ft_sensor": ["wrench"]}, ["arm", "ft_sensor"], True),
    ({"arm": ["position"], "ft_sensor": ["wrench"]}, ["ft_sensor"], False),
    ({"arm": ["wrench"], "ft_sensor": ["position"]}, ["arm", "ft_sensor"], False),
]
answers = [assess(slots, features, names)["interfaces_match"] for slots, names, _ in cases]
errors = sum(actual != case[2] for actual, case in zip(answers, cases))
with open("result.json", "x") as output:
    json.dump({"metrics": {"errors": errors}, "answers": answers}, output)
"""

NAIVE = """def assess(slots, features, candidates):
    return {"interfaces_match": bool(candidates)}
"""


def learn(project):
    folder = project.state / "lessons" / uuid.uuid4().hex
    folder.mkdir(mode=0o700, parents=True)
    product.export_core_lab(folder / "kit")
    (folder / "exercise.py").write_text(DRIVER)
    selector = folder / "selector.py"
    selector.write_text(NAIVE)
    spec = {"schema": 1, "environment": "offline", "replicate": folder.name,
            "question": "Is a registered action with a candidate part necessarily usable?",
            "hypothesis": "A compatible binding requires every named slot's features.",
            "comparison": "Four fixed reduced ICON interface cases, including a positive control.",
            "stop": "One evaluation per implementation.", "argv": ["{python}", "exercise.py"],
            "inputs": ["selector.py", "exercise.py"], "timeout_seconds": 15, "max_attempts": 1,
            "expect": {"metric": "errors", "operator": "==", "threshold": 0}}

    def trial(expected):
        run = project.prepare_spec(spec, folder)["run_id"]
        result = execute(project, run)
        checked = verify(project, run)
        if not checked["integrity"] or not checked["settled"] or result["verdict"] != expected:
            raise HarnessError(f"Unexpected lesson result. Inspect {run} before retaining anything.")
        return {"run": run, "errors": result["metrics"]["errors"]}

    def record(command, **kwargs):
        result, code = capability.dispatch(Namespace(project=project.root, capability_command=command,
                                                     attempt=None, **kwargs))
        if code:
            raise HarnessError("No verified improvement")
        return result["id"]

    baseline = trial("not_met")
    failure = record("failure", run=baseline["run"], summary="Candidate presence accepted invalid actions.")
    gap = record("gap", failure=failure, scope="Reduced named arm and force sensor interface fixtures only.",
                 summary="Candidate lists do not validate individual slots.")
    shutil.copyfile(folder / "kit/examples/intrinsic-core/controller_probe.py", selector)
    proposal = record("propose", gap=gap, artifact=[("selector.py", str(selector))],
                      summary="Check every slot against required interfaces and compatible parts.")
    fixed = trial("met")
    record("verify", proposal=proposal, run=fixed["run"])
    retained = record("retain", proposal=proposal, name="icon-check-" + folder.name[:10],
                      summary="Use the named-slot checker only for matching part and slot names.")
    write_report(project, folder / "report.html", include_content=True)
    return {"baseline": baseline, "regression": fixed, "retained": retained,
            "scope": "Scripted offline regression, not live controller validation or agent productivity.",
            "report": str(folder / "report.html")}
