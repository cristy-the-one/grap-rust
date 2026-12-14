"""Build and query one revision. Keep test intent, observations and runs separate."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import asdict

import pygrap

from .bundle import Artifact
from .definitions import annotations, definitions, requirements
from .runs import reports


def step(role, label, *, incoming=False, **filters):
    return pygrap.PathStep(label=label, incoming=incoming, edge_equals={"role": role, **filters})


def _parameter(case, definition):
    # pytest-repeat appends the repetition and count to the parameter id.
    match = re.search(r"\[(\d+)(?:-(\d+)-(\d+))?\]$", case.case)
    if not match:
        return None
    if match[2] and not 1 <= int(match[2]) <= int(match[3]):
        return None
    return definition.parameters.get(match[1])


class Verification:
    """The graph must be fresh. Domain keys are resolved within one project and SHA."""

    def __init__(self, graph, files: list[Artifact]):
        if len({(a.project, a.revision) for a in files}) != 1:
            raise ValueError("verification requires exactly one project and revision")
        self.graph = graph
        self.artifacts = {a.path: a for a in files}
        self.revision = files[0].revision
        self.project = files[0].project
        self.test_digests = {a.path: a.sha256 for a in files if a.kind == "test_definition"}
        self.requirements = requirements(files)
        self.starts = {key: graph.add_node(key, "Requirement") for key in self.requirements}
        self.annotations = {}
        for key, source in annotations(files):
            if key in self.starts:
                node = graph.add_node(f"{source['path']}:{source['line']}", "CodeReference")
                graph.add_edge(node, self.starts[key], 1.0, {"role": "req-Id"})
                self.annotations[node] = source

        tests = self.test_families = definitions(files)
        families = {}
        self.definitions = {}
        for family, definition in tests.items():
            node = graph.add_node(family, "TestDefinition")
            families[family] = node
            self.definitions[node] = definition
            for key in definition.requirements:
                if key in self.starts:
                    graph.add_edge(node, self.starts[key], 1.0, {"role": "partially_verifies"})

        self.runs = {}
        self.results = {}
        self.unlinked = Counter()
        for report in reports(files):
            info = report.run
            run = graph.add_node(f"{info['id']}/{info['attempt']} {info['format']}", "Run")
            self.runs[run] = info
            for case in report.cases:
                definition = tests.get(case.family)
                if definition is None and not case.requirements:
                    self.unlinked[run] += 1
                    continue
                node = graph.add_node(case.case, "Observation")
                parameter = _parameter(case, definition) if definition else None
                self.results[node] = (case, parameter, definition)
                props = {"role": "has_observation", "status": case.status}
                if parameter:
                    props["parameter"] = str(parameter["parameter"])
                if definition:
                    graph.add_edge(families[case.family], node, 1.0, props)
                # JUnit links belong to individual results. Never transfer one
                # to a different run just because a test name is the same.
                for key in case.requirements:
                    if key in self.starts:
                        graph.add_edge(node, self.starts[key], 1.0, dict(props, role="PartiallyVerifies"))
                graph.add_edge(node, run, 1.0, {"role": "observed_in", "origin": info["origin"],
                                               "run_id": info["id"]})

    def matrix(self, *, run_id=None, executed_only=False):
        """One row per requirement. Counts within each run are observations, not coverage."""
        rows = []
        for key in self.starts:
            data = self.trace(key, run_id=run_id, executed_only=executed_only)
            rows.append(dict(id=key, title=data["requirement"]["title"], evidence=data["evidence"],
                             code=len(data["implementation_references"]), tests=len(data["definitions"]),
                             reports=[{k: r[k] for k in ("id", "attempt", "format", "origin", "counts")}
                                      for r in data["reports"]]))
        runs = [dict(info, unlinked_cases=self.unlinked[node]) for node, info in self.runs.items()
                if (run_id is None or info["id"] == run_id)
                and (not executed_only or info["origin"] == "executed")]
        return dict(project=self.project, revision=self.revision, matrix=rows, runs=runs,
                    summary=dict(Counter(r["evidence"] for r in rows)))

    def trace(self, key: str, *, run_id=None, executed_only=False, parameter=None):
        """Union source and JUnit paths by observation identity, never by test name."""
        if key not in self.starts:
            raise ValueError(f"unknown requirement {key} at {self.revision}")
        start = self.starts[key]
        code = step("req-Id", "CodeReference", incoming=True)
        verifies = step("partially_verifies", "TestDefinition", incoming=True)
        case_filter = {} if parameter is None else {"parameter": str(parameter)}
        run_filter = {}
        if run_id is not None:
            if not any(run["id"] == run_id for run in self.runs.values()):
                raise ValueError(f"unknown run {run_id} at {self.revision}")
            run_filter["run_id"] = run_id
        if executed_only:
            run_filter["origin"] = "executed"
        observed = step("observed_in", "Run", **run_filter)
        query = [verifies, step("has_observation", "Observation", **case_filter), observed]
        matches = self.graph.trace_paths(start, query)
        explicit = self.graph.trace_paths(start, [
            step("PartiallyVerifies", "Observation", incoming=True, **case_filter), observed])
        sources = [self.annotations[p[0]["from"]] for p in self.graph.trace_paths(start, [code])["paths"]]
        tests = []
        for path in self.graph.trace_paths(start, [verifies])["paths"]:
            definition = self.definitions[path[0]["from"]]
            tests.append(dict(family=definition.family, source=definition.source,
                              expected_return_code=definition.expected_return_code,
                              relation="partially_verifies"))
        groups = {}
        by_source = {obs["to"] for _, obs, _ in matches["paths"]}
        by_junit = {obs["from"] for obs, _ in explicit["paths"]}
        endpoints = {path[-1]["from"]: path[-1]["to"]
                     for report in (matches, explicit) for path in report["paths"]}
        for node, endpoint in endpoints.items():
            case, param, family = self.results[node]
            if endpoint not in groups:
                groups[endpoint] = dict(self.runs[endpoint], cases=[])
            group = groups[endpoint]
            if family is None:
                link = "junit"
            elif node in by_source and node in by_junit:
                link = "definition+junit"
            else:
                link = "link_mismatch" if case.requirements else "definition"
            group["cases"].append(dict(**asdict(case), link=link, input=param,
                                        expected_return_code=family.expected_return_code if family else None))

        # Local and cross-shard adjacency have different visitation orders.
        # Expose source order so the same report is diffable after resharding.
        sources.sort(key=lambda s: (s["path"], s["line"]))
        tests.sort(key=lambda test: test["family"])
        for group in groups.values():
            group["cases"].sort(key=lambda case: (
                case["source"]["path"], case["source"].get("line", case["source"].get("testcase"))
            ))
            group["counts"] = dict(Counter(c["status"] for c in group["cases"]))
            group["distinct_inputs"] = len({
                (c["family"], c["input"]["parameter"]) for c in group["cases"] if c["input"]
            })
            group["unresolved_inputs"] = sum(c["input"] is None for c in group["cases"])
        direct = [c for group in groups.values() if group["origin"] == "executed"
                  for c in group["cases"] if c["link"] != "link_mismatch"]
        verdict = ("no_linked_definition" if not tests and not explicit["widths"][0]
                   else "no_matching_observation")
        if groups:
            verdict = "no_confirmed_execution"
        if any(c["status"] in {"passed", "failed", "xpassed"} for c in direct):
            verdict = "execution_observed"
        return dict(project=self.project, revision=self.revision, requirement=self.requirements[key],
                    implementation_references=sources, definitions=tests, evidence=verdict,
                    filters=dict(run_id=run_id, executed_only=executed_only, parameter=parameter),
                    widths=matches["widths"], junit_widths=explicit["widths"],
                    reports=[groups[node] for node in self.runs if node in groups])
