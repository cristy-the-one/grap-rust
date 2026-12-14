"""Optional native graph projection of an observation report. Hypotheses stay separate from proofs."""

from hashlib import sha256
import json

from . import hidden, state_certificate


def _recordings(graph, report):
    sources, rows, runs = {}, {}, {}
    for file in report["recordings"]["sources"]:
        sources[file["id"]] = graph.add_node(file["sha256"], "Recording")
    for run in report["recordings"]["runs"]:
        node = graph.add_node(run["id"], "RecordedRun")
        runs[run["id"]] = node
        graph.add_edge(sources[run["source"]], node, 1.0, dict(role="contains", split=run["split"]))
        for i, step in enumerate(run["steps"], 1):
            row = graph.add_node(f'{run["id"]} / line {step["line"]}', "RecordedObservation")
            rows[run["id"], step["line"]] = row
            graph.add_edge(node, row, 1.0, dict(role="observed", step=i, event=step["event"],
                                               us=str(step["us"]), output=step["output"], line=step["line"]))

    return sources, rows, runs


def record(graph, report):
    sources, rows, _ = _recordings(graph, report)
    models = {}
    index = dict(sources=sources, candidates=models, conflicts=[], experiments=[])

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


def _signal_nodes(graph, report):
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

    return index, samples


def record_signals(graph, report):
    """Connect timing evidence to DBC definitions and capture rows, without a causal edge."""
    index, samples = _signal_nodes(graph, report)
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


def _chain_source(us):
    return "reset" if us is None else str(us)


def record_chain(graph, report):
    """Keep actual signal samples separate from the inferred task and timing paths."""
    data = report["recordings"]
    config = data["config"]["chain"]
    index, samples = _signal_nodes(graph, report)
    profile = graph.add_node(data["profile"]["sha256"], "SignalProfile")
    for rule in report["rules"]:
        key = rule["id"]
        node = index["rules"][key] = graph.add_node(key, "TaskChain")
        graph.add_edge(node, profile, 1.0, dict(role="assumes"))
        graph.add_edge(node, index["signals"][config["input"]], 1.0, dict(role="samples_input"))
        stages = {}
        previous = None
        for stage in rule["stages"]:
            name = stage["name"]
            task = stages[name] = graph.add_node(f"{key} / {name}", "PeriodicTask")
            graph.add_edge(node, task, 1.0, dict(role="includes", period_us=str(stage["period_us"]),
                                                phase_us=str(stage["phase_us"])))
            if previous:
                a, b = previous["transfer_us"]
                policy = {k: str(v) for k, v in previous.get("delivery", {}).items()}
                graph.add_edge(stages[previous["name"]], task, 1.0,
                               dict(role="delivers_to", low_us=str(a), high_us=str(b), **policy))
            if stage["observe"]:
                graph.add_edge(task, index["signals"][stage["observe"]], 1.0, dict(role="visible_as"))
            previous = stage

        for split in ("fit", "holdout"):
            score = report.get(split, {}).get("scores", {}).get(key)
            if not score:
                continue
            for kind, refs in (("supported_by", score["examples"]), ("contradicted_by", [score.get("failure")]),
                               ("conflicts_with", [score.get("conflict")])):
                for ref in filter(None, refs):
                    run, line = ref["run"], ref["line"]
                    label = f"{key} / {run} / {line} / {ref['channel']}"
                    case = graph.add_node(label, "ChainComparison")
                    graph.add_edge(node, case, 1.0, dict(role=kind, split=split, source_us=_chain_source(ref["source_us"])))
                    graph.add_edge(case, samples[run, line, ref["channel"]], 1.0, dict(role="observed_at"))
                    for n in ref["input_lines"]:
                        graph.add_edge(case, samples[run, n, config["input"]], 1.0, dict(role="uses_sample"))
                    for role, path in (("sample_path", ref), ("step_response", ref.get("reaction"))):
                        if not path or not path["path"]:
                            continue
                        route = graph.add_node(f"{label} / {role}", "TaskTiming")
                        graph.add_edge(case, route, 1.0, dict(role=role, readout_us=str(path["readout_us"])))
                        for n in path.get("lines", []):
                            graph.add_edge(route, samples[run, n, config["input"]], 1.0, dict(role="step_evidence"))
                        for bound in path.get("constraints", []):
                            reading = samples[run, bound["line"], bound["channel"]]
                            graph.add_edge(route, reading, 1.0,
                                           dict(role="constrained_by", source_us=str(bound["source_us"])))
                        for hop in path["path"]:
                            attrs = dict(role="executes", us=str(hop["us"]))
                            if "wait_us" in hop:
                                attrs.update(wait_low=str(hop["wait_us"][0]), wait_high=str(hop["wait_us"][1]))
                            if "inbox" in hop:
                                attrs.update({k: str(v) for k, v in hop["inbox"].items()})
                            if "skipped" in hop:
                                attrs.update(skipped=hop["skipped"], refresh_us=str(hop["refresh_us"]))
                            graph.add_edge(route, stages[hop["stage"]], 1.0, attrs)

    for i, group in enumerate(report["plan"].get("endpoint", []), 1):
        if len(group) < 2:
            continue
        node = graph.add_node(f"Endpoint class {i}", "EndpointEquivalence")
        for key in group:
            graph.add_edge(index["rules"][key], node, 1.0, dict(role="same_endpoint"))
    for i, group in enumerate(report["plan"].get("startup_only", []), 1):
        node = graph.add_node(f"After startup {i}", "SteadyEndpointEquivalence")
        for key in group["rules"]:
            graph.add_edge(index["rules"][key], node, 1.0,
                           dict(role="same_after_startup", from_us=str(group["same_from_us"])))
    for experiment in report["plan"]["experiments"]:
        for test in experiment["readings"]:
            test_id = test["id"]
            trial = index["experiments"][test_id] = graph.add_node(test_id, "SignalExperiment")
            for key, value in test["predicted"].items():
                graph.add_edge(index["rules"][key], trial, 1.0, dict(role="predicts", value=value,
                                                                     source_us=_chain_source(test["sources"][key])))
            for row in report.get("holdout", {}).get("observations", {}).get(test_id, []):
                sample = samples[row["run"], row["line"], test["channel"]]
                graph.add_edge(trial, sample, 1.0, dict(role="observed_at", value=row["observed"]))
    if "what_if" in report:
        _record_changes(graph, report["what_if"], index, samples, config["input"])
    if "resources" in report:
        _record_schedules(graph, report["resources"], index)
    if "synthesis" in report:
        _record_synthesis(graph, report["synthesis"], index)
    graph.save()
    return index


def _record_changes(graph, study, index, samples, trigger):
    """Projections refer to fitted chains and recorded inputs, never to measured new outputs."""
    scenarios = index["scenarios"] = {}
    source = graph.add_node(study["source"]["sha256"], "ScenarioFile") if "source" in study else None
    for scenario in study["scenarios"]:
        name = scenario["name"]
        node = scenarios[name] = graph.add_node(name, "ChainChange")
        if source is not None:
            graph.add_edge(node, source, 1.0, dict(role="specified_by", state=scenario["state"],
                                                  shortlisted=name in study["shortlist"]))
        for i, case in enumerate(scenario["cases"], 1):
            trial = graph.add_node(f"{name} / {i}", "ProjectedTiming")
            attrs = dict(role="projects", state=case["state"])
            if case["state"] == "exact":
                attrs.update(before_max_us=str(case["before_us"][1]), after_max_us=str(case["after_us"][1]),
                             delta_min_us=str(case["delta_us"][0]), delta_max_us=str(case["delta_us"][1]))
            graph.add_edge(node, trial, 1.0, attrs)
            graph.add_edge(trial, index["rules"][case["chain"]], 1.0,
                           dict(role="uses_baseline", evidence=case["evidence"]))
            if replay := case.get("replay"):
                at = replay["onset_us"]
                for line in replay["input_lines"]:
                    graph.add_edge(trial, samples[replay["run"], line, trigger], 1.0,
                                   dict(role="replays_input", onset_us=str(at),
                                        before_us=str(replay["before_ticks"][-1] - at),
                                        after_us=str(replay["after_ticks"][-1] - at)))


def _schedule_node(graph, key, row):
    node = graph.add_node(key, "ResourceSchedule")
    jobs = {name: graph.add_node(f"{key} / {name}", "ScheduledJob") for name in row["jobs"]}
    for name, job in row["jobs"].items():
        attrs = {k: str(v) for k, v in job.items() if k not in ("interference_us", "timeline")}
        graph.add_edge(node, jobs[name], 1.0, dict(role="schedules", name=name, **attrs))
        for other, us in job.get("interference_us", {}).items():
            graph.add_edge(jobs[name], jobs[other], 1.0, dict(role="delayed_by", work_us=str(us)))
    return node


def _record_schedules(graph, study, index):
    """Keep assumed service times and competition distinct from captured signal frames."""
    nodes = index["schedules"] = {}
    source = graph.add_node(study["source"]["sha256"], "ResourceProfile") if "source" in study else None
    for key, row in study["schedules"].items():
        node = nodes[key] = _schedule_node(graph, key, row)
        if source is not None:
            graph.add_edge(node, source, 1.0, dict(role="assumes", state=row["state"]))
    for case in study.get("baseline", {}).get("cases", []):
        graph.add_edge(index["rules"][case["chain"]], nodes[case["schedule"]], 1.0, dict(role="scheduled_as"))
    for name, scenario in study["scenarios"].items():
        for case in scenario["cases"]:
            graph.add_edge(index["scenarios"][name], nodes[case["schedule"]], 1.0,
                           dict(role="scheduled_as", chain=case["chain"], state=scenario["state"],
                                shortlisted=name in study["shortlist"]))


def _record_synthesis(graph, study, index):
    """Keep proposals separate from observations, with paths to the surviving chains and edit checks."""
    digest = study.get("source", {}).get("sha256", "Architecture search")
    root = index["search"] = graph.add_node(digest, "DesignSearch")
    designs = index["designs"] = {}
    groups = {i: rank for rank, group in enumerate(study["frontier"], 1) for i in group}
    for row in study["designs"]:
        key = f'D{row["id"]}'
        node = designs[key] = graph.add_node(key, "ArchitectureDesign")
        attrs = dict(role="evaluates", state=row["state"])
        if row["id"] in groups:
            attrs["frontier_group"] = str(groups[row["id"]])
        for field in ("edits", "worst_us", "cpu_us_per_s", "bus_us_per_s", "detail"):
            if field in row:
                attrs[field] = str(row[field])
        graph.add_edge(root, node, 1.0, attrs)
        if "chain" in row:
            graph.add_edge(node, index["rules"][row["chain"]], 1.0, dict(role="fails_for", check=row["state"]))
    if choice := study.get("choice"):
        key = f'D{choice["id"]}'
        selected = designs[key]
        graph.add_edge(root, selected, 1.0, dict(role="selects", deadline_us=str(study["request"]["deadline_us"])))
        for edit in choice["changes"]:
            if i := edit.get("undo"):
                graph.add_edge(selected, designs[f"D{i}"], 1.0, dict(role="reverts_to", field=edit["key"],
                                                                     state=study["designs"][i - 1]["state"]))
        for i, case in enumerate(choice["cases"], 1):
            name = f"{key} / {i}"
            node = index["schedules"][name] = _schedule_node(graph, name, case["schedule"])
            attrs = dict(role="scheduled_as", chain=case["chain"], worst_us=str(case["schedule"]["range_us"][1]))
            if pair := case["comparison"]:
                attrs["delta_max_us"] = str(pair["delta_us"][1])
            graph.add_edge(selected, node, 1.0, attrs)
            graph.add_edge(node, index["rules"][case["chain"]], 1.0, dict(role="uses_baseline"))


def record_clock(graph, report):
    """Keep schedule hypotheses, observed transition brackets and illustrative ticks distinct."""
    data = report["recordings"]
    index, samples = _signal_nodes(graph, report)
    profile = graph.add_node(data["profile"]["sha256"], "SignalProfile")
    index["searches"] = {}
    for rule in report["rules"]:
        key = rule["id"]
        node = index["rules"][key] = graph.add_node(f'{key} / {rule["expression"]}', "ControllerHypothesis")
        graph.add_edge(node, profile, 1.0, dict(role="assumes"))
        graph.add_edge(node, index["signals"]["response"], 1.0, dict(role="models_output"))
    for stage in ("fit", "holdout"):
        if stage not in report:
            continue
        result = report[stage]
        root = index["searches"][stage] = graph.add_node(stage, "ClockSearch")
        graph.add_edge(root, profile, 1.0, dict(role="assumes", state=result["state"]))
        if bound := result["bound"]:
            proof = graph.add_node(f"{stage} / minimum deviation", "JitterBound")
            graph.add_edge(root, proof, 1.0, dict(role="bounded_by", minimum_us=str(bound["minimum_us"])))
        for i, edge in enumerate(result["edges"]):
            change = graph.add_node(f"{stage} / change {i + 1}", "ResponseChange")
            if bound and edge in (bound["early"], bound["late"]):
                graph.add_edge(proof, change, 1.0, dict(role="requires_update"))
            graph.add_edge(root, change, 1.0, dict(role="constrained_by", low_us=str(edge["low_us"]),
                                                   high_us=str(edge["high_us"])))
            for side in ("before", "after"):
                if edge[side] is not None:
                    row = samples[edge["run"], edge[side], "response"]
                    graph.add_edge(change, row, 1.0, dict(role="observed_at", side=side))
        for kind in ("envelope", "tight"):
            if kind not in result:
                continue
            for i, band in enumerate(result[kind]["bands"]):
                node = graph.add_node(f"{stage} / {kind} / band {i + 1}", "ClockBand")
                lo, hi = band["phase_us"]
                graph.add_edge(root, node, 1.0, dict(role="admits", scope=kind, period_us=str(band["period_us"]),
                                                     phase_low=str(lo), phase_high=str(hi), supported=band["supported"],
                                                     jitter_us=str(result[kind]["jitter_us"])))
                graph.add_edge(node, index["rules"][band["rule"]], 1.0, dict(role="uses_controller"))
        if example := result.get("example"):
            replay = graph.add_node(f"{stage} / example", "ClockReplay")
            graph.add_edge(root, replay, 1.0, dict(role="illustrated_by", period_us=str(example["period_us"]),
                                                   phase_us=str(example["phase_us"]), jitter_us=str(result["minimum_us"])))
            graph.add_edge(replay, index["rules"][example["rule"]], 1.0, dict(role="uses_controller"))
            for run in example["runs"]:
                key = run["run"]
                for line in run["initial_lines"]:
                    graph.add_edge(replay, samples[key, line, "response"], 1.0, dict(role="before_first_tick"))
                for i, tick in enumerate(run["ticks"]):
                    node = graph.add_node(f"{stage} / {key} / tick {i + 1}", "PossibleTick")
                    graph.add_edge(replay, node, 1.0, dict(role="illustrates", nominal_us=str(tick["nominal_us"]),
                                                           us=str(tick["us"]), event=tick["event"], output=tick["output"]))
                    for alias, lines in tick["inputs"].items():
                        for line in lines:
                            graph.add_edge(node, samples[key, line, alias], 1.0, dict(role="uses_sample"))
                    for line in tick["lines"]:
                        graph.add_edge(node, samples[key, line, "response"], 1.0, dict(role="checked_against"))
    probe = report["fit"]["probe"]
    if probe["state"] == "predicted":
        node = index["experiments"]["clock"] = graph.add_node("Period probe", "SignalExperiment")
        graph.add_edge(index["searches"]["fit"], node, 1.0, dict(role="proposes"))
        for i, pred in enumerate(probe["predictions"]):
            target = graph.add_node(f"Period range {i + 1}", "ClockPrediction")
            a, b = pred["period_us"]
            graph.add_edge(node, target, 1.0, dict(role="predicts", low_us=str(a), high_us=str(b), output=pred["output"]))
        for row in report.get("holdout", {}).get("observations", []):
            graph.add_edge(node, samples[row["run"], row["line"], "response"], 1.0,
                           dict(role="observed_at", value=row["observed"]))
    graph.save()
    return index


def record_memory(graph, report):
    """Keep predictions, sampled evidence and the full history leading to each decision separate."""
    from .signal_memory import controller

    index, samples = _signal_nodes(graph, report)
    data = report["recordings"]
    profile = graph.add_node(data["profile"]["sha256"], "SignalProfile")
    ticks = {}
    for run in report["schedules"]:
        key = run["id"]
        for i, tick in enumerate(run["ticks"], 1):
            node = ticks[key, i] = graph.add_node(f"{key} / tick {i}", "ControllerTick")
            graph.add_edge(node, profile, 1.0, dict(role="scheduled_by", us=str(tick["us"]),
                                                    events=",".join(tick["events"])))
            if i > 1:
                graph.add_edge(node, ticks[key, i - 1], 1.0, dict(role="previous_tick"))
            for name, lines in tick["inputs"].items():
                for line in lines:
                    graph.add_edge(node, samples[key, line, name], 1.0, dict(role="uses_sample"))
            for row in tick["responses"]:
                graph.add_edge(node, samples[key, row["line"], "response"], 1.0, dict(role="measured_at"))

    for rule in report["rules"]:
        key = rule["id"]
        node = index["rules"][key] = graph.add_node(f'{key} / {rule["expression"]}', "ControllerHypothesis")
        graph.add_edge(node, profile, 1.0, dict(role="assumes"))
        clock = data["config"]["memory"]
        for name in data["config"]["inputs"]:
            if name == clock["trigger"] or rule["cancel"]:
                graph.add_edge(node, index["signals"][name], 1.0, dict(role="uses_input"))
        graph.add_edge(node, index["signals"]["response"], 1.0, dict(role="models_output"))
        if key in report["fit"]["possible"] and report["search"]["state"] != "too_many":
            plan = controller(rule, data["config"]["memory"])
            digest = sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
            hidden.record(graph, node, digest, plan, [])
        for stage in ("fit", "holdout"):
            score = report.get(stage, {}).get("scores", {}).get(key)
            if score is None:
                continue
            for row in [*score["examples"], *([score["failure"]] if "failure" in score else [])]:
                role = "supported_by" if row["observed"] == row["predicted"] else "contradicted_by"
                witness = graph.add_node(f'{key} / {row["run"]} / line {row["line"]}', "MemoryComparison")
                graph.add_edge(node, witness, 1.0, dict(role=role, split=stage, predicted=row["predicted"],
                                                        conditional=row.get("conditional", False)))
                graph.add_edge(witness, ticks[row["run"], row["tick"]], 1.0, dict(role="at_tick"))
                observed = samples[row["run"], row["line"], "response"]
                graph.add_edge(witness, observed, 1.0, dict(role="observed_at", value=row["observed"]))

    for stage in ("fit", "holdout"):
        for i, bounds in enumerate(report.get(stage, {}).get("release_bounds", [])):
            for kind in ("strict", "inclusive"):
                ref = bounds[kind]
                if not ref or "run" not in ref:
                    continue
                node = graph.add_node(f"{stage} / {i} / {kind}", "ReleaseBound")
                for key in bounds["rules"]:
                    graph.add_edge(index["rules"][key], node, 1.0,
                                   dict(role="constrained_by", split=stage, value=ref["value"],
                                        strict=kind == "strict", rising=bounds["rising"]))
                graph.add_edge(node, ticks[ref["run"], ref["tick"]], 1.0, dict(role="at_tick"))
                for side in ("before", "after"):
                    response = samples[ref["run"], ref[side], "response"]
                    graph.add_edge(node, response, 1.0, dict(role="observed_at", side=side))
                for line in ref["lines"]:
                    sample = samples[ref["run"], line, data["config"]["memory"]["trigger"]]
                    graph.add_edge(node, sample, 1.0, dict(role="uses_sample"))

    for i, step in enumerate(report["search"]["steps"]):
        trial = index["experiments"][str(i + 1)] = graph.add_node(f'Tick {i + 1} / {step["event"]}', "SignalExperiment")
        for key, value in step["predicted"].items():
            graph.add_edge(index["rules"][key], trial, 1.0, dict(role="predicts", value=value, us=str(step["us"])))
        if "holdout" in report:
            for ref in report["holdout"]["observations"][i]:
                observed = samples[ref["run"], ref["line"], "response"]
                graph.add_edge(trial, observed, 1.0, dict(role="observed_at", value=ref["observed"]))
    graph.save()
    return index


def record_context(graph, report):
    sources, observations, runs = _recordings(graph, report)
    study = graph.add_node(report["config"]["target"], "ContextStudy")
    index = dict(study=study, sources=sources, runs=runs, candidates={}, experiments={}, modes={}, conflicts=[])
    if context := report["recordings"].get("context"):
        profile = graph.add_node(context["sha256"], "ContextProfile")
        graph.add_edge(study, profile, 1.0, dict(role="specified_by"))
    for source in report["recordings"]["sources"]:
        graph.add_edge(study, sources[source["id"]], 1.0, dict(role="uses", split=source["split"]))

    def observed(row):
        return observations[row["run"], row["line"]]

    fit = report["fit"]
    train, test = report["training"], report["validation"]
    groups = report["collisions"] or ([fit["witness"]] if "witness" in fit else [])
    rows = train + test
    for i, group in enumerate(groups, 1):
        conflict = graph.add_node(f"Disagreement {i}", "TraceConflict")
        index["conflicts"].append(conflict)
        basis = "history" if report["collisions"] else "available_variables"
        graph.add_edge(study, conflict, 1.0, dict(role="conflicts_on", basis=basis))
        for j in group:
            graph.add_edge(conflict, observed(rows[j]), 1.0, dict(role="disagrees_at", output=rows[j]["output"]))
    for c in fit["candidates"]:
        node = index["candidates"][c["id"]] = graph.add_node(c["id"], "ContextHypothesis")
        graph.add_edge(study, node, 1.0, dict(role="considers", cost=c["cost"],
                                              recommended=c["id"] == report["instrumentation"].get("candidate")))
        variables = {}
        for name in c["variables"]:
            var = variables[name] = graph.add_node(f'{c["id"]} / {name}', "ContextVariable")
            graph.add_edge(node, var, 1.0, dict(role="requires", variable=name))
        for i, (term, pair) in enumerate(zip(c["terms"], c["witnesses"], strict=True), 1):
            contrast = graph.add_node(f'{c["id"]} / test {i}', "ContextContrast")
            graph.add_edge(variables[term["variable"]], contrast, 1.0,
                           dict(role="necessary_for", predicate=json.dumps(term)))
            for row in pair:
                graph.add_edge(contrast, observed(train[row]), 1.0, dict(role="compares", output=train[row]["output"]))
    for score in report.get("holdout", {}).get("scores", []):
        node = index["candidates"][score["id"]]
        for failure in score["failures"][:1]:
            row = test[failure["row"]]
            graph.add_edge(node, observed(row), 1.0, dict(role="refuted_at", predicted=failure["predicted"],
                                                        output=row["output"]))
        if score["unknown"]:
            graph.add_edge(node, observed(test[score["unknown"][0]]), 1.0, dict(role="uncovered_at"))
    for probe in fit.get("plan", {}).get("probes", []):
        node = index["experiments"][probe["id"]] = graph.add_node(probe["edit"], "ContextExperiment")
        graph.add_edge(node, observed(train[probe["base"]]), 1.0, dict(role="changes"))
        for key, answer in probe["predictions"].items():
            graph.add_edge(index["candidates"][key], node, 1.0, dict(role="predicts", output=answer))
        for i in report.get("holdout", {}).get("experiments", {}).get(probe["id"], []):
            graph.add_edge(node, observed(test[i]), 1.0, dict(role="observed_at", output=test[i]["output"]))
    if modes := report.get("observed_modes") or fit.get("latent"):
        for i in range(1, modes["minimum"] + 1):
            node = index["modes"][str(i)] = graph.add_node(f"Possible mode {i}", "StartupMode")
            graph.add_edge(study, node, 1.0, dict(role="needs_mode"))
        witnesses = set(modes["witness_runs"])
        for run, label in modes["assignments"].items():
            graph.add_edge(index["modes"][str(label)], runs[run], 1.0,
                           dict(role="assigned_to", witness=run in witnesses))
    graph.save()
    return index
