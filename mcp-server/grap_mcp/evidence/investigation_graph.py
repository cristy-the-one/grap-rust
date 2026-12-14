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
    for pos, row in enumerate(report["assessment"]["observations"]):
        observed = graph.add_node(f'{row["case"]} / {row["source"]}', "DecisionObservation")
        index["observations"].append(observed)
        graph.add_edge(root, observed, 1.0, dict(role="observed", case=row["case"],
                                                 answer=json.dumps(row["answer"])))
        i = pos - len(journal["initial"])
        if i < 0:
            continue
        step = report["history"][i]
        n = step["generation"]
        node = graph.add_node(step["request"]["id"], "InvestigationRound")
        index["rounds"].append(node)
        graph.add_edge(index["generations"][str(n)], node, 1.0, dict(role="tested_by", number=i + 1,
                                                                     purpose=step["purpose"], cost=step["cost"]))
        graph.add_edge(node, observed, 1.0, dict(role="result"))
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
        for observed in index["observations"][start:generation["fit_count"]]:
            graph.add_edge(node, observed, 1.0, dict(role="learned_from"))
        start = generation["fit_count"]
    graph.save()
    return index
