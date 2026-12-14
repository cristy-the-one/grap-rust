"""Translate a completed synthesis grid into a local decision question."""

from . import chain_design


def _selected(study, *, allow_empty=False):
    empty = allow_empty and isinstance(study, dict) and study.get("state") == "infeasible"
    if not empty and (not isinstance(study, dict) or study.get("state") != "complete"
                      or not isinstance(study.get("choice"), dict)):
        raise ValueError("use a complete architecture search with a selected design")
    selected = 1 if empty else study["choice"].get("id")
    axes, rows = study.get("axes"), study.get("designs")
    if (not isinstance(rows, list) or not 1 <= len(rows) <= chain_design.MAX_DESIGNS
            or study.get("count") != len(rows) or type(selected) is not int or not 1 <= selected <= len(rows)
            or not isinstance(axes, list) or not all(isinstance(k, str) for k in axes)
            or len(set(axes)) != len(axes)):
        raise ValueError("invalid design grid")
    for i, row in enumerate(rows, 1):
        if (not isinstance(row, dict) or row.get("id") != i or not isinstance(row.get("values"), list)
                or len(row["values"]) != len(axes) or any(type(v) not in (int, str) for v in row["values"])
                or row.get("state") not in ("feasible", "deadline", "job", "regression", "phase", "priority", "load")
                or not isinstance(row.get("detail", ""), str)):
            raise ValueError(f"invalid design D{i}")
    if empty:
        if "choice" in study or any(r["state"] == "feasible" for r in rows):
            raise ValueError("inconsistent infeasible report")
        return None
    chosen = rows[selected - 1]
    if chosen["state"] != "feasible":
        raise ValueError("expected a feasible selection")
    return chosen


def question(report):
    """Cover every edit from the selection and its interaction with a second edit."""
    study = report.get("synthesis") if isinstance(report, dict) else None
    center = _selected(study)
    axes = study["axes"]
    groups = [[], [], []]
    for row in study["designs"]:
        distance = sum(x != y for x, y in zip(center["values"], row["values"]))
        if distance <= 2:
            groups[distance].append(row)
    nearby = groups[0] + groups[1] + groups[2]
    by_value = {tuple(r["values"]): f'D{r["id"]}' for r in nearby}
    if len(nearby) != len(by_value):
        raise ValueError("duplicate design settings")
    cases, checks, answers, reasons = {}, [], {}, {}
    for row in nearby:
        key = f'D{row["id"]}'
        values = row["values"]
        cases[key] = dict(inputs=dict(zip(axes, values)))
        answers[key] = "meets limits" if row["state"] == "feasible" else "rejected"
        reasons[key] = row.get("detail", answers[key])
        for i, old in enumerate(center["values"]):
            if values[i] != old:
                parent = values.copy()
                parent[i] = old
                if tuple(parent) not in by_value:
                    raise ValueError("incomplete design neighborhood")
                checks.append(dict(base=by_value[tuple(parent)], edit=key))
    chosen = f'D{center["id"]}'
    spec = dict(question=f"Which changes affect feasibility around {chosen}?", cases=cases, checks=checks,
                models={"schedule": answers})
    return spec, dict(selected=chosen, reasons=reasons)
