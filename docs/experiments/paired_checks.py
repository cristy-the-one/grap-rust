"""Run local paired controls on retrieval and scheduling with a current pygrap build.

    python docs/experiments/paired_checks.py

All examples are synthetic. No external model, data, network or saved graph is needed.
"""

from dataclasses import dataclass, replace
from functools import partial
from itertools import permutations, product
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcp-server"))

from grap_mcp.evidence.paired import Trial, score


@dataclass(frozen=True)
class Links:
    order: tuple[str, ...]
    edges: tuple[tuple[str, bool, float], ...]


def graphs():
    # The answer is the highest-confidence verifying test. Each test plays every role.
    for order, (a, b, c) in product(permutations(("heartbeat", "A", "B", "C")), permutations("ABC")):
        good, backup, note = (a, True, .95), (b, True, .90), (c, False, .80)
        yield Trial(Links(order, (good, backup, note)),
                    Links(order, ((a, False, .95), backup, note)),
                    Links(order, (good, backup, (c, False, 1.0))), a, b)


def retrieve(case, *, shards, filtered):
    import pygrap

    with TemporaryDirectory() as folder:
        graph = (pygrap.ShardedGraph(folder, shards) if shards else pygrap.IndexedKnowledgeGraph(folder))
        nodes = {name: graph.add_node(name) for name in case.order}
        # Keep edge insertion order independent of the winner.
        for name, verifies, weight in sorted(case.edges):
            graph.add_edge(nodes[name], nodes["heartbeat"], 1.0, dict(verifies=verifies, confidence=weight))
        query = pygrap.RetrievalQuery("heartbeat", incoming=True, include_seeds=False, limit=1, max_depth=1,
                                     edge_equals={"verifies": True} if filtered else {},
                                     traversal_weight_property="confidence")
        result = graph.retrieve(query)
        if result["stats"]["neighbors_truncated"] or len(result["hits"]) != 1:
            return None
        hit, = result["hits"]
        hop, = hit["path"]
        props = hop["properties"]
        edge = hit["text"], props["verifies"], props["confidence"]
        if (edge in case.edges and hop["reversed"] and hop["from"] == nodes[hit["text"]]
                and hop["to"] == nodes["heartbeat"] and hop["weight"] == props["confidence"]):
            return hit["text"]
        return None


@dataclass(frozen=True)
class Timing:
    period: int
    release: int
    cost: int
    graphics: int


def schedules():
    # A two-tick higher-priority job either preempts the render or starts after it.
    # The deadline equals the render's own cost, so one tick of blocking suffices.
    for i, (period, release, cost) in enumerate(product((12, 20), range(2, 6), range(2, 5))):
        boundary = release + cost
        clear = Timing(period, release, cost, boundary)
        blocked = replace(clear, graphics=boundary - 1)
        if i % 2:
            yield Trial(blocked, clear, replace(clear, graphics=boundary - 2), "miss", "feasible")
        else:
            yield Trial(clear, blocked, replace(clear, graphics=boundary + 1), "feasible", "miss")


def schedule(case, *, load_only):
    from grap_mcp.evidence import chain_schedule

    p, at, cost = case.period, case.release, case.cost
    if load_only:
        return "feasible" if cost + 2 <= p else "overload"
    path = [dict(period_us=p, phase_us=phase, transfer_us=[0, 0]) for phase in (0, at)]
    streams = [chain_schedule.Stream("read", "sensor", False, 0, 1, p, p, 0, 0),
               chain_schedule.Stream("render", "panel", False, 1, cost, cost, p, at, 1),
               chain_schedule.Stream("graphics", "panel", False, 0, 2, p, p, case.graphics)]
    row, _ = chain_schedule.run(path, streams, [10000])
    if row["state"] not in ("feasible", "miss"):
        return None
    job = row["jobs"]["render"]
    if job["release_us"] != at or job["finish_us"] - at != cost + job["interference_us"].get("graphics", 0):
        return None
    return row["state"]


def run():
    report = {}
    for shards, layout in ((0, "indexed"), (4, "sharded")):
        for filtered, policy in ((True, "typed"), (False, "unfiltered")):
            report[f"{layout}_{policy}"] = score(list(graphs()), partial(retrieve, shards=shards, filtered=filtered))
    for load_only, policy in ((False, "scheduled"), (True, "load_only")):
        report[policy] = score(list(schedules()), partial(schedule, load_only=load_only))
    return report


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
