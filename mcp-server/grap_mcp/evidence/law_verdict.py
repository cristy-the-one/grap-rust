"""Identify repeatable, located failures from original and reduced law executions."""

import re

from .state_machine import observation


def outcome(law, pair):
    if not pair:
        return "incomplete"
    trials = pair["trials"]
    law["logs"] = [t["log"] for t in trials if "log" in t]
    if pair["state"] == "passed":
        return "passed"
    if len(trials) != 2 or not all(t["state"] == "assertion" and not t["hits"] for t in trials):
        return "incomplete"
    first, second = trials
    if any(first[k] != second[k] for k in ("line", "column", "message")):
        return "incomplete"
    # The runner caps the diagnostic at 300 characters. A matching prefix
    # alone cannot establish that two observations agree.
    if len(first["message"]) >= 300:
        return "incomplete"
    marker = re.fullmatch(r"case ([1-9][0-9]*): (.+)", first["message"])
    if not marker or int(marker[1]) > len(law["cases"]):
        return "incomplete"
    number = int(marker[1])
    example = dict(number=number, inputs=law["cases"][number - 1], line=first["line"],
                   column=first["column"], observed=marker[2])
    if law.get("kind") == "state_machine":
        failure = observation(example)
        if not failure:
            return "incomplete"
        example["failure"] = failure
    law["witness"] = example
    return "counterexample"
