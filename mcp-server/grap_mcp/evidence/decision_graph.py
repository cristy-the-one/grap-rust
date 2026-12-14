"""Keep observations, conditional predictions and controlled pairs distinct in Grap."""


def record(graph, report):
    spec = report["spec"]
    question = graph.add_node(spec["question"], "DecisionQuestion")
    cases, checks, models, observations = {}, {}, {}, {}
    sources = {f["id"]: graph.add_node(f["sha256"], "DecisionSource") for f in report["sources"]}
    graph.add_edge(question, sources["question"], 1.0, dict(role="specified_by", state=report["state"]))
    for key in spec["cases"]:
        cases[key] = graph.add_node(key, "DecisionCase")
        graph.add_edge(question, cases[key], 1.0, dict(role="considers"))
    for name, answers in spec.get("models", {}).items():
        node = models[name] = graph.add_node(name, "DecisionModel")
        graph.add_edge(question, node, 1.0, dict(role="hypothesis", survives=name in report["survivors"]))
        for key, value in answers.items():
            graph.add_edge(node, cases[key], 1.0, dict(role="predicts", answer=value))
    for row in report["observations"]:
        key, value = row["case"], row["answer"]
        ref = f'{row["file"]}/{row["line"]}'
        node = observations[ref] = graph.add_node(f'{ref} · {row["source"]}', "DecisionObservation")
        graph.add_edge(node, sources[row["file"]], 1.0, dict(role="recorded_in", line=str(row["line"])))
        if value is None:
            graph.add_edge(cases[key], node, 1.0, dict(role="inconclusive"))
            continue
        graph.add_edge(cases[key], node, 1.0, dict(role="measured_by", answer=value))
        for name, model in models.items():
            if spec["models"][name][key] != value:
                graph.add_edge(model, node, 1.0, dict(role="contradicted_by", name=key))
    for i, row in enumerate(report["checks"], 1):
        node = checks[str(i)] = graph.add_node(f'{i} · {row["base"]} → {row["edit"]}', "DecisionCheck")
        graph.add_edge(question, node, 1.0, dict(role="compares", field=row["field"], effect=row["effect"],
                                                basis=row["basis"], verdict=row["verdict"]))
        graph.add_edge(node, cases[row["base"]], 1.0, dict(role="starts_at"))
        graph.add_edge(node, cases[row["edit"]], 1.0, dict(role="edits_to"))
        for key in row["support"]:
            graph.add_edge(node, cases[key], 1.0, dict(role="supported_by", name=key))
    if report.get("plan", {}).get("state") == "optimal":
        root = report["plan"]["tree"]
        graph.add_edge(question, cases[root["case"]], 1.0, dict(role="measure_next", cost=str(root["cost"])))
    graph.save()
    return dict(question=question, sources=sources, cases=cases, checks=checks, models=models,
                observations=observations)
