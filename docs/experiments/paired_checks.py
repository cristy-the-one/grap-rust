"""Run local paired controls on retrieval and scheduling with a current pygrap build.

    python docs/experiments/paired_checks.py

All examples are synthetic. No external model, data, network or saved graph is needed.
"""

from dataclasses import dataclass, replace
from functools import partial
from itertools import permutations, product
import json
from pathlib import Path
from random import Random
import sys
from tempfile import TemporaryDirectory
from typing import Callable, Generic, Hashable, TypeVar

T = TypeVar("T", bound=Hashable)


@dataclass(frozen=True)
class Trial(Generic[T]):
    base: T
    change: T
    control: T
    expected: str
    replacement: str


def score(trials: list[Trial[T]], predict: Callable[[T], str | None]):
    """Give the predictor one unlabeled input at a time. Both sides must be right."""
    if not trials:
        raise ValueError("supply at least one trial")
    pairs, gold = set(), {}
    for trial in trials:
        if not isinstance(trial.expected, str) or not isinstance(trial.replacement, str):
            raise ValueError("use explicit answer strings, reserving None for unresolved predictions")
        if trial.expected == trial.replacement:
            raise ValueError("the decision-changing edit needs a different answer")
        for other in (trial.change, trial.control):
            pair = frozenset((trial.base, other))
            if len(pair) != 2 or pair in pairs:
                raise ValueError("repeated, reversed or unchanged input pair")
            pairs.add(pair)
        for case, label in ((trial.base, trial.expected), (trial.change, trial.replacement),
                            (trial.control, trial.expected)):
            if gold.setdefault(case, label) != label:
                raise ValueError("conflicting expected answers")
    order = list(gold)
    Random(124).shuffle(order)
    observed = {case: predict(case) for case in order}
    result = dict(trials=len(trials), inputs=len(order), unresolved=sum(a is None for a in observed.values()),
                  base=0, change=0, control=0, both=0)
    for i, t in enumerate(trials, 1):
        inputs = (t.base, t.change, t.control)
        base, change, hold = [observed[k] == gold[k] for k in inputs]
        result["base"] += base
        result["change"] += base and change
        result["control"] += base and hold
        result["both"] += base and change and hold
        if not (base and change and hold) and "first_failure" not in result:
            result["first_failure"] = dict(trial=i, expected=[gold[k] for k in inputs],
                                           actual=[observed[k] for k in inputs])
    return result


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
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcp-server"))
    print(json.dumps(run(), indent=2))
