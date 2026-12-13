"""Verify proposed tests in a derived snapshot before publishing any repair."""

from __future__ import annotations

from difflib import unified_diff
from pathlib import Path
from tempfile import TemporaryDirectory

import pygrap

from .cargo_impact import load_links
from .cargo_project import CargoProject, digest
from .impact_archive import read_campaign
from .impact_campaign import campaign, save
from .impact_candidates import materialize, propose
from .impact_history import compare, regression_scope


def _patch(project, replacements):
    """Produce a Git patch using repo-relative names and normalized text lines."""
    pieces = []
    for path, data in sorted(replacements.items()):
        if any(c in path for c in '\r\n\t"\\'):
            raise ValueError("unsupported patch filename")
        before = project.files[path].decode().replace("\r\n", "\n").splitlines(keepends=True)
        after = data.decode().replace("\r\n", "\n").splitlines(keepends=True)
        for line in unified_diff(before, after, "a/" + path, "b/" + path):
            pieces.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(pieces).encode()


def _same_experiment(current, fresh):
    """Local IDs are usable only after establishing identical routes and edit order."""
    def shape(report):
        return ([(r["id"], r["requirement"], r["chain"]) for r in report["routes"]],
                [(e["id"], e["function"], e["operator"], e["before"], e["after"]) for e in report["edits"]])

    if current["lock_sha256"] != fresh["lock_sha256"] or shape(current) != shape(fresh):
        raise ValueError("the dependency lock, call paths or edits changed during repair")
    rows = {(r["route"], r["edit"], r["test"]): r for r in fresh["comparisons"]}
    for row in current["comparisons"]:
        key = row["route"], row["edit"], row["test"]
        if key not in rows or rows[key]["state"] != row["state"]:
            raise ValueError(f"the original observation did not repeat for {row['test']}")
    return rows


def _proof(result, current, fresh):
    rows = _same_experiment(current, fresh)
    recovered = set()
    for candidate in result["candidates"]:
        candidate["controls"] = {
            phase: [t["log"] for t in fresh[phase][candidate["test"]]["trials"]]
            for phase in ("original", "probed")
        }
        for target in candidate["targets"]:
            index = target["loss"]
            loss = result["losses"][index]
            route, edit = loss["current"]["route"], loss["current"]["edit"]
            row = rows[route, edit, candidate["test"]]
            target["assessment"] = row["node"]
            target["logs"] = [t["log"] for t in row["trials"]]
            target["state"] = row["state"]
            if row["state"] == "detected":
                trial = row["trials"][0]
                if (trial["line"], trial["column"]) != (target["line"], target["column"]):
                    target["state"] = "different_assertion"
                else:
                    recovered.add(index)
    result["recovered"] = sorted(recovered)
    return (len(recovered) == len(result["losses"]) and fresh["exit_code"] == 0
            and all(t["state"] == "detected" for c in result["candidates"] for t in c["targets"]))


def _control_failures(candidates, report):
    """Distinguish a repeated disagreement on the original build from a crash or a timeout."""
    for candidate in candidates:
        runs = report["original"].get(candidate["test"], {}).get("trials", [])
        if len(runs) != 2 or not all(t["state"] == "assertion" and not t["hits"] for t in runs):
            continue
        first, second = runs
        if any(first[k] != second[k] for k in ("line", "column", "message")):
            continue
        if any(first["line"] == t["line"] and first["column"] == t["column"] for t in candidate["targets"]):
            yield dict(test=candidate["test"], path=candidate["path"], line=first["line"], column=first["column"],
                       message=first["message"], logs=[t["log"] for t in runs])


def _record(result, fresh, folder):
    graph = pygrap.IndexedKnowledgeGraph(str(folder / "graph"))
    for candidate in result["candidates"]:
        node = candidate["node"] = graph.add_node(candidate["test"], "VerificationRepair")
        test = fresh["nodes"]["tests"][candidate["test"]]
        graph.add_edge(node, test, 1.0, {"role": "candidate", "kind": candidate["kind"]})
        for target in candidate["targets"]:
            loss = result["losses"][target["loss"]]
            graph.add_edge(node, target["assessment"], 1.0, {
                "role": "recovers", "requirement": loss["requirement"],
                "edit": loss["current"]["edit"], "route": loss["current"]["route"],
                "prior_test": candidate["source_test"], "current_report": result["current_sha256"],
            })
    graph.save()


def _finish(result, state, code, message):
    return dict(result, state=state, exit_code=code, message=message)


def repair(project, profile, baseline, current, folder, *, reference=None, ref=None, template=None, timeout=10):
    """Use archived results for selection only. Source bytes always come from local inputs."""
    if project.revision != current["revision"] or project.package != current["project"]:
        raise ValueError("the current campaign does not match the project snapshot. Rerun impact first")
    links, source = load_links(project, profile)
    if source["sha256"] != current["profile"]["sha256"]:
        raise ValueError("the current campaign was measured with a different profile")
    history = compare(baseline, current)
    losses = [c for c in history["checks"] if c["state"] == "lost"]
    result = dict(version=1, project=project.package, revision=project.revision, profile=source,
                  baseline_sha256=baseline["report_sha256"], current_sha256=current["report_sha256"],
                  losses=losses, summary=history["summary"], candidates=[], skipped=[], recovered=[])
    if history["exit_code"] == 2:
        return _finish(result, "review", 2, "Resolve incomparable checks before generating tests.")
    if not losses:
        return _finish(result, "no_loss", 0, "All protected detections are present. No repair is needed.")

    if reference is not None:
        trusted = CargoProject(reference)
        if trusted.package != project.package:
            raise ValueError("the reference checkout belongs to another package")
        result["reference_revision"] = trusted.revision
    elif ref:
        result["reference_commit"] = project.commit(ref)

    def read_source(path):
        if reference is not None and path in trusted.files:
            return trusted.files[path]
        if ref:
            return project.committed_source(result["reference_commit"], path)
        raise ValueError("supply the trusted baseline test source with --reference or --ref")

    candidates, skipped, missing = propose(project, baseline, losses, read_source)
    result.update(candidates=candidates, skipped=skipped, missing=missing)
    if missing:
        for candidate in candidates:
            candidate.pop("offset", None)
            candidate.pop("ordinals")
        return _finish(result, "unavailable", 1, "The available sources cannot cover every lost detection.")
    patched, new_profile, replacements = materialize(project, links, candidates, losses)
    result["candidate_revision"] = patched.revision
    result["changed_files"] = {p: dict(before=project.hashes[p], after=patched.hashes[p]) for p in replacements}
    if template is None:
        return _finish(result, "preview", 0, "Preview only. No Cargo build, test execution or recommendation.")

    changes = regression_scope(baseline, patched)
    if changes["functions"].keys() != current["changes"]["functions"].keys():
        return _finish(result, "review", 2, "Recheck the current checkout using the same baseline function scope.")
    output = folder / "verification"
    with TemporaryDirectory() as tmp:
        new_links = Path(tmp) / "verified-profile.json"
        save(new_links, new_profile)
        profile_data = new_links.read_bytes()
        report = campaign(patched, new_links, changes, output, limit=len(current["edits"]),
                          timeout=timeout, template=template, previous=baseline, select=False)
    result["verification"] = "verification/review.html"
    if report["exit_code"] == 2:
        if failures := list(_control_failures(candidates, report)):
            result["control_failures"] = failures
            return _finish(result, "conflict", 2, "A recovered assertion already fails twice on the original build. "
                           "Review the implementation and expected value before adopting this test.")
        return _finish(result, "incomplete", 2, report.get("blocked") or "Verification needs review.")
    fresh = read_campaign(output)
    result["verification_sha256"] = fresh["report_sha256"]
    if fresh["revision"] != patched.revision or fresh["profile"]["sha256"] != digest(profile_data):
        raise ValueError("verification inputs do not match the proposed repair")
    try:
        proven = _proof(result, current, fresh)
    except ValueError as exc:
        return _finish(result, "incomplete", 2, str(exc))
    if not proven:
        return _finish(result, "unrecovered", 1, "The proposed tests did not reproduce every expected detection.")
    if (CargoProject(project.root).revision != project.revision
            or digest(profile.read_bytes()) != source["sha256"]):
        raise ValueError("the working tree or profile changed during verification")

    patch = _patch(project, replacements)
    _record(result, fresh, output)
    if patch:
        (folder / "verified.patch").write_bytes(patch)
        result["patch_sha256"] = digest(patch)
    (folder / "verified-profile.json").write_bytes(profile_data)
    result["profile_sha256"] = digest(profile_data)
    return _finish(result, "verified", 0, "All lost detections were reproduced at the intended assertions.")
