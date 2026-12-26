"""Self-contained HTML for an Intrinsic Core lab snapshot."""

from html import escape

from .core import check_wrist


def _text(value, default="Not reported"):
    return escape(value) if isinstance(value, str) and value.strip() else default


def _finite(value):
    return type(value) in (int, float) and -1e100 < value < 1e100


def _number(value, unit=""):
    return f"{value:.5g}{unit}" if _finite(value) else "Not reported"


def _status(value):
    label = _text(value)
    tone = "neutral"
    if label.lower() in {"ok", "passed", "complete", "completed", "ready", "success",
                         "verified", "compatible", "advancing"}:
        tone = "good"
    elif label.lower() in {"blocked", "failed", "error", "warning", "interrupted",
                           "incompatible", "not advancing"}:
        tone = "alert"
    return f'<strong class="badge {tone}">{label}</strong>'


def _timeline(stages):
    stages = [stage for stage in stages or [] if isinstance(stage, dict)]
    timed = [stage["seconds"] for stage in stages
             if _finite(stage.get("seconds")) and stage["seconds"] >= 0]
    if not stages:
        return "<p>No stages recorded.</p>"
    scale = max(timed, default=0)
    rows = []
    for stage in stages:
        seconds = stage.get("seconds")
        valid = _finite(seconds) and seconds >= 0
        duration = _number(seconds, " s") if valid else "Not timed"
        width = 100 * seconds / scale if valid and scale else 0
        bar = (f'<span class="track" role="img" aria-label="Recorded stage duration: '
               f'{duration}"><span class="fill" style="width:{width:.3g}%"></span></span>'
               if valid else '<span class="track unknown" aria-hidden="true"></span>')
        detail = _text(stage.get("detail"), "")
        rows.append(f'<li><div class="timeline-row"><b>{_text(stage.get("name"))}</b>'
                    f'{_status(stage.get("status"))}<span class="duration">{duration}</span>'
                    f'{bar}</div>{f"<p>{detail}</p>" if detail else ""}</li>')
    total = sum(timed) if timed else None
    total_text = _number(total, " s") if total is not None else "Not reported"
    return f'<p class="elapsed">Recorded stage time: <b>{total_text}</b></p><ol class="timeline">{"".join(rows)}</ol>'


def _controller(report):
    if not isinstance(report, dict):
        return ""
    actions = report.get("actions")
    if not isinstance(actions, dict) or not actions:
        return '<section><h2>Controller compatibility</h2><p>No action compatibility results recorded.</p></section>'
    rows = []
    for name, result in actions.items():
        if not isinstance(result, dict):
            continue
        matched = result.get("interfaces_match")
        verdict = _status("compatible" if matched is True else
                          "incompatible" if matched is False else "not reported")
        notes = []
        missing = result.get("missing_features")
        if isinstance(missing, dict):
            for slot, features in missing.items():
                if isinstance(features, list) and features:
                    notes.append(f'{_text(slot)} missing: {_text(", ".join(str(x) for x in features))}')
        candidates = result.get("candidate_parts")
        if isinstance(candidates, list):
            notes.append("Candidate parts: " + (_text(", ".join(str(x) for x in candidates))
                                                 if candidates else "none reported"))
        explanation = "<p>" + "<br>".join(notes) + "</p>" if notes else ""
        rows.append(f'<li><div class="line"><b>{_text(name)}</b>{verdict}</div>{explanation}</li>')
    if not rows:
        return '<section><h2>Controller compatibility</h2><p>No action compatibility results recorded.</p></section>'
    advancing = report.get("advancing")
    clock = ("Advancing" if advancing is True else "Not advancing" if advancing is False
             else "Not reported")
    return (f'<section><h2>Controller compatibility</h2><p>ICON timestamps: {_status(clock)}. '
            'Compatibility is action-specific; an unsupported action does not invalidate another '
            'supported action or a separately recorded wrist result.</p>'
            f'<ul class="compatibility">{"".join(rows)}</ul></section>')


def _setup(state):
    progress = _timeline(state.get("stages"))
    issues = "".join(f"<li>{_text(issue)}</li>" for issue in state.get("issues") or [])
    return f"""<div class="columns">
        <section><h2>Setup progress</h2>{progress}</section>
        <section><h2>Diagnostics</h2>
        {f'<ul>{issues}</ul>' if issues else '<p>No issues reported.</p>'}
        <h3>Next step</h3><p class="next">{_text(state.get("next"))}</p></section></div>"""


def _wrist(rows, excursion):
    if not rows:
        return "<p>No wrist samples recorded.</p>"
    try:
        result = check_wrist(rows, excursion)
    except (KeyError, TypeError, ValueError) as exc:
        reason = escape(str(exc)) if isinstance(exc, ValueError) else "Incomplete sample fields"
        return f'<p class="alert">Trace unavailable: {reason}</p>'

    # The probe defines a target relative to the first reading, not a logged command.
    home = rows[0]["measured_rad"][-1]
    turn = -excursion if home > 0 else excursion
    values = [row["measured_rad"][-1] - home for row in rows]
    low, high = min(turn, *values), max(turn, *values)

    def y(value):
        return 158 - 126 * (value - low) / (high - low)

    marks = []
    for value in (low, (low + high) / 2, high):
        marks.append(f'<path class="grid" d="M66 {y(value)}H462"/>'
                     f'<text x="59" y="{y(value) + 5}" text-anchor="end">{value:.3f}</text>')
    for left, right, label, target in ((68, 158, "Baseline", 0), (168, 308, "Turn", turn),
                                       (318, 458, "Return", 0)):
        marks.append(f'<path class="target" d="M{left} {y(target)}H{right}"/>'
                     f'<text x="{(left + right) / 2}" y="191" text-anchor="middle">{label}</text>')
    for i, value in enumerate(values):
        marks.append(f'<circle cx="{88 + i * 50}" cy="{y(value)}" r="6"/>')
    readings = ", ".join(f"{v:.5g}" for v in values)
    return f"""<figure><figcaption>Wrist change from baseline (rad)</figcaption>
        <svg viewBox="0 0 480 204" role="img" aria-label="Measured wrist changes in radians: {readings}.
        Expected: two baseline zeros, three at {turn}, three return zeros.">
        {''.join(marks)}</svg>
        <p><b class="measured">Measured</b> (dots) &middot; <b class="command">Expected command</b>
        (dashes, probe: {turn:+.3f} rad)</p></figure>
        <p>Six-joint check: {_status('passed' if result['matched'] else 'failed')}</p>
        <p>Worst turn error: {_number(result['worst_turn_error_rad'], ' rad')}.
        Worst return error: {_number(result['worst_return_error_rad'], ' rad')}.</p>
        <p>Baseline drift: {_number(result['baseline_drift_rad'], ' rad')}.
        Peak world disagreement: {_number(result['worst_world_disagreement_rad'], ' rad')}.</p>
        <p>Samples show endpoints, not the path or an independent command log.</p>"""


def _contact(data):
    if not data:
        return "<p>No contact pair recorded.</p>"
    marks, descriptions = [], []
    for top, key, label in ((0, "descent_mm", "Descent (mm)"),
                            (104, "tail_sensor_z_n", "Sensor Z (N)")):
        values = [trial.get(key) for trial in (data.get("free"), data.get("pad"))
                  if isinstance(trial, dict)]
        if len(values) != 2 or not all(map(_finite, values)):
            return "<p>Contact pair incomplete.</p>"
        descriptions.append(f"{label}: Free {values[0]:.5g}, Pad {values[1]:.5g}.")
        # Independent scales for distance and force, both anchored at zero.
        low, high = min(0, *values), max(0, *values)
        span = high - low or 1
        zero = 56 - 300 * (low / span)
        marks.append(f'<text x="0" y="{top + 17}" font-weight="700">{label}</text>')
        for i, value in enumerate(values):
            width = 300 * (abs(value) / span)
            x = zero - width if value < 0 else zero
            name = ("Free", "Pad")[i]
            y = top + 30 + i * 30
            marks.append(f'<text x="0" y="{y + 15}">{name}</text>'
                         f'<rect class="{name}" x="{x}" y="{y}" width="{width}" height="18"/>'
                         f'<text x="478" y="{y + 15}" text-anchor="end">{value:.5g}</text>')
        marks.append(f'<path d="M{zero} {top + 25}v58" stroke="currentColor"/>')
    matched = data.get("contrast_matched")
    verdict = ("passed" if matched else "failed") if isinstance(matched, bool) else None
    return f"""<figure><figcaption>Free vs pad &middot; final 400 ms medians</figcaption>
        <svg viewBox="0 0 480 204" role="img" aria-label="{' '.join(descriptions)}">
        {''.join(marks)}</svg></figure>
        <p>Depth (free minus pad): {_number(data.get('depth_difference_mm'), ' mm')}.
        Sensor Z (pad minus free): {_number(data.get('sensor_z_difference_n'), ' N')}.</p>
        <p>Recorded contrast check: {_status(verdict)}</p>
        <p>Sensor differences do not establish absolute contact force or prove insertion.</p>"""


_STYLE = """
*{box-sizing:border-box}
body{margin:0;background:#f5f7f8;color:#172935;font:1rem/1.55 system-ui,sans-serif;
     font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
main{max-width:72rem;margin:auto;padding:2rem}
header{border-top:5px solid #007569;padding:1.25rem 0}
h1,h2,h3,p,figure,ol,ul,dl,dd{margin:0}
h1{font-size:1.85rem;line-height:1.2}
h2{font-size:1.18rem;margin-bottom:1rem}
dt,h3{font-size:.82rem;text-transform:uppercase;color:#475c69;font-weight:700}
h3{margin-top:1.25rem}
p{margin-top:.55rem;color:#415562}
li p,.next,ul li{white-space:pre-wrap}
.line,dl{display:flex;gap:.55rem 1rem;align-items:baseline;flex-wrap:wrap}
h1,.line b{margin-right:auto}
dl{padding:1rem 0;border-top:1px solid #c5d1d6}
dl div{flex:1 1 8rem;min-width:0}
dd,figcaption{font-weight:600}
.columns{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:2rem}
section{padding:1.25rem 0;border-top:2px solid #95aab3}
ol,ul{padding-left:1.5rem}
li{padding:.4rem 0 .4rem .25rem}
ol li+li{border-top:1px solid #d5dfe3}
ol li::marker{font-weight:700;color:#00675e}
li p,.line span{font-size:.91rem;color:#475c69}
.elapsed{margin:0 0 .65rem}.timeline{list-style:none;padding:0}.timeline li{padding:.65rem 0}
.timeline-row{display:grid;grid-template-columns:minmax(8rem,1fr) auto 5rem minmax(4rem,1.4fr);gap:.5rem;align-items:center}
.timeline-row b{font-size:.94rem}.duration{text-align:right;color:#475c69;font-size:.91rem}
.track{height:.55rem;background:#e0e8eb;border-radius:2px;overflow:hidden}.fill{display:block;height:100%;background:#007569}
.track.unknown{background:repeating-linear-gradient(135deg,#e0e8eb 0 4px,#fff 4px 8px)}
.compatibility{list-style:none;padding:0;background:transparent;color:inherit}
.compatibility li{padding:.7rem 0;border-top:1px solid #d5dfe3}
.badge{font-size:.85rem;padding:.15rem .55rem;border-radius:4px}
.neutral{background:#e0e8eb}
.good,.next{color:#00584e;background:#d9f3eb}
.alert,ul{color:#902b17;background:#ffebe2}
.next{border-left:3px solid #007569;padding:.75rem}
aside{border-top:1px solid #95aab3;padding:1rem 0}
figure{background:white;padding:.85rem;border:1px solid #d4dfe3;border-radius:6px}
svg{display:block;width:100%;font:16px system-ui,sans-serif;fill:currentColor}
.grid{stroke:#cfdadd}
.target{stroke:#a04208;stroke-dasharray:8 5;stroke-width:3}
.command{color:#963e07}
.measured{color:#00665c}
circle,.Pad{fill:#007569}
.Free{fill:#526892}
@media(max-width:48rem){main{padding:1rem}.columns{grid-template-columns:1fr;gap:0}
.timeline-row{grid-template-columns:minmax(0,1fr) auto;gap:.35rem .6rem}.duration{text-align:left}
.timeline-row .track{grid-column:1/-1}}
@media print{body{background:white}main{padding:0}section,figure{break-inside:avoid}}
"""


def _outcomes(state):
    blocks = []
    if state.get("task_directory"):
        blocks.append(f"""<section><h2>Native wrist task</h2>
<p>Requested excursion: {_number(state.get("radians"), " rad")} toward zero.</p>
<p>Python and BUILD files: <code>{_text(state["task_directory"])}</code></p></section>""")
    if state.get("wrist") or not state.get("operation"):
        blocks.append(f"""<section><h2>Wrist probe</h2>
{_wrist(state.get('wrist'), state.get('radians', .08))}</section>""")
    if state.get("contact") or not state.get("operation"):
        blocks.append(f"""<section><h2>Contact comparison</h2>
{_contact(state.get('contact'))}</section>""")
    if state.get("geometry_verified"):
        blocks.append(f"""<section><h2>Gravity control</h2>
<p>Offset pin minus aligned pin: {_number(state.get("height_difference_mm"), " mm")}.
Scene reset confirmed. No arm motion requested.</p></section>""")
    return "".join(blocks)


def render(state: dict) -> str:
    """Render only supplied lab state; never query the host or the runtime."""
    env = state.get("environment") or {}
    facts = (("Backend", _text(state.get("backend"))), ("Platform", _text(env.get("platform"))),
             ("CPU", _number(env.get("cpu"))), ("RAM", _number(env.get("ram_gib"), " GiB")),
             ("Disk", _number(env.get("disk_gib"), " GiB")))
    summary = "".join(f"<div><dt>{key}</dt><dd>{value}</dd></div>" for key, value in facts)
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>Intrinsic Core lab report</title><style>{_STYLE}</style></head>
<body><main>
<header><div class="line"><h1>Intrinsic Core lab report</h1>{_status(state.get('status'))}</div>
<p><b>Goal:</b> {_text(state.get('goal'))}</p></header>
<dl>{summary}</dl>
{_setup(state)}
{_controller(state.get('controller'))}
<aside><b>Evidence limits.</b> This snapshot does not verify current runtime mode,
authorize motion or establish task success.</aside>
<div class="columns">{_outcomes(state)}</div></main></body></html>"""
