"""Adapt exact reset recordings and blind worksheets to an identification session."""

import csv
from io import StringIO

from . import identification, identification_inputs, recordings


def _runs(profile, paths):
    if not paths:
        return
    symbols = identification_inputs.validate(profile)
    for run in recordings.read(paths)["runs"]:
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


def continue_study(session, reply, supply):
    profile = session.journal()["profile"]
    if reply:
        request = session.request
        if not request:
            raise ValueError("no outstanding request")
        rows = list(_runs(profile, [reply]))
        if len(rows) != 1 or rows[0]["source"] != request["id"] or rows[0]["inputs"] != request["inputs"]:
            raise ValueError("return one complete run matching the outstanding request and its exact timing")
        session.submit(request["id"], rows[0]["outputs"], source=rows[0]["source"])
    if supply and session.request:
        pool = {}
        for run in _runs(profile, supply):
            pool.setdefault(tuple(run["inputs"]), dict(outputs=run["outputs"], source=run["source"]))
        session.run(lambda q: pool.get(tuple(q["inputs"])))


def worksheet(request):
    file = StringIO()
    writer = csv.writer(file, lineterminator="\n")
    writer.writerow(["run", "us", "event", "output"])
    for step in request["steps"]:
        writer.writerow([request["id"], step["us"], step["event"], ""])
    return file.getvalue()
