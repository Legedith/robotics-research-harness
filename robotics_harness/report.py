"""Render a self-contained, read-only evidence console."""

from base64 import b64encode
from collections import Counter
from hashlib import sha256
from html import escape
from importlib.resources import files
import json
import math
import os
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile

from . import study, team
from .records import (
    JSON_LIMIT, RESULT, HarnessError, digest, file_identity, open_regular, read_json, unique_keys,
    valid_number,
)
from .runner import verify
from .store import Project, timestamp


OUTCOMES = {
    "met": "Expectation met",
    "not_met": "Expectation missed",
    "no_result": "No valid result",
    "prepared": "Prepared",
    "unsettled": "Unsettled",
    "issue": "Integrity issue",
}
IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,119}")


def register(commands):
    command = commands.add_parser("report", help="export a self-contained evidence console")
    command.add_argument("project", type=Path)
    command.add_argument("--output", required=True, type=Path)
    disclosure = command.add_mutually_exclusive_group()
    disclosure.add_argument("--share", action="store_true", help="export a redacted summary")
    disclosure.add_argument("--include-content", action="store_true",
                            help="include project, note and evidence prose in the local report")


def dispatch(args):
    with Project(args.project, readonly=True) as project:
        return write_report(project, args.output, share=args.share, include_content=args.include_content), 0


def _h(value):
    return escape(str(value), quote=True)


def _label(value):
    name = str(value).replace("_", " ")
    return name[:1].upper() + name[1:]


def _pill(text, tone="neutral"):
    return f'<span class="pill {tone}">{_h(text)}</span>'


def _time(value):
    return f'<time datetime="{_h(value)}">{_h(value.replace("T", " ").removesuffix("+00:00"))} UTC</time>'


def _hash(name, value):
    return f'<dt>{_h(name)}</dt><dd><code>{_h(value)}</code></dd>'


def _metadata(entries):
    return "<dl class=\"metadata\">" + "".join(entries) + "</dl>"


def _outcome(run, verification):
    if not verification["integrity"]:
        return "issue"
    if not run["attempts"]:
        return "prepared"
    if not verification["settled"]:
        return "unsettled"
    return run["attempts"][-1]["verdict"] or "no_result"


def _outcome_pill(outcome):
    tones = {"met": "good", "not_met": "warn", "unsettled": "warn", "issue": "bad"}
    return _pill(OUTCOMES[outcome], tones.get(outcome, "neutral"))


def _artifact_verified(project, record):
    identifier = record["id"]
    if not re.fullmatch(r"[0-9a-f]{32}", identifier) or record["file"] != f"evidence/{identifier}":
        return False
    try:
        identity = file_identity(project.state / "evidence" / identifier)
    except (OSError, HarnessError):
        return False
    return identity == {key: record[key] for key in ("sha256", "bytes")}


def _captured_observations(project, run_id, attempt):
    """Return observations only from the exact result bytes checked by verify."""
    identity = attempt["files"].get(RESULT)
    if not identity:
        return {}
    try:
        with open_regular(project.attempt_path(run_id, attempt["attempt"]) / RESULT) as stream:
            data = stream.read(JSON_LIMIT + 1)
        if len(data) > JSON_LIMIT or identity != {"sha256": sha256(data).hexdigest(), "bytes": len(data)}:
            return {}
        result = json.loads(data, object_pairs_hook=unique_keys)
        return result.get("observations", {})
    except (OSError, HarnessError, ValueError, RecursionError):
        return {}


def _chart(title, subtitle, values, scale=None):
    maximum = (max(values.values(), default=0) if scale is None else scale) or 1
    rows = "".join(
        f'<li><span>{_h(_label(key))}</span>'
        f'<meter min="0" max="{maximum}" value="{value}" aria-hidden="true"></meter>'
        f'<data value="{value}">{value:.5g}</data></li>'
        for key, value in values.items()
    )
    return (
        f'<figure class="chart"><figcaption><strong>{_h(title)}</strong>'
        f'<small>{_h(subtitle)}</small></figcaption><ul>{rows}</ul></figure>'
    )


def _nonnegative_map(values):
    return (isinstance(values, dict) and len(values) > 1
            and all(IDENTIFIER.fullmatch(key) and valid_number(value) and value >= 0
                    for key, value in values.items()))


def _charts(observations, metrics):
    charts = []
    holdouts = observations.get("holdout_rmse_m")
    if isinstance(holdouts, dict) and holdouts and all(
        IDENTIFIER.fullmatch(route) and _nonnegative_map(group) for route, group in holdouts.items()
    ):
        maximum = max(value for group in holdouts.values() for value in group.values())
        subtitle = f"Metres · shared route scale 0–{maximum or 1:.5g}"
        for route, values in holdouts.items():
            charts.append(_chart(f"{_label(route)} holdout RMSE", subtitle, values, scale=maximum))
    target_errors = observations.get("target_errors_m")
    if isinstance(target_errors, dict) and len(target_errors) > 1 and all(
        IDENTIFIER.fullmatch(key) and isinstance(group, list) and group
        and all(valid_number(value) and value >= 0 for value in group)
        for key, group in target_errors.items()
    ):
        counts = {len(group) for group in target_errors.values()}
        if len(counts) == 1:
            rms = {key: math.sqrt(sum(value ** 2 for value in group) / len(group))
                   for key, group in target_errors.items()}
            charts.append(_chart("Held-out target RMSE",
                                 f"Metres · {next(iter(counts))} target errors per condition", rms))
    coast_models = ("nominal", "extra_damping", "reduced_torque")
    coast_errors = {model: metrics.get(f"drag_coast_{model}_rmse_rad") for model in coast_models}
    if _nonnegative_map(coast_errors):
        charts.append(_chart("Coast-down holdout RMSE", "Radians · same holdout across candidate models",
                             coast_errors))
    return "".join(charts)


def _recorded_checks(observations):
    checks = observations.get("checks")
    if not isinstance(checks, dict) or not checks or not all(
        IDENTIFIER.fullmatch(name) and type(value) is bool for name, value in checks.items()
    ):
        return ""
    count = sum(checks.values())
    rows = "".join(
        f'<li><span>{_h(_label(name))}</span>{_pill("True" if value else "False", "good" if value else "warn")}</li>'
        for name, value in checks.items()
    )
    return (f'<details class="check-list"><summary>Adapter checks · {count} of {len(checks)} true</summary>'
            f'<ul>{rows}</ul></details>')


def _event_cases(observations):
    cases = observations.get("event_cases")
    required = {"case", "controller_completed", "event_count", "expected_verification", "verification"}
    if not isinstance(cases, list) or not cases or not all(
        isinstance(case, dict) and required <= case.keys() and all(
            isinstance(case[key], str) and IDENTIFIER.fullmatch(case[key])
            for key in ("case", "expected_verification", "verification")
        ) and type(case["controller_completed"]) is bool and type(case["event_count"]) is int for case in cases
    ):
        return ""
    rows = "".join(
        f'<tr><th scope="row">{_h(_label(case["case"]))}</th>'
        f'<td>{"Yes" if case["controller_completed"] else "No"}</td><td>{case["event_count"]}</td>'
        f'<td>{_h(_label(case["expected_verification"]))}</td><td>{_h(_label(case["verification"]))}</td></tr>'
        for case in cases
    )
    return (
        '<details class="case-list"><summary>Recorded observer cases</summary>'
        '<div class="table-scroll" tabindex="0" role="region" aria-label="Observer cases">'
        '<table><thead><tr><th scope="col">Case</th><th scope="col">Controller completed</th>'
        '<th scope="col">Events</th><th scope="col">Expected observer status</th>'
        f'<th scope="col">Recorded observer status</th></tr></thead><tbody>{rows}</tbody></table></div></details>'
    )


def _measurements(project, run, verification, share, include_content):
    attempts = run["attempts"]
    if not attempts or attempts[-1]["verdict"] is None or not verification["settled"]:
        return ""
    if not verification["integrity"]:
        return '<p class="notice">Measurements are unavailable because run integrity failed.</p>'
    if share:
        return ""
    attempt = attempts[-1]
    expectation = verification["expectation"]
    name = expectation["metric"]
    declared_label = name if include_content or IDENTIFIER.fullmatch(name) else "Predeclared measure"
    observed = attempt["metrics"][name]
    criterion = f'{expectation["operator"]} {expectation["threshold"]}'
    metrics = "".join(
        f'<tr><th scope="row">{_h(metric if include_content or IDENTIFIER.fullmatch(metric) else f"Metric {index}")}'
        f'</th><td>{_h(value)}</td></tr>'
        for index, (metric, value) in enumerate(attempt["metrics"].items(), 1) if metric != name
    )
    table = (f'<details><summary>Other recorded metrics</summary><table><tbody>{metrics}</tbody></table></details>'
             if metrics else "")
    observations = _captured_observations(project, run["run_id"], attempt)
    charts = _charts(observations, attempt["metrics"])
    detail = ""
    scope = observations.get("evidence_scope")
    if include_content and isinstance(scope, str):
        detail = f'<p class="prose"><strong>Adapter scope.</strong> {_h(scope)}</p>'
    return (
        '<section class="measurements" aria-label="Measurements">'
        '<h4>Measurements</h4><div class="criterion">'
        f'<div><span>Declared metric</span><strong>{_h(declared_label)}</strong></div>'
        f'<div><span>Observed</span><strong>{_h(observed)}</strong></div>'
        f'<div><span>Criterion</span><strong>{_h(criterion)}</strong></div>'
        f'</div>{"<div class=charts>" + charts + "</div>" if charts else ""}{table}'
        f'{_recorded_checks(observations)}{_event_cases(observations)}{detail}</section>'
    )


def _attempt(report, share, include_content):
    timing = ""
    provenance = ""
    if not share:
        started = _time(report["started"])
        elapsed = report.get("elapsed_seconds")
        duration = f' <span>· {elapsed:.3g} s elapsed</span>' if valid_number(elapsed) else ""
        exit_code = report.get("exit_code")
        exit_status = f' <span>· Exit {exit_code}</span>' if type(exit_code) is int else ""
        truncated = len(report.get("truncated_logs", []))
        log_status = f' <span>· {truncated} truncated log{"s" if truncated != 1 else ""}</span>' if truncated else ""
        timing = f'<div class="attempt-date">{started}{duration}{exit_status}{log_status}</div>'
        identifiers = [_hash(name, identity["sha256"]) for name, identity in report["files"].items()
                       if name in ("stdout.log", "stderr.log", RESULT)]
        executable = report.get("executable", {}).get("sha256")
        if executable:
            identifiers.append(_hash("Executable SHA-256", executable))
        source = report.get("execution_context", {}).get("harness_source_sha256")
        if source:
            identifiers.append(_hash("Harness source SHA-256", source))
        if identifiers:
            provenance = f'<details><summary>Attempt identities</summary>{_metadata(identifiers)}</details>'
    verdict = report["verdict"]
    verdict_text = (" · " + OUTCOMES[verdict]) if verdict else ""
    error = f'<p class="prose">{_h(report["error"])}</p>' if include_content and report.get("error") else ""
    return (
        f'<li><div class="attempt-title"><strong>Attempt {report["attempt"]}</strong>'
        f'<span>{_h(_label(report["status"]) + verdict_text)}</span></div>{timing}{error}{provenance}</li>'
    )


def _protocol(project, run):
    try:
        plan = read_json(project.run_path(run["run_id"]) / "plan.json")
        if digest(plan) != run["plan_sha256"]:
            return ""
    except (OSError, HarnessError):
        return ""
    fields = ("hypothesis", "comparison", "stop")
    entries = "".join(f'<dt>{_h(_label(key))}</dt><dd class="prose">{_h(plan["spec"][key])}</dd>'
                      for key in fields)
    return f'<details><summary>Experiment protocol</summary>{_metadata([entries])}</details>'


def _run(project, run, check, label, index, share, include_content):
    outcome = _outcome(run, check)
    environment = check["environment"] or run.get("environment") or "Unknown"
    question = ""
    if include_content and run.get("question"):
        question = f'<p class="question">{_h(run["question"])}</p>{_protocol(project, run)}'
    relation = ""
    if not share and run.get("intake_changed"):
        relation = '<p class="notice">Project intake has changed since preparation.</p>'
    verification = ("Integrity checked" if check["integrity"] else "Integrity issue")
    checks = _pill(verification, "good" if check["integrity"] else "bad")
    if check["attempts"] and not check["settled"]:
        checks += _pill("Unsettled", "warn")
    provenance = ""
    if not share:
        provenance = (
            '<details class="run-provenance"><summary>Run provenance</summary>'
            + _metadata([_hash("Run ID", run["run_id"]), _hash("Plan SHA-256", run["plan_sha256"]),
                         f'<dt>Prepared</dt><dd>{_time(run["created"])}</dd>'])
        )
        if include_content and check["errors"]:
            provenance += '<ul class="prose">' + "".join(f'<li>{_h(error)}</li>' for error in check["errors"]) + '</ul>'
        provenance += '</details>'
    measurements = _measurements(project, run, check, share, include_content)
    attempts = "".join(_attempt(report, share, include_content) for report in check["attempts"])
    timeline = (f'<ol class="timeline">{attempts}</ol>' if attempts else '<p class="muted">No attempts recorded.</p>')
    return (
        f'<article class="panel run" id="run-{index}" data-record="runs" data-filter="{_h(outcome)}">'
        '<header class="run-header">'
        f'<div><div class="run-label">{_h(_label(environment))}</div><h3>{_h(label)}</h3></div>'
        f'<div class="tags">{_outcome_pill(outcome)}</div></header>{question}{relation}'
        f'{measurements}<div class="run-footer"><section aria-label="Attempts">'
        f'<h4>Attempt timeline</h4>{timeline}</section><section aria-label="Integrity"><h4>Integrity</h4>'
        f'<div class="tags">{checks}</div>{provenance}</section></div></article>'
    )


def _note(record, run_refs, note_refs, share, content):
    identifier = note_refs[record["id"]]
    retired = record["superseded_by"] is not None
    state = "superseded" if retired else "current"
    reference = run_refs.get(record["run_id"])
    context = f'<a href="#run-{reference}">Experiment {reference}</a>' if reference else "Project"
    revision = []
    if record["supersedes"] is not None:
        previous = note_refs[record["supersedes"]]
        revision.append(f'<a href="#note-{previous}">Revises note {previous}</a>')
    if retired:
        revision_id = note_refs[record["superseded_by"]]
        revision.append(f'<a href="#note-{revision_id}">See note {revision_id}</a>')
    context += " <span>·</span> " + " <span>·</span> ".join(revision) if revision else ""
    claim = f'<p class="prose">{_h(record["text"])}</p>' if content else ""
    time = f' <span>·</span> {_time(record["created"])}' if not share else ""
    return (
        f'<article class="record" id="note-{identifier}" data-record="notes" data-filter="{state}">'
        '<div class="record-head">'
        f'<h3>{_h(_label(record["kind"]))} <small>#{identifier}</small></h3>'
        f'{_pill(_label(state))}</div><div class="record-meta">{context}{time}</div>{claim}</article>'
    )


def _external(record, index, intact, run_refs, share, content):
    reference = run_refs.get(record["run_id"])
    context = f'<a href="#run-{reference}">Experiment {reference}</a>' if reference else "Project evidence"
    time = f' <span>·</span> {_time(record["created"])}' if not share else ""
    identifiers = ""
    if not share:
        identifiers = (
            '<details><summary>Artifact identity</summary>'
            + _metadata([_hash("Evidence ID", record["id"]), _hash("SHA-256", record["sha256"]),
                         _hash("Bytes", record["bytes"])]) + '</details>'
        )
    claim = f'<p class="prose">{_h(record["summary"])}</p>' if content else ""
    file_status = "Bytes verified" if intact else "Bytes unavailable or altered"
    return (
        f'<article class="record" data-record="evidence" data-filter="{_h(record["environment"])}">'
        '<div class="record-head">'
        f'<h3>{_h(_label(record["stage"]))} <small>#{index}</small></h3>'
        f'{_pill(file_status, "good" if intact else "bad")}</div>'
        f'<div class="record-meta">{_h(_label(record["environment"]))} <span>·</span> '
        f'Operator attestation <span>·</span> {context}{time}</div>{claim}{identifiers}</article>'
    )


def _toolbar(group, title, category, options):
    choices = "".join(f'<option value="{_h(value)}">{_h(label)}</option>' for value, label in options)
    return (
        f'<div class="toolbar" data-controls="{group}" hidden>'
        f'<label class="search"><span>Search {title}</span><input type="search" placeholder="Enter keywords"></label>'
        f'<label><span>{category}</span><select>{choices}</select></label>'
        f'<p class="matches" aria-live="polite" aria-atomic="true"></p></div>'
        f'<p class="notice" data-no-match="{group}" hidden>No matching records.</p>'
    )


def _overview(runs, checks, external):
    counts = Counter(_outcome(run, checks[run["run_id"]]) for run in runs)
    total = len(runs)
    attempts = sum(len(run["attempts"]) for run in runs)
    tiles = (("Experiments", total), ("Attempts", attempts), ("Expectations met", counts["met"]),
             ("External artifacts", len(external)))
    stats = "".join(f'<div class="stat"><dt>{label}</dt><dd>{value}</dd></div>' for label, value in tiles)
    status = "".join(
        f'<li><span class="dot {key}"></span><span>{label}</span><strong>{counts[key]}</strong></li>'
        for key, label in OUTCOMES.items() if counts[key]
    )
    return (
        '<div class="overview"><div class="overview-intro"><h1>Evidence console</h1>'
        '<p>Outcomes, measurement comparisons, and the evidence retained for each experiment.</p></div>'
        '<section class="outcome-panel" aria-label="Experiment outcomes"><h2>Experiment outcomes</h2>'
        + (f'<ul>{status}</ul>' if total else '<p>No experiments prepared.</p>')
        + f'</section></div><dl class="stats">{stats}</dl>'
    )


def _coordination_status(project):
    try:
        coordinator = team.team_status(project)
    except (HarnessError, OSError, sqlite3.Error):
        coordinator = None
    try:
        studies = [study.status(project, row["study_id"]) for row in study.status(project)["studies"]]
    except (HarnessError, OSError, sqlite3.Error):
        studies = None
    return coordinator, studies


def _team_progress(coordinator, include_content):
    if coordinator is None:
        return '<p class="muted">Team records are unavailable.</p>'
    tasks = [task for task in coordinator["tasks"] if task["state"] in ("queued", "claimed", "expired")]
    findings = coordinator["findings"]
    if not (coordinator["tasks"] or findings or coordinator["paused"]):
        return '<p class="muted">No specialist tasks or findings recorded.</p>'
    reviews = {}
    for review in coordinator["reviews"]:
        reviews.setdefault(review["finding_id"], []).append(review)
    state = _pill("Paused", "warn") if coordinator["paused"] else ""
    pause = ""
    if coordinator["paused"] and include_content:
        pause = f'<p class="prose">{_h(coordinator["pause_reason"])}</p>'
    labels = Counter(task["state"] for task in tasks)
    pending_rows = "".join(
        f'<li>{_h(task["objective"])}</li>' for task in tasks
    ) if include_content else ""
    task_details = (f'<details><summary>Pending task objectives</summary><ul class="progress-list">{pending_rows}'
                    '</ul></details>' if pending_rows else "")
    finding_rows = []
    for index, finding in enumerate(findings, 1):
        decisions = reviews.get(finding["id"], [])
        decision_label = ", ".join(_label(review["decision"]) for review in decisions) or "Awaiting review"
        prose = ""
        if include_content:
            prose = "".join(
                f'<p class="prose">{_h(report["summary"])} <strong>Limitations.</strong> {_h(report["limitations"])}</p>'
                for report in [finding, *decisions]
            )
        finding_rows.append(f'<li><strong>Finding {index}</strong> · {_h(decision_label)}{prose}</li>')
    review_details = ('<details><summary>Recorded finding reviews</summary><ul class="progress-list">'
                      f'{"".join(finding_rows)}</ul></details>' if finding_rows else "")
    total = f'<strong>{len(reviews)} of {len(findings)}</strong> findings reviewed'
    pending = f'<strong>{len(tasks)}</strong> pending tasks'
    states = f'{labels["queued"]} queued · {labels["claimed"]} claimed · {labels["expired"]} expired'
    return (f'<div class="progress-status"><p>{pending}</p>{state}</div><p class="muted">{states}</p>'
            f'{task_details}<p class="progress-status">{total}</p>{review_details}{pause}')


def _study_progress(studies, checks, include_content):
    if studies is None:
        return '<p class="muted">Study records are unavailable.</p>'
    if not studies:
        return '<p class="muted">No studies registered.</p>'
    rows = []
    for index, record in enumerate(studies, 1):
        name = record["name"] if include_content else f"Study {index}"
        counts = Counter()
        for arm in record["arms"]:
            check = checks.get(arm["run_id"])
            valid = check and check["integrity"] and check["plan_sha256"] == arm["plan_sha256"]
            if valid and check["settled"] and arm["verdict"]:
                counts["verified"] += 1
            elif arm["attempt"] is None and valid:
                counts["prepared"] += 1
            else:
                counts["unresolved"] += 1
        verified, prepared, unresolved = (counts[key] for key in ("verified", "prepared", "unresolved"))
        total = len(record["arms"])
        intake = _pill("Intake changed", "warn") if record["intake_changed"] else ""
        rows.append(
            f'<li><div class="progress-status"><strong>{_h(name)}</strong>{intake}</div>'
            f'<progress max="{total}" value="{verified}" aria-label="{_h(name)} evaluated arms"></progress>'
            f'<small>{verified} of {total} arms evaluated and verified · {prepared} prepared · {unresolved} unresolved</small></li>'
        )
    return '<ul class="study-list">' + "".join(rows) + '</ul>'


def _progress(coordinator, studies, checks, include_content):
    team_empty = coordinator is not None and not (
        coordinator["tasks"] or coordinator["findings"] or coordinator["paused"]
    )
    if team_empty and studies == []:
        return ""
    return (
        '<section class="section" id="progress"><div class="section-head"><h2>Investigation progress</h2></div>'
        '<div class="progress-columns">'
        f'<section class="panel progress-card"><h3>Team coordination</h3>{_team_progress(coordinator, include_content)}</section>'
        f'<section class="panel progress-card"><h3>Registered studies</h3>{_study_progress(studies, checks, include_content)}</section>'
        '</div></section>'
    )


def _asset(name):
    return files("robotics_harness").joinpath("resources", "report", name).read_text(encoding="utf-8")


def _policy(style, script):
    def token(content):
        return b64encode(sha256(content.encode("utf-8")).digest()).decode("ascii")

    return (
        "default-src 'none'; base-uri 'none'; form-action 'none'; "
        f"style-src 'sha256-{token(style)}'; script-src 'sha256-{token(script)}'"
    )


def _render(project, status, checks, artifacts, coordinator, studies, share, include_content):
    runs, notes = status["runs"], status["notes"]
    run_refs = {run["run_id"]: index for index, run in enumerate(runs, 1)}
    note_refs = {note["id"]: index if share else note["id"] for index, note in enumerate(notes, 1)}
    run_rows = "".join(_run(project, run, checks[run["run_id"]], f"Experiment {index}", index,
                            share, include_content) for index, run in enumerate(runs, 1))
    note_rows = "".join(_note(note, run_refs, note_refs, share, include_content) for note in notes)
    artifact_rows = "".join(_external(record, index, intact, run_refs, share, include_content)
                            for index, (record, intact) in enumerate(artifacts, 1))
    mode = "Share summary" if share else "Local operator report"
    style, script = _asset("console.css"), _asset("console.js")
    policy = _policy(style, script)
    intake = ""
    if include_content:
        intake = (
            '<details class="intake"><summary>Project intake</summary>'
            f'<p class="prose">{_h(status["intake"]["task"])}</p>'
            f'<p class="prose"><strong>Success criterion.</strong> {_h(status["intake"]["success"])}</p></details>'
        )
    note_description = ("Revisions preserve the original note and its replacement."
                        if include_content else "Note type, context, and revision history. Note text is withheld.")
    generated = "" if share else f'<span>Exported {_time(timestamp())}</span>'
    progress = _progress(coordinator, studies, checks, include_content)
    progress_link = '<a href="#progress">Progress</a>' if progress else ""
    nav_class = ' class="with-progress"' if progress else ""
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{policy}">
<title>Evidence console · Robotics Harness</title><style>{style}</style></head>
<body><a class="skip" href="#overview">Skip to evidence</a>
<header class="top"><div class="brand"><i aria-hidden="true"></i>Robotics Harness</div>
<span class="mode">{mode}</span></header>
<div class="layout"><aside><nav aria-label="Report sections"{nav_class}>
<a href="#overview" aria-current="location">Overview</a>{progress_link}<a href="#runs">Experiments <span>{len(runs)}</span></a>
<a href="#evidence">External evidence <span>{len(artifacts)}</span></a>
<a href="#notes">Research notes <span>{len(notes)}</span></a></nav>
<div class="scope"><strong>Verification scope</strong><p>Verdicts apply within their offline or simulation environment.</p>
<p>External artifacts carry the operator’s stated scope.</p></div></aside>
<main id="overview" tabindex="-1">{_overview(runs, checks, artifacts)}{intake}{progress}
<section class="section" id="runs"><div class="section-head"><h2>Experiments</h2>
<p>Each verdict applies within the experiment’s recorded execution environment.</p></div>
{_toolbar("runs", "experiments", "Outcome", [("", "All outcomes"), *OUTCOMES.items()]) if runs else ""}
<div class="records">{run_rows or '<p class="notice">No experiments prepared.</p>'}</div></section>
<section class="section" id="evidence"><div class="section-head"><h2>External evidence</h2>
<p>File identity checks establish that retained bytes match the record. Source and interpretation are operator attestations.</p></div>
{_toolbar("evidence", "evidence", "Environment", [("", "All environments"), ("offline", "Offline"),
          ("simulation", "Simulation"), ("hardware", "Hardware")]) if artifacts else ""}
<div class="records">{artifact_rows or '<p class="notice">No external evidence recorded.</p>'}</div></section>
<section class="section" id="notes"><div class="section-head"><h2>Research notes</h2><p>{note_description}</p></div>
{_toolbar("notes", "notes", "Revision state",
          [("", "All notes"), ("current", "Current"), ("superseded", "Superseded")]) if notes else ""}
<div class="records">{note_rows or '<p class="notice">No research notes recorded.</p>'}</div></section>
<footer><span>Robotics Harness · {mode}</span>{generated}</footer></main></div><script>{script}</script></body></html>
"""


def write_report(project, output: Path, *, share=False, include_content=False):
    """Write a private-mode HTML file without replacing an existing path."""
    if share and include_content:
        raise HarnessError("choose either a share summary or an operator export with content")
    output = output.absolute()
    # Keep status, notes, and verification queries on the same SQLite snapshot.
    with project.db:
        project.db.execute("BEGIN")
        status = project.status()
        checks = {run["run_id"]: verify(project, run["run_id"]) for run in status["runs"]}
        coordinator, studies = _coordination_status(project)
        artifacts = []
        for record in status["external_evidence"]:
            check = checks.get(record["run_id"])
            if check:
                prefix = f'external evidence {record["id"]}:'
                intact = not any(error.startswith(prefix) for error in check["errors"])
            else:
                intact = _artifact_verified(project, record)
            artifacts.append((record, intact))
        html = _render(project, status, checks, artifacts, coordinator, studies, share, include_content)
    try:
        with NamedTemporaryFile(dir=output.parent, prefix=".evidence-", encoding="utf-8", mode="w") as temp:
            temp.write(html)
            temp.flush()
            os.fsync(temp.fileno())
            os.link(temp.name, output)
    except FileExistsError as exc:
        raise HarnessError(f"report output already exists: {output}") from exc
    return {"output": str(output), "mode": "share" if share else "operator", "includes_content": include_content,
            "runs": len(status["runs"]), "notes": len(status["notes"]), "external_evidence": len(artifacts)}
