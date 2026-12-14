"""Check both endpoints of a controlled edit and its matched control."""

from dataclasses import dataclass
from random import Random
from typing import Callable, Generic, Hashable, TypeVar


def effect(before, after):
    if before is None or after is None:
        return "unknown"
    return "hold" if before == after else "change"


def evaluate(actual, expected, relation=None):
    """Report separate mistakes on the endpoints and the relationship between them."""
    errors = [i for i, (a, e) in enumerate(zip(actual, expected, strict=True))
              if e is not None and a is not None and a != e]
    observed = effect(*actual)
    if relation and observed not in ("unknown", relation):
        errors.append("relation")
    if errors:
        return "failed", errors
    if relation is None and None in expected:
        return "unscored", []
    return ("pending" if observed == "unknown" else "passed"), []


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
        base = observed[t.base] == t.expected
        change = evaluate((observed[t.base], observed[t.change]), (t.expected, t.replacement))[0] == "passed"
        hold = evaluate((observed[t.base], observed[t.control]), (t.expected, t.expected))[0] == "passed"
        result["base"] += base
        result["change"] += change
        result["control"] += hold
        result["both"] += change and hold
        if not (base and change and hold) and "first_failure" not in result:
            result["first_failure"] = dict(trial=i, expected=[gold[k] for k in inputs],
                                           actual=[observed[k] for k in inputs])
    return result
