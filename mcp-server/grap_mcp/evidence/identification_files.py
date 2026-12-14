"""Adapt exact reset recordings and blind worksheets to an identification session."""

from collections import defaultdict, deque
import csv
from io import StringIO

from . import identification, identification_inputs, recordings


def _runs(profile, paths, *, ordered=False):
    if not paths:
        return
    symbols = identification_inputs.validate(profile)
    last_line = {}
    for run in recordings.read(paths)["runs"]:
        if ordered and run["steps"][0]["line"] <= last_line.get(run["source"], 0):
            raise ValueError("chronological recordings require one contiguous block per run")
        last_line[run["source"]] = run["steps"][-1]["line"]
        inputs, outputs, last = [], [], 0
        for step in run["steps"]:
            symbol = step["event"], step["us"] - last
            if symbol not in symbols:
                raise ValueError(f'undeclared event or gap in {run["id"]} line {step["line"]}')
            inputs.append(symbols[symbol])
            outputs.append(step["output"])
            last = step["us"]
        yield dict(inputs=inputs, outputs=outputs, source=run["id"].split("/", 1)[1])


def start(profile, observations, budget):
    identification_inputs.validate(profile)
    return identification.Session(profile, _runs(profile, observations), budget=budget)


def continue_study(session, reply, supply, *, preparation="default"):
    profile = session.profile
    if reply:
        request = session.request
        if not request:
            raise ValueError("no outstanding request")
        rows = list(_runs(profile, [reply]))
        if len(rows) != 1 or rows[0]["source"] != request["id"] or rows[0]["inputs"] != request["inputs"]:
            raise ValueError("return one complete run matching the outstanding request and its exact timing")
        session.submit(request["id"], rows[0]["outputs"], source=rows[0]["source"])
    if supply and session.request:
        if preparation != session.request.get("preparation", "default"):
            raise ValueError("the supply preparation must match the pending request")
        consumed = {e["source"]: e for e in session.report()["history"]}
        pool = defaultdict(deque)
        for run in _runs(profile, supply):
            if old := consumed.get(run["source"]):
                if (old["inputs"] != run["inputs"] or old["outputs"] != run["outputs"]
                        or old.get("preparation", "default") != preparation):
                    raise ValueError("a supplied run changed under a previously used source name")
                continue
            pool[tuple(run["inputs"])].append(dict(outputs=run["outputs"], source=run["source"]))

        def acquire(request):
            if request.get("preparation", "default") != preparation:
                return None
            queue = pool[tuple(request["inputs"])]
            return queue.popleft() if queue else None

        session.run(acquire)


def worksheet(request):
    file = StringIO()
    writer = csv.writer(file, lineterminator="\n")
    writer.writerow(["run", "us", "event", "output"])
    for step in request["steps"]:
        writer.writerow([request["id"], step["us"], step["event"], ""])
    return file.getvalue()
