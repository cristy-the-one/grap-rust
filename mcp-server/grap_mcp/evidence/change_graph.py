"""Link the chosen change points to raw calibration and later measurements."""

import json


def record(graph, report, journal):
    root = graph.add_node(report["question"], "ChangeStudy")
    index = dict(study=root, changes=[], runs={})
    example = report["example"]
    excluded = set(example["excluded"])
    cited = excluded | {s for pair in example["contrasts"] for s in pair["sources"]}
    for run in [*journal["baseline"]["runs"], *report["history"]]:
        source = run["source"]
        if "number" not in run and source not in cited:
            continue
        node = index["runs"][source] = graph.add_node(source, "ResetRun")
        metadata = dict(role="calibration", inputs=json.dumps(run["inputs"]), outputs=json.dumps(run["outputs"]))
        if "number" in run:
            metadata.update(role="observed", number=run["number"], forecast=json.dumps(run["forecast"]))
            if miss := run.get("mismatch"):
                graph.add_edge(root, node, 1.0, dict(role="disagrees_at", **miss))
        graph.add_edge(root, node, 1.0, metadata)
        if source in excluded:
            graph.add_edge(root, node, 1.0, dict(role="example_exclusion"))
    for i, pair in enumerate(example["contrasts"]):
        node = graph.add_node(f"Change {i + 1}", "ChangePoint")
        index["changes"].append(node)
        graph.add_edge(root, node, 1.0, dict(role="example_change", after=example["cuts"][i],
                                             possible_after=json.dumps(report["boundaries"][i])))
        for side, source, value in zip(("before", "after"), pair["sources"], pair["outputs"], strict=True):
            graph.add_edge(node, index["runs"][source], 1.0, dict(role="contrasts", side=side,
                           inputs=json.dumps(pair["inputs"]), step=len(pair["inputs"]), output=value))
    graph.save()
    return index
