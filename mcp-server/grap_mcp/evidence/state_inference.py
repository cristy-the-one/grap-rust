"""Infer a small event machine from labeled prefixes, without reading implementation code."""

from __future__ import annotations

from itertools import product

from . import composed_fit, guarded_fit, hidden as mealy, hidden_fit, timed, timed_fit

# Update choices are in preference order. Refresh never activates an empty register.
_FAMILIES = {
    "stateless": ("keep",),
    "bool": ("keep", "set", "clear", "toggle"),
    "u64": ("keep", "stamp", "clear"),
    "Option<u64>": ("keep", "clear", "refresh", "stamp"),
}
_INITIAL = {"stateless": 0, "bool": False, "u64": 0, "Option<u64>": None,
            "timed": timed.INITIAL, "hidden": mealy.INITIAL}
MAX_EVENTS = 6
FITTERS = {"timed": timed_fit, "guarded": guarded_fit, "composed": composed_fit, "hidden": hidden_fit}


def select(expanded=False, guarded=False, composed=False, hidden=False):
    """Keep earlier flag precedence while isolating finite-state synthesis."""
    if hidden:
        if expanded or guarded or composed:
            raise ValueError("use --hidden separately from --timed, --guarded and --composed")
        return "hidden"
    if composed:
        return "composed"
    if guarded:
        return "guarded"
    return "timed" if expanded else "scalar"


def flags(stage):
    """Preserve the option names used in sealed interview contexts."""
    if stage == "scalar":
        return {}
    return {"expanded" if stage == "timed" else stage: True}


class InputTrie:
    """Share exact timed inputs across runs. Keep outputs out of the key.

    Node IDs stay stable for source references. Breadth-first numbering
    gives the learner the same order regardless of file and run order.
    """

    def __init__(self):
        self.children = [{}]
        self.outputs = [set()]

    def add(self, parent, event, us, value):
        edges = self.children[parent]
        key = event, us
        if key not in edges:
            edges[key] = len(self.children)
            self.children.append({})
            self.outputs.append(set())
        node = edges[key]
        self.outputs[node].add(value)
        return node

    def ordered(self):
        order = [0]
        for parent, node in enumerate(order):
            for (event, us), child in sorted(self.children[node].items()):
                order.append(child)
                yield child, parent, event, us

    def examples(self):
        rows = []
        for node, parent, event, us in self.ordered():
            values = self.outputs[node]
            if len(values) > 1:
                inputs = [dict(event=r["event"], us=r["us"]) for r in _history(rows, parent)]
                inputs.append(dict(event=event, us=us))
                return [], dict(inputs=inputs, expected=sorted(values))
            rows.append((parent, event, us, next(iter(values))))
        return rows, None


def _examples(laws):
    tree = InputTrie()
    for law in laws:
        for case in law["cases"]:
            parent = 0
            for row in case["steps"]:
                parent = tree.add(parent, row["event"], row["us"], row["expect"])
    return tree.examples()


def _history(rows, index):
    steps = []
    while index:
        index, event, us, expected = rows[index - 1]
        steps.append(dict(event=event, us=us, expect=expected))
    return steps[::-1]


def _advance(initial, prior, op, now):
    if isinstance(op, dict):
        if "next" in op:
            return mealy.advance(prior, op, now)
        return timed.update(prior, op, now)
    if op == "keep":
        return prior
    if op == "clear":
        return initial
    if op == "set":
        return True
    if op == "toggle":
        return not prior
    if op == "refresh" and prior is None:
        return None
    return now


def _response(family, values):
    """Solve bounds on a single threshold exactly, even for sparse u64 clocks."""
    labels = {value for value, _ in values.values()}
    if len(labels) == 1:
        return dict(kind="constant", value=labels.pop()), None
    if family == "bool":
        return dict(kind="flag", low=values[False][0], high=values[True][0]), None
    live = sorted(t for t in values if t is not None)
    low = values[live[0]][0]
    changes = [i for i in range(1, len(live)) if values[live[i]][0] != values[live[i - 1]][0]]
    if not changes:
        return dict(kind="present", low=values[None][0], high=low), None
    if len(changes) > 1:
        return None, [values[live[i]][1] for i in [0, *changes[:2]]]
    split = changes[0]
    cutoff = live[split]
    result = dict(kind="threshold", low=low, high=values[cutoff][0],
                  minimum=live[split - 1] + 1, cutoff=cutoff)
    if family == "Option<u64>":
        result.update(absent=values[None][0] if None in values else low, absent_observed=None in values)
    return result, None


def _fit(rows, family, actions):
    """A pre-event read can depend only on this event and the available state."""
    initial = _INITIAL[family]
    states = [initial]
    tables = {e: {} for e in actions}
    for i, (parent, event, now, expected) in enumerate(rows, 1):
        prior = states[parent]
        key = prior if prior is None or family == "bool" else now - prior
        value, first = tables[event].setdefault(key, (expected, i))
        if value != expected:
            return None, [first, i]
        states.append(_advance(initial, prior, actions[event], now))
    outputs = {}
    for event, table in tables.items():
        outputs[event], witness = _response(family, table)
        if witness:
            return None, witness
    return outputs, None


def _family(rows, events, mutable, family, limit):
    choices = _FAMILIES[family]
    domains = [choices if e in mutable else ("keep",) for e in events]
    tried = fits = 0
    best_rejection = None
    shortlist = []
    for ops in product(*domains):
        tried += 1
        actions = dict(zip(events, ops))
        outputs, failure = _fit(rows, family, actions)
        if failure:
            # Show one concrete rejected policy, preferably one surviving many prefixes.
            if best_rejection is None or max(failure) > best_rejection[0]:
                best_rejection = max(failure), actions, failure
            continue
        fits += 1
        score = (sum(op != "keep" for op in ops), tuple(choices.index(op) for op in ops))
        candidate = dict(family=family, actions=actions, outputs=outputs)
        shortlist.append((score, candidate))
        shortlist.sort(key=lambda pair: pair[0])
        del shortlist[limit:]
    summary = dict(family=family, tried=tried, fits=fits)
    if not fits:
        _, actions, failure = best_rejection
        summary["rejection"] = dict(actions=actions, histories=[_history(rows, i) for i in failure])
    return summary, [candidate for _, candidate in shortlist]


def infer(laws, limit, *, expanded=False, guarded=False, composed=False, hidden=False):
    """Fit the selected grammar using only observed histories."""
    return fit(laws, limit, select(expanded, guarded, composed, hidden))


def fit(laws, limit, stage):
    rows, conflict = _examples(laws)
    if conflict:
        return dict(state="conflict", conflict=conflict, candidates=[])
    return fit_rows(rows, limit, stage)


def fit_rows(rows, limit, stage):
    """Fit consistent, canonically numbered prefixes from laws or recordings."""
    events = sorted({row[1] for row in rows})
    if not 1 <= len(events) <= MAX_EVENTS:
        raise ValueError(f"synthesis supports 1 to {MAX_EVENTS} distinct modeled events")
    if stage != "scalar":
        return FITTERS[stage].search(rows, limit)
    # A write after a final observation is unconstrained and cannot affect any labeled input.
    mutable = {rows[parent - 1][1] for parent, *_ in rows if parent}
    summaries, groups = [], []
    for family in _FAMILIES:
        summary, candidates = _family(rows, events, mutable, family, limit)
        summaries.append(summary)
        groups.append(candidates)
    # Try a representative of every fitting family before further policies in one family.
    selected = [group[i] for i in range(limit) for group in groups if i < len(group)][:limit]
    for rank, candidate in enumerate(selected, 1):
        candidate.update(rank=rank, state="planned")
    return dict(state="planned" if selected else "no_fit", prefixes=len(rows), families=summaries,
                fits=sum(s["fits"] for s in summaries), candidates=selected)


def _read(plan, state, event, now):
    output = plan["outputs"][event]
    kind = output["kind"]
    if kind == "states":
        return mealy.read(plan, state, event, now)
    if kind == "constant":
        return output["value"]
    if kind == "regions":
        return timed.read(output, state, now)
    if kind == "flag":
        high = state
    elif kind == "present":
        high = state is not None
    elif state is None:
        return output["absent"]
    else:
        high = now - state >= output["cutoff"]
    return output["high" if high else "low"]


def separate(laws, plans, budget=4096):
    """Look for a short distinguishing word. No expected result is inferred for the user."""
    vocabulary = sorted({(r["event"], r.get("after_us", 0))
                         for law in laws for r in law["model"]["transitions"]})
    initial = [_INITIAL[p["family"]] for p in plans]
    for size in (1, 2, 3):
        for word in product(vocabulary, repeat=size):
            if budget == 0:
                return None
            budget -= 1
            history, states, now = [], list(initial), 0
            for event, delay in word:
                now += delay
                if now >= 2**64:
                    break
                outputs = [_read(p, state, event, now) for p, state in zip(plans, states)]
                if len(set(outputs)) > 1:
                    return dict(history=history, prefix=len(history), event=event, us=now,
                                after_us=delay, predicted=outputs)
                history.append(dict(event=event, us=now, after_us=delay, expect=outputs[0]))
                states = [_advance(start, state, p["actions"][event], now)
                          for start, state, p in zip(initial, states, plans)]
