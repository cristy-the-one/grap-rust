"""Follow call sites backwards to declared requirement and libtest links."""

from __future__ import annotations

from collections import deque

import pygrap

from .cargo_project import digest
from .replay import _document, _fields, _text
from .search import greedy_cover
from .verification import step


def load_links(project, profile):
    doc, source = _document(profile, "requirements")
    if doc["project"] != project.package:
        raise ValueError("profile project must equal the Cargo package name")
    if not isinstance(doc["requirements"], list) or not doc["requirements"]:
        raise ValueError("expected a list of requirements")
    requirements = {}
    for item in doc["requirements"]:
        _fields(item, "id claim functions tests")
        key = _text(item["id"])
        _text(item["claim"])
        if key in requirements:
            raise ValueError(f"duplicate requirement {key}")
        for field in ("functions", "tests"):
            names = item[field]
            if not isinstance(names, list) or (field == "functions" and not names):
                raise ValueError(f"invalid {field} for {key}")
            for name in names:
                if _text(name) not in getattr(project, field):
                    raise ValueError(f"unknown or ambiguous {field} link {name} for {key}")
            if len(set(names)) != len(names):
                raise ValueError(f"duplicate {field} link for {key}")
        requirements[key] = item
    return requirements, source


class ImpactGraph:
    def __init__(self, project, requirements, folder):
        graph = self.graph = pygrap.IndexedKnowledgeGraph(str(folder))
        self.functions = {key: graph.add_node(key, "RustFunction") for key in sorted(project.functions)}
        self.tests = tests = {key: graph.add_node(key, "TestDefinition") for key in sorted(project.tests)}
        self.reqs = reqs = {key: graph.add_node(key, "Requirement") for key in requirements}
        self.keys = {node: key for table in (self.functions, tests, reqs) for key, node in table.items()}
        for (caller, callee), lines in project.calls.items():
            graph.add_edge(self.functions[caller], self.functions[callee], 1.0,
                           {"role": "calls", "line": min(lines)})
        for key, req in requirements.items():
            for fn in req["functions"]:
                graph.add_edge(self.functions[fn], reqs[key], 1.0, {"role": "req-Id"})
            for test in req["tests"]:
                graph.add_edge(tests[test], reqs[key], 1.0, {"role": "partially_verifies"})
        graph.save()

    def routes(self, changed):
        callers = step("calls", "RustFunction", incoming=True)
        implements = step("req-Id", "Requirement")
        verifies = step("partially_verifies", "TestDefinition", incoming=True)
        pending = deque([([self.functions[changed]], [])])
        walked = 0
        while pending:
            chain, lines = pending.popleft()
            walked += 1
            if walked > 10_000:
                raise ValueError(f"too many call paths to {changed}. Narrow the source scope")
            node = chain[0]
            for (link,) in self.graph.trace_paths(node, [implements])["paths"]:
                req = link["to"]
                tests = self.graph.trace_paths(req, [verifies])["paths"]
                yield dict(requirement=self.keys[req], chain=[self.keys[n] for n in chain], lines=lines,
                           tests=sorted(self.keys[path[0]["from"]] for path in tests))
            for (edge,) in self.graph.trace_paths(node, [callers])["paths"]:
                if edge["from"] not in chain:
                    pending.append(([edge["from"], *chain], [edge["properties"]["line"], *lines]))


def _edits(project, key):
    fn = project.functions[key]
    raw = project.files[fn["path"]]
    for edit in fn.get("edits", []):
        left, right = edit["expression"]
        start, end = edit["start"], edit["end"]
        if not fn["entry"] <= left <= start < end <= right <= fn["exit"]:
            raise ValueError(f"invalid expression in {key}")
        after = raw[left:start] + edit["replacement"].encode() + raw[end:right]
        yield dict(function=key, path=fn["path"], line=edit["line"], operator=edit["operator"],
                   start=left, end=right, before=raw[left:right].decode(), after=after.decode(),
                   file_sha256=digest(raw[:left] + after + raw[right:]))


def _selected_tests(project, names):
    """Keep the opening source line of each assertion for later human review."""
    lines, tests = {}, {}
    for name in sorted(names):
        case = project.tests[name]
        path = case["path"]
        if path not in lines:
            lines[path] = project.files[path].decode().split("\n")
        sites = []
        for line in sorted({pos[0] for pos in case["assertions"]}):
            text = lines[path][line - 1].strip()
            sites.append(dict(line=line, text=text if len(text) <= 280 else text[:277] + "..."))
        tests[name] = dict(case, assertion_lines=sites)
    return tests


def plan(project, profile, changes, graph_dir, limit):
    if limit < 1:
        raise ValueError("edit limit must be positive")
    requirements, profile_source = load_links(project, profile)
    graph = ImpactGraph(project, requirements, graph_dir)
    routes, gaps, tests, edits = [], list(changes["gaps"]), set(), []
    for key in sorted(changes["functions"]):
        paths = sorted(graph.routes(key), key=lambda r: (r["requirement"], r["chain"]))
        if not paths:
            gaps.append(f"No declared requirement reached from {key}")
            continue
        for route in paths:
            route["id"] = len(routes) + 1
            routes.append(route)
            tests.update(route["tests"])
            if not route["tests"]:
                gaps.append(f'No test declared for {route["requirement"]}')
            if not all(project.functions[name]["editable"] for name in route["chain"]):
                gaps.append(f'Unsupported function along route {route["id"]}')
        proposed = list(_edits(project, key))
        if not proposed:
            gaps.append(f"No supported mutation in {key}")
        edits.extend(proposed)
    if not changes["functions"]:
        gaps.append("No current library function selected")
    if len(edits) > limit:
        gaps.append(f"Only {limit} of {len(edits)} edits selected")
    selected = [dict(edit, id=i) for i, edit in enumerate(edits[:limit], 1)]
    # A law suite can also have controls outside the requested mutation paths.
    controls = set(changes.get("control_requirements", []))
    for key in controls:
        tests.update(requirements[key]["tests"])
    relevant = sorted({r["requirement"] for r in routes} | controls)
    nodes = dict(functions={key: graph.functions[key] for key in changes["functions"]},
                 requirements={key: graph.reqs[key] for key in relevant},
                 tests={key: graph.tests[key] for key in sorted(tests)})
    return dict(version=1, project=project.package, revision=project.revision, files=project.hashes, nodes=nodes,
                profile=profile_source, changes=changes, gaps=sorted(set(gaps)), routes=routes,
                graph=dict(functions=len(project.functions), calls=len(project.calls), tests=len(project.tests),
                           requirements=len(requirements)),
                requirements={k: requirements[k] for k in relevant},
                tests=_selected_tests(project, tests), available=len(edits), edits=selected)


def record_assessments(report, folder):
    """Keep the test, route, requirement and edit together, even for a shared helper."""
    graph = pygrap.IndexedKnowledgeGraph(str(folder))
    nodes = report["nodes"]
    mutations = {}
    for edit in report["edits"]:
        key = edit["id"]
        node = mutations[key] = graph.add_node(f'M{key} {edit["path"]}:{edit["line"]}', "Mutation")
        graph.add_edge(node, nodes["functions"][edit["function"]], 1.0, {"role": "edits"})
    for index, row in enumerate(report["comparisons"], 1):
        test = nodes["tests"][row["test"]]
        req = nodes["requirements"][row["requirement"]]
        node = graph.add_node(f'Comparison {index} / route {row["route"]}', "ImpactAssessment")
        row["node"] = node
        graph.add_edge(test, node, 1.0, {"role": "assessment", "state": row["state"]})
        graph.add_edge(node, mutations[row["edit"]], 1.0, {"role": "assesses"})
        graph.add_edge(node, req, 1.0, {"role": "checks"})
    nodes["mutations"] = {f"M{k}": v for k, v in mutations.items()}
    graph.save()


def selected_profile(report):
    """Keep every demonstrated route, including multiple paths for one requirement."""
    if report["exit_code"] != 0 or report.get("impact_exit_code", 0) != 0:
        return None
    detects = {test: set() for test in report["tests"]}
    if "comparisons" in report:
        for row in report["comparisons"]:
            if row["state"] == "detected":
                detects[row["test"]].add((row["route"], row["edit"]))
    else:
        for row in report["results"]:
            for test in row["detectors"]:
                detects[test].add((row["requirement"], row["edit"]))
    chosen = list(greedy_cover(detects, lambda name: name))
    requirements = [dict(req, tests=[t for t in chosen if t in req["tests"]])
                    for req in report["requirements"].values()]
    return dict(version=1, project=report["project"], requirements=requirements)
