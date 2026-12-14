"""Plan new measurements from replay gaps. Never execute inspected source."""

from __future__ import annotations

import ast
from collections import Counter
from hashlib import sha256
from tempfile import TemporaryDirectory

from .bundle import Bundle
from .replay import load_rules, review_temporal
from .rust_probes import instrument_rust, locate


_ADVICE = {
    "deadline": "Use the same correlation ID for request and response. Record through the deadline.",
    "silence": "Sample the actual warning on both sides of the timeout, including after a refresh.",
    "sleep": "Pair the requested delay and completed wake by task on one monotonic clock.",
    "progress": "Record an independent dispatch on the sleeping worker, including task and worker IDs.",
    "fifo": "Capture successful operations on one initially empty queue. Preserve item identity and duplicates.",
    "ownership": "Measure the dispatcher’s actual owner independently of the requested engine.",
    "after_yield": "Record the yield and next dispatch of the same task with the observed thread ID.",
    "pool": "Record pool capacity, each acquisition outcome and releases. Exercise refusal and recovery.",
    "overflow": "Observe both queues at the routing decision and the actual destination or fatal result.",
}


def _unlinked(streams):
    """Keep incomparable endpoints together without guessing the direction of a missing edge."""
    for stream in streams:
        for witness in stream.get("witnesses", []):
            if witness["state"] != "inconclusive":
                continue
            for edge in witness.get("edges", []):
                if edge["kind"] == "unlinked":
                    events = [witness["events"][edge[key]] for key in ("from", "to")]
                    return dict(stream=stream["id"], endpoints=events, message=witness["message"])
    return None


def _check(rule):
    item = rule.copy()
    streams = item.pop("streams")
    totals = Counter()
    for stream in streams:
        totals.update(stream.get("event_counts", {}))
    unseen = [event for event in item["schema"] if not totals[event]]
    state = item["state"]
    item.update(event_counts=dict(totals), unseen=unseen, sites=[], issues=[], action="review",
                advice=_ADVICE[item["kind"]])
    if item.get("ordering") == "causal":
        item["advice"] += " Record worker-local sequences and one unique token per handoff."
    if item.get("after_disarm") == "off":
        item["advice"] += " Sample the warning after every disarm, before arming again."
    if "reason" in item:  # Missing or changed requirement text.
        item["action"] = "blocked"
        item["issues"].append(item["reason"])
    elif state == "observed":
        item["action"] = "observed"
    elif state == "violated":
        item["action"] = "investigate"
    elif state == "not_exercised":
        item["action"] = "exercise"
    for stream in streams:
        if stream["state"] == state:
            item["finding"] = stream.get("reason") or stream["witnesses"][0]["message"]
            break
    if state == "inconclusive" and (gap := _unlinked(streams)):
        item.update(action="link", missing_link=gap, finding=gap["message"])
        endpoints = [f'{e["worker"]} #{e["seq"]} ({e["task"]} {e["event"]})' for e in gap["endpoints"]]
        item["issues"].append(f'No path between {endpoints[0]} and {endpoints[1]} in {gap["stream"]}. '
                              "Look for a real synchronization operation. Record both endpoints with a unique token.")
    return item


def _sleep_site(assertion, artifact):
    """Recognize the specific fixture contract behind a linked elapsed-time assertion."""
    if assertion["kind"] != "elapsed_lower_bound":
        return False
    path, cls, method = assertion["family"].rsplit("::", 2)
    if path != artifact.path:
        return False
    functions = [fn for c in ast.parse(artifact.text()).body if isinstance(c, ast.ClassDef) and c.name == cls
                 for fn in c.body if isinstance(fn, ast.FunctionDef) and fn.name == method]
    if len(functions) != 1:
        return False
    fn = functions[0]
    params = {a.arg for a in fn.args.args}
    if not {"non_blocking_sleep_tasks", "logs_info_level"} <= params:
        return False
    for loop in fn.body:
        if (isinstance(loop, ast.For) and ast.unparse(loop.iter) == "non_blocking_sleep_tasks"
                and ast.unparse(loop.target) == "task"
                and any(isinstance(s, ast.Assert) and s.lineno == assertion["source"]["line"]
                        for s in loop.body)):
            calls = [ast.unparse(n) for n in ast.walk(loop) if isinstance(n, ast.Call)]
            return "logs_info_level.get_logs(field='id', value=task['id'])" in calls
    return False


def _anchors(row, artifacts, cache):
    for ref in row.get("implementation_references", []):
        path = ref["path"]
        if path not in cache:
            try:
                cache[path] = locate(artifacts[path].data)
            except ValueError:
                # The graph annotation remains useful even outside the supported Rust subset.
                cache[path] = []
        functions = [s for s in cache[path] if s["links"].get(row["id"]) == ref["line"]]
        anchor = ref.copy()
        if len(functions) == 1:
            site = functions[0]
            anchor.update(function="::".join(filter(None, (site["owner"], site["name"]))),
                          function_line=site["line"])
        yield anchor


def _archive_probes(plan, report, verification, template):
    targets, cache = {}, {}
    rows = {r["id"]: r for r in report["temporal"]}
    for check in plan["checks"]:
        row = rows[check["requirement"]]
        check["anchors"] = list(_anchors(row, verification.artifacts, cache))
        if check["action"] != "review":
            continue
        kind = check["kind"]
        if kind == "sleep":
            candidates = [s for s in row["assertions"]
                          if _sleep_site(s, verification.artifacts[s["source"]["path"]])]
        elif check.get("ordering") == "causal":
            candidates = [s for s in row.get("causal_sites", []) if s["kind"] == kind]
        else:
            candidates = []
        for candidate in candidates:
            source, family = candidate["source"], candidate["family"]
            target = targets.setdefault(family, dict(sha256=source["sha256"], checks={}))
            if check["id"] in target["checks"]:
                continue
            target["checks"][check["id"]] = kind
            roles = {"sleep": "sleep / wake", "progress": "sleep / run / wake", "fifo": "put / take"}
            check["sites"].append(dict(source, function=family, counts=candidate["counts"],
                                       event=roles[kind], at="pytest call report"))
        if check["sites"]:
            check.update(action="instrument", collector="grap_probe.py",
                         clock="per-task log timestamps" if kind == "sleep" else "worker sequence")
            if kind != "sleep":
                check["advice"] = ("The fixture supplies local worker order only. "
                                   "Cross-worker dependencies need independent handoff evidence.")
        else:
            check["issues"].append("No supported collector for these linked sources. " + check["advice"])
    if not targets:
        return {}
    prior = sorted([r["id"], r["attempt"]] for r in verification.runs.values())
    config = dict(project=plan["project"], revision=plan["revision"], prior_attempts=prior, targets=targets)
    plugin = template.replace("PLAN = {}  # GRAP_METADATA", "PLAN = " + ascii(config))
    return {"grap_probe.py": plugin.encode()}


def generate(source, profile, templates, *, revision="", requirement=None, run_id=None, events=None, shards=1):
    archive = source.suffix.lower() == ".zip"
    if not archive and source.suffix.lower() != ".rs":
        raise ValueError("expected a Rust binary source file or a verified evidence ZIP")
    rules = load_rules(profile, archive=archive)
    if not archive:
        if revision or run_id is not None or shards != 1:
            raise ValueError("revision, run and shards apply only to ZIP input")
        raw = source.read_bytes()
        report = review_temporal(rules, local_revision=sha256(raw).hexdigest(),
                                 events=events, requirement=requirement)
        plan = probe_plan(report)
        files = instrument_rust(plan, raw, source.name, (templates / "probe_runtime.rs").read_text("utf-8"))
    else:
        import pygrap
        from .verification import Verification

        if not hasattr(pygrap, "probe_sites") or not hasattr(pygrap, "PathStep"):
            raise ValueError("rebuild pygrap from this checkout for archive instrumentation")
        artifacts = Bundle.load(source).select(rules["project"], revision)
        with TemporaryDirectory() as directory:
            try:
                graph = (pygrap.ShardedGraph(directory, shards) if shards > 1
                         else pygrap.IndexedKnowledgeGraph(directory))
                verification = Verification(graph, artifacts)
                report = review_temporal(rules, verification=verification, events=events,
                                         requirement=requirement, run_id=run_id)
            except pygrap.GraphError as exc:
                raise ValueError(str(exc)) from exc
            plan = probe_plan(report)
            files = _archive_probes(plan, report, verification, (templates / "pytest_collector.py").read_text("utf-8"))
    plan["summary"] = dict(Counter(c["action"] for c in plan["checks"]))
    plan["outputs"] = {name: sha256(data).hexdigest() for name, data in files.items()}
    return plan, files


def probe_plan(report):
    plan = {key: report[key] for key in ("project", "scope", "revision", "run_id", "profile", "event_source")}
    plan.update(version=1, checks=[_check(c) for r in report["temporal"] for c in r["checks"]])
    return plan
