"""Show what forces two histories apart and where a generated table uses a default."""

from html import escape

from . import hidden


def _word(steps):
    return " ".join(f'{escape(s["event"])}+{s["after_us"]}' for s in steps) or "startup"


def pairs(plan):
    observed = "witnesses" in plan
    label = "observed" if observed else "required"
    yield ('<p>Delays below are relative to the preceding input, in microseconds. '
           'Read each pair from startup, then append the indicated continuation. '
           f'The last two columns give the {label} final outputs.</p>')
    yield ('<div class="timeline"><table><thead><tr><th>History A</th><th>History B</th>'
           '<th>Continuation</th><th>After A</th><th>After B</th></tr></thead><tbody>')
    for i, item in enumerate(plan["distinctions"]):
        a, b = item["paths"]
        n = item["length"]
        suffix, other = _word(a[-n:]), _word(b[-n:])
        if suffix != other:
            suffix = f"A · {suffix}<br>B · {other} (same delay bands)"
        yield f'<tr><td>{_word(a[:-n])}</td><td>{_word(b[:-n])}</td><td>{suffix}</td>'
        for side, path in enumerate((a, b)):
            ref = ""
            if observed:
                row = plan["witnesses"][i][side]
                ref = f'<br><small>{escape(row["run"])} · line {row["line"]}</small>'
            yield f'<td>{path[-1]["expect"]}{ref}</td>'
        yield '</tr>'
    yield '</tbody></table></div>'


def _input(event, cuts, band):
    if not cuts:
        return escape(event)
    if not band:
        return f'{escape(event)} &lt; {cuts[0]} µs'
    if band == len(cuts):
        return f'{escape(event)} ≥ {cuts[-1]} µs'
    return f'{escape(event)} {cuts[band - 1]}–{cuts[band] - 1} µs'


def state_table(plan):
    """Render a fitted plan or the instructions retained by a joint interview."""
    defaults = {(d["state"], d["event"], d["band"]) for d in plan.get("defaults", [])}
    yield '<div class="timeline"><table><thead><tr><th>State</th>'
    columns = []
    for event, op in plan["actions"].items():
        for band in range(len(op["cuts"]) + 1):
            columns.append((event, band))
            yield f'<th>{_input(event, op["cuts"], band)}</th>'
    yield '</tr></thead><tbody>'
    for s in range(len(next(iter(plan["actions"].values()))["next"])):
        yield f'<tr><th>S{s}</th>'
        for event, band in columns:
            value = plan["outputs"][event]["values"][s][band]
            dest = plan["actions"][event]["next"][s][band]
            note = " · assumed" if (s, event, band) in defaults else ""
            yield f'<td>{value} → S{dest}{note}</td>'
        yield '</tr>'
    yield '</tbody></table></div>'
    if defaults:
        yield (f'<p>{len(defaults)} cells include assumptions. A missing band copies the nearest observed '
               'band for that state. Without one, the machine keeps its state and returns a common response '
               'for this input. An unknown destination defaults to the current state.</p>')


def controllers(plans):
    yield ('<h3>Inferred controllers</h3><p>Start in S0. Each cell gives the output followed by the next state. '
           'The clock measures time since the previous input or startup.</p>')
    for plan in plans:
        opened = " open" if plan is plans[0] else ""
        yield f'<details{opened}><summary>#{plan["rank"]} · {escape(hidden.describe(plan))}</summary>'
        yield from state_table(plan)
        if proof := plan.get("proof", {}).get("separation"):
            basis = "exact input delays" if proof["exact_delays"] else "the selected delay bands"
            yield (f'<p><strong>At least {proof["minimum"]} states required.</strong> The checker verified '
                   f'{proof["pairs"]} distinguishing pairs against the laws using {basis}.</p>')
        if plan["distinctions"]:
            yield '<details><summary>Which histories require different states?</summary>'
            yield from pairs(plan)
            yield '</details>'
        yield '</details>'
