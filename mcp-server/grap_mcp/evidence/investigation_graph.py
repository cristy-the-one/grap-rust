"""Link each prediction set to its observations and any revision that followed."""

import json


def record(graph, report, journal):
    root = graph.add_node(report["question"], "Investigation")
    index = dict(study=root, generations={}, rounds=[], observations=[])
    predictions = {}
    groups = [list(journal["spec"].get("models", {}))]
    groups.extend([p["id"] for p in g["proposals"]] for g in report["generations"])
    for number, models in enumerate(groups):
        node = graph.add_node(f"Generation {number}", "InvestigationGeneration")
        index["generations"][str(number)] = node
        graph.add_edge(root, node, 1.0, dict(role="considers", generation=number))
        for name in models:
            proposal = graph.add_node(f"G{number} / {name}", "DecisionModel")
            predictions[number, name] = proposal
            graph.add_edge(node, proposal, 1.0, dict(role="includes", model=name))
    rows = [*journal["initial"], *(h["reading"] for h in report["history"])]
    modeled, by_case = [], {}
    if "invention" in report:
        index.update(experiments={}, boundaries=[])
    for pos, row in enumerate(rows):
        observed = graph.add_node(f'{row["case"]} / {row["source"]}', "DecisionObservation")
        index["observations"].append(observed)
        by_case.setdefault(row["case"], []).append(observed)
        graph.add_edge(root, observed, 1.0, dict(role="observed", case=row["case"],
                                                 answer=json.dumps(row["answer"])))
        i = pos - len(journal["initial"])
        if i < 0 or not report["history"][i].get("direct_only"):
            modeled.append(observed)
        if i < 0:
            continue
        step = report["history"][i]
        n = step["generation"]
        node = graph.add_node(step["request"]["id"], "InvestigationRound")
        index["rounds"].append(node)
        graph.add_edge(index["generations"][str(n)], node, 1.0, dict(role="tested_by", number=i + 1,
                                                                     purpose=step["purpose"], cost=step["cost"]))
        graph.add_edge(node, observed, 1.0, dict(role="result"))
        if step["case"] not in journal["spec"]["cases"]:
            key = step["case"]
            if key not in index["experiments"]:
                inputs = json.dumps(step["request"]["inputs"], sort_keys=True)
                probe = index["experiments"][key] = graph.add_node(inputs, "ExperimentInput")
                graph.add_edge(root, probe, 1.0, dict(role="invented", case=key))
            graph.add_edge(index["experiments"][key], node, 1.0, dict(role="requested_in"))
        for name, answers in step["forecast"].items():
            graph.add_edge(predictions[n, name], node, 1.0, dict(role="predicted", answers=json.dumps(answers),
                                                                 survives=name in step["survivors"]))
        if step["forecast"] and not step["survivors"]:
            graph.add_edge(index["generations"][str(n)], observed, 1.0, dict(role="refuted_at"))
            if str(n + 1) in index["generations"]:
                graph.add_edge(observed, index["generations"][str(n + 1)], 1.0, dict(role="motivated"))
    # Each generation inherits the previous evidence prefix. Add each new reading only once.
    start = 0
    for i, generation in enumerate(report["generations"], 1):
        node = index["generations"][str(i)]
        graph.add_edge(node, index["generations"][str(i - 1)], 1.0, dict(role="supersedes"))
        for observed in modeled[start:generation["fit_count"]]:
            graph.add_edge(node, observed, 1.0, dict(role="learned_from"))
        start = generation["fit_count"]
    for result in report.get("invention", {}).get("boundaries", []):
        if result["state"] == "located":
            edge = graph.add_node(result["field"], "MeasuredBoundary")
            index["boundaries"].append(edge)
            graph.add_edge(root, edge, 1.0, dict(role="localized", step=str(result["step"])))
            for side in ("low", "high"):
                point = result[side]
                for observed in by_case[point["case"]]:
                    graph.add_edge(edge, observed, 1.0, dict(role="endpoint", side=side,
                                                            value=str(point["value"]), answer=point["answer"]))
    graph.save()
    return index
