"""Keep observations, conditional predictions and controlled pairs distinct in Grap."""

import json

from .decision_uncertainty import allowed


def _discovery(graph, report, index):
    discovery = report["discovery"]
    question, cases = index["question"], index["cases"]
    proposed = index["proposals"] = {}
    validation = report["observations"][discovery["fit_count"]:]
    for candidate in discovery.get("candidates", []):
        node = proposed[candidate["id"]] = graph.add_node(candidate["id"], "DecisionProposal")
        graph.add_edge(question, node, 1.0, dict(role="proposes", survives=candidate["survives"],
                                                faults=str(candidate["faults"])))
        for parent in sorted({rule["model"] for rule in candidate["rules"]}):
            graph.add_edge(node, index["models"][parent], 1.0, dict(role="revises"))
        for key, value in candidate["answers"].items():
            graph.add_edge(node, cases[key], 1.0, dict(role="forecasts", answer=value))
        for kind, positions in candidate["holdout"].items():
            if positions:
                row = validation[positions[0] - 1]
                obs = index["observations"][f'{row["file"]}/{row["line"]}']
                graph.add_edge(node, obs, 1.0, dict(role="holdout_example", outcome=kind,
                                                   count=str(len(positions))))
    if discovery.get("plan", {}).get("state") == "optimal":
        root = discovery["plan"]["steps"][0]
        graph.add_edge(question, cases[root["case"]], 1.0, dict(role="distinguish_next", cost=str(root["cost"])))
    if test := discovery.get("challenge"):
        graph.add_edge(question, cases[test["case"]], 1.0, dict(role="challenge_next", answer=test["answer"]))


def record(graph, report):
    spec = report["spec"]
    settings = spec.get("uncertainty")
    question = graph.add_node(spec["question"], "DecisionQuestion")
    cases, checks, models, observations = {}, {}, {}, {}
    sources = {f["id"]: graph.add_node(f["sha256"], "DecisionSource") for f in report["sources"]}
    graph.add_edge(question, sources["question"], 1.0, dict(role="specified_by", state=report["state"]))
    if study := report.get("workloads"):
        for name, profile in study["profiles"].items():
            source = sources["question" if name == "nominal" else f"scenario.{name}"]
            graph.add_edge(question, source, 1.0, dict(role="tested_under", profile=name,
                                                       feasible=str(profile["feasible"])))
    for key in spec["cases"]:
        cases[key] = graph.add_node(key, "DecisionCase")
        graph.add_edge(question, cases[key], 1.0, dict(role="considers"))
    for name, answers in spec.get("models", {}).items():
        node = models[name] = graph.add_node(name, "DecisionModel")
        graph.add_edge(question, node, 1.0, dict(role="hypothesis", survives=name in report["survivors"]))
        for key in cases:
            values = allowed(answers.get(key), settings) if settings else [answers[key]]
            for value in values:
                graph.add_edge(node, cases[key], 1.0, dict(role="predicts", answer=value))
    for row in report["observations"]:
        key, value = row["case"], row["answer"]
        ref = f'{row["file"]}/{row["line"]}'
        node = observations[ref] = graph.add_node(f'{ref} · {row["source"]}', "DecisionObservation")
        graph.add_edge(node, sources[row["file"]], 1.0, dict(role="recorded_in", line=str(row["line"])))
        if value is None:
            graph.add_edge(cases[key], node, 1.0, dict(role="inconclusive"))
            continue
        if settings:
            options = allowed(value, settings)
            graph.add_edge(cases[key], node, 1.0, dict(role="bounded_by", source=row["source"],
                                                       answers=json.dumps(options)))
            for name, model in models.items():
                if set(options).isdisjoint(allowed(spec["models"][name].get(key), settings)):
                    graph.add_edge(model, node, 1.0, dict(role="disagrees_with", name=key))
            continue
        graph.add_edge(cases[key], node, 1.0, dict(role="measured_by", answer=value))
        for name, model in models.items():
            if spec["models"][name][key] != value:
                graph.add_edge(model, node, 1.0, dict(role="contradicted_by", name=key))
    for i, row in enumerate(report["checks"], 1):
        node = checks[str(i)] = graph.add_node(f'{i} · {row["base"]} → {row["edit"]}', "DecisionCheck")
        thresholds = {f"{effect}_faults": str(w["faults"]) for effect, w in row.get("witnesses", {}).items()}
        graph.add_edge(question, node, 1.0, dict(role="compares", field=row["field"], effect=row["effect"],
                                                basis=row["basis"], verdict=row["verdict"], **thresholds))
        graph.add_edge(node, cases[row["base"]], 1.0, dict(role="starts_at"))
        graph.add_edge(node, cases[row["edit"]], 1.0, dict(role="edits_to"))
        for key in row["support"]:
            graph.add_edge(node, cases[key], 1.0, dict(role="supported_by", name=key))
    if report.get("plan", {}).get("state") == "optimal":
        plan = report["plan"]
        root = plan["steps"][0] if "steps" in plan else plan["tree"]
        graph.add_edge(question, cases[root["case"]], 1.0, dict(role="measure_next", cost=str(root["cost"])))
    if report.get("verification", {}).get("state") == "optimal":
        root = report["verification"]["steps"][0]
        graph.add_edge(question, cases[root["case"]], 1.0, dict(role="verify_next", cost=str(root["cost"])))
    index = dict(question=question, sources=sources, cases=cases, checks=checks, models=models,
                 observations=observations)
    if "discovery" in report:
        _discovery(graph, report, index)
    graph.save()
    return index
