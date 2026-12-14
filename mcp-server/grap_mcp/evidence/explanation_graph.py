"""Link each proposed edit to its frozen forecasts and the subsequent measurements."""

import json


def record(graph, report, journal):
    root = graph.add_node(report["question"], "ChangeExplanation")
    index = dict(study=root, mechanisms={}, runs={})
    for candidate in report["candidates"]:
        name = candidate["id"]
        node = index["mechanisms"][name] = graph.add_node(name, "Mechanism")
        role = "survives" if name in report["survivors"] else "ruled_out"
        graph.add_edge(root, node, 1.0, dict(role=role, edit=json.dumps(candidate["edit"]),
                                             after=json.dumps(candidate["after"]), faults=candidate["faults"]))
    for trial in report["history"]:
        source = trial["source"]
        node = index["runs"][source] = graph.add_node(source, "ResetRun")
        graph.add_edge(root, node, 1.0, dict(role="observed", preparation=trial["preparation"], cost=trial["cost"],
                                             inputs=json.dumps(trial["inputs"]), outputs=json.dumps(trial["outputs"]),
                                             original=json.dumps(trial["original"])))
        for name, outputs in trial["predictions"].items():
            graph.add_edge(index["mechanisms"][name], node, 1.0, dict(role="predicts", outputs=json.dumps(outputs),
                                                                agrees=outputs == trial["outputs"]))
    graph.save()
    return index
