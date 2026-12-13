"""Follow demonstrated detections across Cargo campaigns, independently of local IDs."""

from __future__ import annotations

from collections import Counter, defaultdict

import pygrap


def _reference(report):
    ref = dict(revision=report["revision"], profile_sha256=report["profile"]["sha256"],
               lock_sha256=report.get("lock_sha256"),
               impact_exit_code=report.get("impact_exit_code", report["exit_code"]))
    if "report_sha256" in report:
        ref["report_sha256"] = report["report_sha256"]
    return ref


def _baseline(previous, package):
    if previous["project"] != package:
        raise ValueError("baseline and current Cargo package names differ")
    if not any(row["state"] == "detected" for row in previous["comparisons"]):
        raise ValueError("baseline has no demonstrated detections to protect")


def regression_scope(previous, project):
    """Reuse function names only. Always discover edits and tests from the current inputs."""
    _baseline(previous, project.package)
    keys = set(previous["changes"]["functions"])
    functions = {k: "baseline" for k in sorted(keys & project.functions.keys())}
    gaps = [f"Baseline function removed, renamed or ambiguous: {k}" for k in sorted(keys - functions.keys())]
    return dict(baseline=_reference(previous), functions=functions, gaps=gaps)


def _observations(report):
    """One observation per edit and route. Duplicate expressions stay distinct."""
    rows = defaultdict(list)
    for record in report["comparisons"]:
        rows[record["route"], record["edit"]].append(record)
    by_function = defaultdict(list)
    for edit in report["edits"]:
        by_function[edit["function"]].append(edit)
    observations = defaultdict(list)
    for route in report["routes"]:
        for edit in by_function[route["chain"][-1]]:
            key = (route["requirement"], tuple(route["chain"]), edit["operator"],
                   edit["before"].replace("\r\n", "\n"), edit["after"].replace("\r\n", "\n"))
            records = rows[route["id"], edit["id"]]
            detectors = {}
            for row in records:
                if row["state"] == "detected":
                    test = row["test"]
                    trial = row["trials"][0]
                    detectors[test] = dict(path=report["tests"][test]["path"], line=trial["line"],
                                           column=trial["column"], message=trial["message"])
            observations[key].append(dict(route=route["id"], edit=edit["id"], line=edit["line"],
                                          outcomes={r["test"]: r["state"] for r in records}, detectors=detectors))
    return observations


def _review_reason(key, claim, count, matches, current, paths):
    requirement, chain = key[:2]
    req = current["requirements"].get(requirement)
    if req is None:
        return "Requirement missing from the current scope."
    if claim != req["claim"]:
        return "Requirement wording changed."
    if (requirement, chain) not in paths:
        return "Call path missing from the current scope."
    if not matches:
        return "The original expression or its replacement is absent from the current plan."
    if count != 1 or len(matches) != 1:
        return "Repeated expression. The edit cannot be matched uniquely."
    outcomes = matches[0]["outcomes"]
    if not outcomes or "incomplete" in outcomes.values() or current.get("blocked"):
        return "The current execution evidence is incomplete."
    return None


def _loss_reason(previous, current):
    outcomes = current["outcomes"]
    if "survived" not in outcomes.values():
        return "None of the selected tests reached this edit on the original path."
    if any(outcomes.get(t) == "survived" for t in previous["detectors"]):
        return "A former detector reached the edit and passed both times."
    if not previous["detectors"].keys() & outcomes.keys():
        return "All former detectors left the test selection. The remaining tests missed the edit."
    return "Former detectors no longer reached the edit. The remaining tests missed it."


def _different_lines(sites, other):
    # Match identical text across line shifts, preserving duplicate counts.
    remaining = Counter(s["text"] for s in other)
    for site in sites:
        if remaining[site["text"]]:
            remaining[site["text"]] -= 1
        else:
            yield site


def _assertion_changes(previous, current):
    """Excerpts give context only. They never influence a verdict."""
    for name in sorted(previous["tests"].keys() & current["tests"].keys()):
        old, new = previous["tests"][name], current["tests"][name]
        left, right = old.get("assertion_lines"), new.get("assertion_lines")
        if left is None or right is None:
            continue
        removed = list(_different_lines(left, right))
        added = list(_different_lines(right, left))
        if removed or added:
            yield dict(test=name, previous_path=old["path"], current_path=new["path"], removed=removed, added=added)


def compare(previous, current):
    """Protect every previously detected path, even if another path still catches the edit."""
    _baseline(previous, current["project"])
    old, new = _observations(previous), _observations(current)
    paths = {(r["requirement"], tuple(r["chain"])) for r in current["routes"]}
    checks = []
    for key, observations in old.items():
        requirement, chain, operator, before, after = key
        claim = previous["requirements"][requirement]["claim"]
        matches = new.get(key, [])
        reason = _review_reason(key, claim, len(observations), matches, current, paths)
        now = matches[0] if not reason else None
        for prior in observations:
            if not prior["detectors"]:
                if not now or not now["detectors"]:
                    continue
                state = "gained"
            elif reason:
                state = "review"
            elif now["detectors"]:
                state = "retained"
            else:
                state = "lost"
            check = dict(requirement=requirement, claim=claim, chain=list(chain), operator=operator,
                         before=before, after=after, previous=prior, current=now, state=state)
            if reason:
                check["reason"] = reason
                current_claim = current["requirements"].get(requirement, {}).get("claim")
                if current_claim and current_claim != claim:
                    check["current_claim"] = current_claim
            else:
                check["removed_detectors"] = sorted(prior["detectors"].keys() - now["detectors"].keys())
                check["added_detectors"] = sorted(now["detectors"].keys() - prior["detectors"].keys())
                if state == "lost":
                    check["reason"] = _loss_reason(prior, now)
            checks.append(check)
    counts = Counter(c["state"] for c in checks)
    summary = {k: counts[k] for k in ("retained", "lost", "review", "gained")}
    summary["fewer_detectors"] = sum(c["state"] == "retained" and
                                     len(c["current"]["detectors"]) < len(c["previous"]["detectors"])
                                     for c in checks)
    baseline, candidate = _reference(previous), _reference(current)
    code = 2 if counts["review"] or candidate["impact_exit_code"] == 2 else int(bool(counts["lost"]))
    changed = sorted(k for k in previous["files"].keys() | current["files"].keys()
                     if previous["files"].get(k) != current["files"].get(k))
    return dict(version=1, project=previous["project"], baseline=baseline, current=candidate, exit_code=code,
                changed_files=changed, assertion_changes=list(_assertion_changes(previous, current)),
                summary=summary, checks=checks)


def record_history(report, folder):
    """Keep earlier assertions separate from this revision's test definitions."""
    graph = pygrap.IndexedKnowledgeGraph(str(folder))
    history = report["regression"]
    baseline = graph.add_node(history["baseline"]["report_sha256"], "VerificationBaseline")
    assessments = defaultdict(list)
    for row in report["comparisons"]:
        if "node" in row:
            assessments[row["route"], row["edit"]].append(row["node"])
    sites = {}
    for check in history["checks"]:
        prior = check["previous"]
        label = f'{check["requirement"]} / previous route {prior["route"]} / M{prior["edit"]}'
        node = check["node"] = graph.add_node(label, "VerificationChange")
        props = {"role": "history", "state": check["state"]}
        graph.add_edge(baseline, node, 1.0, props)
        req = report["nodes"]["requirements"].get(check["requirement"])
        if req is not None:
            graph.add_edge(req, node, 1.0, props)
        for test, site in prior["detectors"].items():
            key = test, site["path"], site["line"], site["column"]
            if key not in sites:
                sites[key] = graph.add_node(test, "PriorAssertion")
            graph.add_edge(node, sites[key], 1.0, {"role": "previous_detector", **site})
        if now := check["current"]:
            for assessment in assessments[now["route"], now["edit"]]:
                graph.add_edge(node, assessment, 1.0, {"role": "observed"})
    report["nodes"]["baseline"] = baseline
    graph.save()


def describe(history):
    counts = history["summary"]
    yield (f'Verification history   {counts["retained"]} retained   {counts["lost"]} lost   '
           f'{counts["review"]} need review   {counts["gained"]} gained')
    if counts["fewer_detectors"]:
        yield f'{counts["fewer_detectors"]} retained detections now have fewer tests catching the edit.'
    if history["current"]["impact_exit_code"] == 1:
        yield "The current run has detection gaps. The history check only gates previously detected paths."
    for check in history["checks"]:
        if check["state"] in ("review", "lost"):
            prior = check["previous"]
            yield (f'{check["state"].upper()}   {check["requirement"]}   '
                   f'previous M{prior["edit"]}   {" -> ".join(check["chain"])}')
            yield f'  {check["before"]} -> {check["after"]}'
            yield f'  {check["reason"]}'
            if "current_claim" in check:
                yield f'  Previous claim   {check["claim"]}'
                yield f'  Current claim    {check["current_claim"]}'
            for name, site in prior["detectors"].items():
                yield f'  Previously caught by {name} at {site["path"]}:{site["line"]}'
