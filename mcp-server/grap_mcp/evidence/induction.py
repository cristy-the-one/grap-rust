"""Induce reviewable hypotheses from a sealed interview round without changing it."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

import pygrap

from . import induction_models, induction_probes, induction_search
from .cargo_impact import load_links
from .impact_campaign import save
from .induction_review import render_induction


def _record(result, folder):
    """Trace each rule to its answers, proofs and new observations."""
    graph = pygrap.IndexedKnowledgeGraph(str(folder))
    decisions = {r["round"]: graph.add_node(r["key"], "RequirementDecision") for r in result["answers"]}
    proofs = {plan["rank"]: graph.add_node(plan["proof_sha256"], "VerificationCertificate")
              for plan in result["designs"]}
    for p in result["probes"]:
        label = " -> ".join(f'{r["event"]}@{r["us"]}' for r in [*p["history"], p])
        p["node"] = graph.add_node(label, "RequirementProbe")
        for r in p.get("responses", []):
            if "actual" in r:
                graph.add_edge(p["node"], proofs[r["rank"]], 1.0,
                               dict(role="observed_on", actual=r["actual"], log=r["logs"][0], repeat=r["logs"][1]))
    for claim in result["claims"]:
        node = claim["node"] = graph.add_node(f'H{claim["number"]}', "ResponseHypothesis")
        for n in claim["rounds"]:
            graph.add_edge(node, decisions[n], 1.0, dict(role="based_on", round=n))
        if w := claim.get("witness"):
            probe = result["probes"][w["probe"] - 1]
            graph.add_edge(node, probe["node"], 1.0, dict(role="counterexample", expected=w["expected"],
                                                          actual=w["actual"], rank=w["rank"]))
    for rule in result["rules"]:
        node = rule["node"] = graph.add_node(f'R{rule["number"]}', "InducedRule")
        graph.add_edge(node, result["claims"][rule["claim"] - 1]["node"], 1.0,
                       dict(role="derived_from", status=rule["state"], lo=str(rule["lo"]), hi=str(rule["hi"])))
        for rank, proof in proofs.items():
            graph.add_edge(node, proof, 1.0, dict(role="checked_against", rank=rank))
        for n in rule["probes"]:
            graph.add_edge(node, result["probes"][n - 1]["node"], 1.0, dict(role="challenged_by"))
    graph.save()


def _analyze(session, number, folder, run, timeout):
    row = session.rounds[number - 1]
    suite, report, origin, answers = induction_models.inputs(session, number, folder, timeout)
    plans, layout, path, laws = induction_models.controllers(session, number, suite, report, origin)
    law = suite.laws[session.context["law"]]
    result = induction_search.induce(law["model"], plans, answers, row["excluded"])
    result.update(version=1, state="modeled", project=session.project.package, revision=session.project.revision,
                  method=law["function"], law=session.context["law"], round=number, seal=row["seal"],
                  rules_sha256=report["rules"]["sha256"], profile_sha256=report["profile"]["sha256"],
                  labels=law["model"].get("observations", {}), excluded=row["excluded"],
                  answers=[dict(round=i, key=session.rounds[i - 1]["key"], value=steps[-1]["expect"],
                                law=session.rounds[i]["decision"]["law"]) for i, steps in answers])
    induction_probes.challenges(result, law, laws, plans, answers, row["excluded"], session.context["depth"])
    for plan in plans:
        del plan["regions"]
    result["designs"] = plans
    if run:
        try:
            induction_models.verify_builds(session.project, suite, law["function"], layout, path, plans)
            links, _ = load_links(session.project, session.profile)
            induction_probes.confirm(session.project, suite, links, law, plans, layout, path, result)
            result["state"] = "measured"
        except (ValueError, OSError) as exc:
            result.update(state="incomplete", reason=str(exc))
    _record(result, folder / "evidence/graph")
    return result


def induce(session, destination, *, number=None, run=False, timeout=10):
    """A later answer cannot influence an experiment on an earlier round."""
    number = len(session.rounds) if number is None else number
    if type(number) is not int or not 1 <= number <= len(session.rounds):
        raise ValueError("select an existing interview round")
    if not any("law" in r["decision"] for r in session.rounds[1:number]):
        raise ValueError("at least one numeric answer is needed for induction")
    row = session.rounds[number - 1]
    if not row["designs"] or row["state"] == "incomplete":
        raise ValueError("the round has no usable set of certified designs")
    destination = destination.resolve()
    if destination.exists() or destination.is_relative_to(session.root):
        raise ValueError("use a new output directory outside the interview")
    session.project.check_evidence_dir(destination)
    session._check_inputs()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent, prefix="inducing-") as work:
        folder = Path(work) / "result"
        folder.mkdir()
        result = _analyze(session, number, folder, run, timeout)
        save(folder / "induction.json", result)
        (folder / "index.html").write_text(render_induction(result), encoding="utf-8", newline="")
        folder.rename(destination)
    return result
