"""Keep hypothetical states, measured histories and separating continuations traceable."""

import json


def record(graph, report, journal):
    root = graph.add_node(report["question"], "Identification")
    index = dict(study=root, states=[], distinctions=[], runs={})
    for run in [*journal["initial"], *report["history"]]:
        source = run["source"]
        node = index["runs"][source] = graph.add_node(source, "ResetRun")
        metadata = dict(role="observed", inputs=json.dumps(run["inputs"]), outputs=json.dumps(run["outputs"]))
        if "purpose" in run:
            metadata.update(purpose=run["purpose"], cost=run["cost"])
        if "forecast" in run:
            metadata.update(forecast=json.dumps(run["forecast"]))
        if "predictions" in run:
            metadata.update(alternatives=json.dumps(run["alternatives"]), predictions=json.dumps(run["predictions"]))
        graph.add_edge(root, node, 1.0, metadata)
        if source in report.get("excluded_sources", ()):
            graph.add_edge(root, node, 1.0, dict(role="excluded"))
        elif "mismatch" in run:
            role = "disagrees_at" if "resets" in report else "refuted_at"
            graph.add_edge(root, node, 1.0, dict(role=role, **run["mismatch"]))
        if "counterexample_source" in run:
            graph.add_edge(index["runs"][run["counterexample_source"]], node, 1.0, dict(role="motivated"))
    if "conflict" in report:
        conflict = report["conflict"]
        for source in dict.fromkeys(s for c in conflict.get("conflicts", [conflict]) for s in c["sources"]):
            graph.add_edge(root, index["runs"][source], 1.0, dict(role="disagrees_at"))
    for key, finding in report.get("resets", {}).items():
        node = graph.add_node(key, "ResetFinding")
        index.setdefault("resets", {})[key] = node
        graph.add_edge(root, node, 1.0, dict(role="tests_restart", effect=finding["effect"]))
        if witness := finding.get("witness"):
            for arm in witness["arms"]:
                for i, source in enumerate(arm["sources"]):
                    at = arm["steps"][i] if "steps" in arm else len(arm["before"]) + 1 + len(witness["suffix"])
                    graph.add_edge(node, index["runs"][source], 1.0, dict(role="supported_by", step=at,
                                   output=arm["output"], suffix=json.dumps(witness["suffix"])))
    states = index["states"]
    for i, prefix in enumerate(report.get("access", [])):
        node = graph.add_node(f"S{i}", "IdentifiedState")
        states.append(node)
        graph.add_edge(root, node, 1.0, dict(role="reaches", inputs=json.dumps(prefix)))
    for pair in report.get("distinctions", []):
        a, b = pair["states"]
        node = graph.add_node(f"S{a} / S{b}", "StateDistinction")
        index["distinctions"].append(node)
        graph.add_edge(root, node, 1.0, dict(role="distinguishes", suffix=json.dumps(pair["suffix"])))
        for i, source, value in zip(pair["states"], pair["sources"], pair["outputs"], strict=True):
            graph.add_edge(states[i], node, 1.0, dict(role="separated_by"))
            graph.add_edge(node, index["runs"][source], 1.0, dict(role="witnessed_at", state=i, output=value,
                                                                step=len(report["access"][i]) + len(pair["suffix"])))
    for i, row in enumerate(report.get("model", [])):
        for key, edge in row.items():
            graph.add_edge(states[i], states[edge["to"]], 1.0, dict(role="transition", symbol=key,
                                                                   output=edge["output"], **report["inputs"][key]))
    graph.save()
    return index
