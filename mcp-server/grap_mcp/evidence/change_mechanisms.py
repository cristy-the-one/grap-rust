"""Abduce single edits in a verified transition table, conditional on a final change."""

from dataclasses import dataclass

from .identification_search import predict


@dataclass(frozen=True)
class Machine:
    rows: list
    start: int = 0

    def forecast(self, inputs, state=None):
        return predict(self.rows, inputs, self.start if state is None else state)


def _edits(rows, history):
    """Enumerate every edit capable of correcting at least one frozen forecast.

    Until the first prediction error a response-only edit must leave outputs
    unchanged. A destination-only edit must act strictly before that error.
    Start-state changes are independent of the route.
    """
    for state in range(1, len(rows)):
        yield dict(kind="start", before=0, after=state), Machine(rows, state)
    responses, destinations = set(), set()
    for run in history:
        state = 0
        if "mismatch" not in run:
            continue
        for key, actual in zip(run["inputs"], run["outputs"], strict=True):
            edge = rows[state][key]
            if edge["output"] != actual:
                responses.add((state, key, actual))
                break
            destinations.add((state, key))
            state = edge["to"]

    def revised(state, key, field, value):
        edge = rows[state][key]
        table = rows.copy()
        table[state] = {**rows[state], key: {**edge, field: value}}
        kind = "output" if field == "output" else "destination"
        return dict(kind=kind, state=state, input=key, before=edge[field], after=value), Machine(table)

    for state, key, value in sorted(responses):
        yield revised(state, key, "output", value)
    for state, key in sorted(destinations):
        for target in range(len(rows)):
            if target != rows[state][key]["to"]:
                yield revised(state, key, "to", target)


def _fit(machine, history, prices, limit):
    """Evaluate every plausible last cut with a single reverse scan of the runs."""
    incompatible, options = [], []
    for i in range(len(history) - 1, min(prices) - 1, -1):
        run = history[i]
        if machine.forecast(run["inputs"]) != run["outputs"]:
            incompatible.append(run["source"])
            if len(incompatible) > limit:
                break
        if i in prices and prices[i] + len(incompatible) <= limit:
            options.append(dict(after=i, prior_faults=prices[i], mismatches=incompatible[::-1]))
    return options[::-1]


def propose(rows, report):
    """Keep the original rule as a guard against explaining a return to baseline."""
    if not report["minimum_changes"]:
        return "stationary_possible", {}, 0
    prices = {p["after"]: p["faults"] for p in report["prefix_costs"]}
    history, limit = report["history"], report["max_faults"]
    if _fit(Machine(rows), history, prices, limit):
        return "original_possible", {}, 0
    candidates, tested = {}, 0
    for edit, machine in _edits(rows, history[min(prices):]):
        tested += 1
        fits = _fit(machine, history, prices, limit)
        if fits:
            candidates[f"H{len(candidates) + 1}"] = (machine, edit, fits)
    return None, candidates, tested
