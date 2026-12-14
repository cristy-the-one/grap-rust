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


def record_signals(graph, report):
    """Connect timing evidence to DBC definitions and capture rows, without a causal edge."""
    data, samples = report["recordings"], {}
    config = data["config"]
    index = dict(sources={}, signals={}, rules={}, experiments={})
    dbc = graph.add_node(data["dbc"]["sha256"], "CanDatabase")
    for alias, spec in config["signals"].items():
        node = index["signals"][alias] = graph.add_node(spec["signal"], "DbcSignal")
        graph.add_edge(dbc, node, 1.0, dict(role="defines", identifier=spec["identifier"],
                                             alias=alias, op=spec["op"], value=spec["value"]))
    for source in data["sources"]:
        index["sources"][source["id"]] = graph.add_node(source["sha256"], "Recording")
    for run in data["runs"]:
        capture = index["sources"][run["source"]]
        node = graph.add_node(run["id"], "RecordedRun")
        graph.add_edge(capture, node, 1.0, dict(role="contains", split=run["split"]))
        for alias, rows in run["samples"].items():
            for row in rows:
                name = f'{run["id"]} / line {row["line"]} / {alias}'
                sample = samples[run["id"], row["line"], alias] = graph.add_node(name, "SignalSample")
                graph.add_edge(node, sample, 1.0, dict(role="observed", us=str(row["us"]), line=row["line"]))
                graph.add_edge(sample, index["signals"][alias], 1.0,
                               dict(role="decoded_as", raw=str(row["raw"]), level=str(row["level"])))

    for rule in report["rules"]:
        key = rule["id"]
        node = index["rules"][key] = graph.add_node(rule["expression"], "SignalHypothesis")
        for alias in rule["inputs"]:
            graph.add_edge(node, index["signals"][alias], 1.0, dict(role="uses_input"))
        graph.add_edge(node, index["signals"]["response"], 1.0, dict(role="models_output"))
        for stage in ("fit", "holdout"):
            score = report.get(stage, {}).get("scores", {}).get(key)
            if score is None:
                continue
            for i, row in enumerate([*score["counterexamples"], *score.get("replay", {}).get("examples", [])]):
                role = "contradicted_by" if "excluded_us" in row else "supported_by"
                edge = dict(role=role, split=stage, delay_us=str(row["delay_us"]), prediction=row["predicted"])
                if role == "contradicted_by":
                    edge.update(low_us=str(row["excluded_us"][0]), high_us=str(row["excluded_us"][1]))
                witness = graph.add_node(f"{key} / {stage} / {i}", "DelayComparison")
                graph.add_edge(node, witness, 1.0, edge)
                observed = samples[row["run"], row["line"], "response"]
                graph.add_edge(witness, observed, 1.0, dict(role="observed_at", value=row["observed"]))
                for ref in row["inputs"]:
                    for line in ref["lines"]:
                        before = samples[row["run"], line, ref["signal"]]
                        graph.add_edge(witness, before, 1.0, dict(role="uses_sample", known=ref["level"] is not None))

    for trial in report["experiments"]:
        node = index["experiments"][trial["id"]] = graph.add_node(trial["id"], "SignalExperiment")
        for key, value in trial["predicted"].items():
            graph.add_edge(index["rules"][key], node, 1.0, dict(role="predicts", value=value))
        for ref in report.get("holdout", {}).get("observations", {}).get(trial["id"], []):
            observed = samples[ref["run"], ref["line"], "response"]
            graph.add_edge(node, observed, 1.0, dict(role="observed_at", value=ref["observed"]))
    graph.save()
    return index
