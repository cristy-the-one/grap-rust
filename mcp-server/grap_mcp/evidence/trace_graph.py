"""Optional native graph projection of an observation report. Hypotheses stay separate from proofs."""

from hashlib import sha256
import json

from . import hidden, state_certificate


def record(graph, report):
    index = dict(sources={}, candidates={}, conflicts=[], experiments=[])
    sources, rows, models = index["sources"], {}, index["candidates"]
    for file in report["recordings"]["sources"]:
        sources[file["id"]] = graph.add_node(file["sha256"], "Recording")
    for run in report["recordings"]["runs"]:
        node = graph.add_node(run["id"], "RecordedRun")
        graph.add_edge(sources[run["source"]], node, 1.0, dict(role="contains", split=run["split"]))
        for i, step in enumerate(run["steps"], 1):
            row = graph.add_node(f'{run["id"]} / line {step["line"]}', "RecordedObservation")
            rows[run["id"], step["line"]] = row
            graph.add_edge(node, row, 1.0, dict(role="observed", step=i, event=step["event"],
                                               us=str(step["us"]), output=step["output"], line=step["line"]))

    def support(node, ref, role, **extra):
        graph.add_edge(node, rows[ref["run"], ref["line"]], 1.0, dict(role=role, output=ref["output"], **extra))

    for i, group in enumerate(report["conflicts"], 1):
        node = graph.add_node(f"Disagreement {i}", "TraceConflict")
        index["conflicts"].append(node)
        for ref in group["rows"]:
            support(node, ref, "disagrees_at")

    fit, test = report["fit"], report.get("holdout", {})
    for plan in fit["candidates"]:
        code = json.dumps(state_certificate.program(plan), sort_keys=True).encode()
        digest = sha256(code).hexdigest()
        node = models[str(plan["rank"])] = graph.add_node(digest, "ControllerHypothesis")
        for file in report["recordings"]["sources"]:
            if file["split"] == "train":
                graph.add_edge(node, sources[file["id"]], 1.0, dict(role="learned_from"))
        pairs = hidden.record(graph, node, digest, plan, plan["distinctions"])
        for pair, witnesses in zip(pairs, plan["witnesses"], strict=True):
            for side, ref in enumerate(witnesses):
                support(pair, ref, "witnessed_at", side=side)
    for result in test.get("scores", []):
        node = models[str(result["rank"])]
        for row in result["failures"]:
            if row["predicted"] is None:
                support(node, row, "unknown_input")
            else:
                support(node, row, "refuted_at", predicted=row["predicted"])
    for i, question in enumerate(fit.get("experiments", {}).get("probes", [])):
        node = graph.add_node(f"Experiment {i + 1}", "TraceExperiment")
        index["experiments"].append(node)
        for trace in question["state_trace"]:
            graph.add_edge(models[str(trace["rank"])], node, 1.0, dict(role="predicts", output=trace["result"]))
        if test:
            for ref in test["experiments"][i]:
                support(node, ref, "observed_at")
    graph.save()
    return index
