"""Confirm missing requirement cases on the exact implementations covered by proofs."""

from __future__ import annotations

from collections import defaultdict
import json

from . import adequacy_search, state_certificate, state_rust
from .cargo_laws import MAX_CASES, MAX_LAWS
from .cargo_project import digest
from .distinguish import alternatives, answer_law, observe_candidates, observe_original
from .impact_campaign import save
from .replay import _unique


def _recheck(suite, project, result, data, plan):
    proof = plan.get("proof", {})
    if plan["state"] != "verified" or proof.get("state") != "proved":
        raise ValueError("uncertified controller in adequacy search")
    raw = (suite.evidence / proof["certificate"]).read_bytes()
    source = (suite.evidence / plan["source"]).read_bytes()
    patch = (suite.evidence / plan["patch"]).read_bytes()
    expected = (proof["sha256"], plan["source_sha256"], plan["patch_sha256"])
    if (digest(raw), digest(source), digest(patch)) != expected:
        raise ValueError("a certified artifact changed before comparison")
    doc = json.loads(raw, object_pairs_hook=_unique)
    state_certificate.check(doc, project, suite.laws, result["rules"], result["profile"], source, patch)
    if doc["function"] != data["function"] or doc["controller"] != state_certificate.program(plan):
        raise ValueError("the certificate covers a different controller")
    return doc


def _word(probe):
    return " -> ".join(f'{r["event"]}@{r["us"]}' for r in [*probe["history"], probe])


def _answers(suite, project, law, probes, questions, folder):
    """Export a joint alternative only for a complete vector observed on one design."""
    groups = defaultdict(list)
    for rows in zip(*(p["responses"] for p in probes), strict=True):
        groups[tuple(r["actual"] for r in rows)].append(rows[0]["rank"])
    cases = sum(len(v["cases"]) for v in suite.laws.values()) + len(probes)
    combined = len(suite.laws) + len(probes) <= MAX_LAWS and cases <= MAX_CASES
    answers = []
    for values, ranks in groups.items():
        answer = dict(values=list(values), ranks=ranks)
        if combined:
            if len(probes) == 1:
                item = next(o for o in questions[0]["alternatives"] if o["value"] == values[0])
                answer.update(law=item["law"], sha256=item["sha256"], cases=cases)
            else:
                rules = [v["definition"] for v in suite.laws.values()]
                for probe, value in zip(probes, values):
                    rules.append(answer_law(law, probe["history"], probe, value, suite.laws))
                path = folder / f'answers-{ranks[0]}.json'
                save(path, dict(version=1, project=project.package, laws=rules))
                answer.update(law=path.relative_to(suite.evidence).as_posix(), sha256=digest(path.read_bytes()),
                              cases=cases)
        answers.append(answer)
    return answers


def assess(suite, project, result, data, layout, plans, folder, *, interview=None):
    """A failed experiment leaves the original verdict and every proof intact."""
    trial = data["adequacy"]
    trial["state"] = "incomplete"
    laws = [suite.laws[k] for k in data["laws"]]
    target = laws[0] if interview is None else suite.laws[interview["law"]]
    try:
        for plan in plans:
            _recheck(suite, project, result, data, plan)
        trial.update(adequacy_search.search(laws, plans, trial["depth"], interview=interview))
        if trial["state"] != "predicted":
            return
        trial["state"] = "incomplete"
        observe_candidates(suite, project, target, data["path"], [], plans, folder, trial,
                           lambda base, plan: state_rust.implement(base, data["function"], layout, plan))
        for probe in trial["probes"]:
            expected = list(zip(trial["ranks"], probe["predicted"]))
            if [(r["rank"], r.get("actual")) for r in probe["responses"]] != expected:
                raise ValueError("the two Rust runs did not confirm every predicted response")
        questions = []
        for probe in trial["probes"]:
            prompt = (f'From startup, is {_word(probe)} (us) permitted? '
                      f'What must {probe["event"]} return after {probe["after_us"]} us?')
            questions.append(alternatives(suite, project, target, probe["history"], probe, folder, prompt))
        answers = _answers(suite, project, target, trial["probes"], questions, folder)
        trial.update(state="confirmed", questions=questions, answers=answers)
        observe_original(suite, project, folder / "original", trial)
        original = trial["original"]
        if original["state"] == "measured":
            original["matches"] = [rank for a in answers if a["values"] == original["values"] for rank in a["ranks"]]
    except (ValueError, OSError) as exc:
        trial.update(state="incomplete", reason=str(exc))


def record(graph, result, data):
    trial = data.get("adequacy", {})
    if trial.get("state") != "confirmed":
        return
    candidates = {p["rank"]: p["node"] for p in data["candidates"]}
    original = trial["original"]
    if original["state"] == "measured":
        original["node"] = graph.add_node(data["function"], "OriginalImplementation")
    for probe in trial["probes"]:
        question = probe["node"] = graph.add_node(_word(probe), "RequirementQuestion")
        for key in data["laws"]:
            graph.add_edge(result["laws"][key]["node"], question, 1.0,
                           dict(role="outside_model", depth=trial["depth"], test=probe["test"],
                                source=trial["source"], source_sha256=trial["source_sha256"]))
        for row in probe["responses"]:
            graph.add_edge(question, candidates[row["rank"]], 1.0,
                           dict(role="observed_on", actual=row["actual"], log=row["logs"][0],
                                repeat=row["logs"][1]))
        if "node" in original:
            row = original["responses"][probe["number"] - 1]
            graph.add_edge(question, original["node"], 1.0,
                           dict(role="observed_original", actual=row["actual"], log=row["logs"][0],
                                repeat=row["logs"][1], source_sha256=data["original_sha256"]))
