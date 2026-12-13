"""Execution and presentation of inferred finite controllers with inter-event delays."""

from bisect import bisect_right


INITIAL = (0, 0)  # state number and timestamp of the last input
MAX_STATES = 8
MAX_CUTS = 2


def read(plan, stored, event, now):
    state, last = stored
    band = bisect_right(plan["actions"][event]["cuts"], now - last)
    return plan["outputs"][event]["values"][state][band]


def advance(stored, action, now):
    state, last = stored
    band = bisect_right(action["cuts"], now - last)
    return action["next"][state][band], now


def describe(code):
    size = len(next(iter(code["actions"].values()))["next"])
    cuts = [f'{event} ≥ {t} µs' for event, op in code["actions"].items() for t in op["cuts"]]
    return " · ".join([f'{size} hidden {"state" if size == 1 else "states"}', *cuts])


def explain(question, programs):
    """Trace inferred states separately from responses measured in Rust."""
    traces = []
    for rank, code in programs.items():
        if code["family"] != "hidden":
            continue
        state = INITIAL
        path = [state[0]]
        for step in question["history"]:
            state = advance(state, code["actions"][step["event"]], step["us"])
            path.append(state[0])
        event, now = question["event"], question["us"]
        traces.append(dict(rank=rank, path=path, result=read(code, state, event, now),
                           target=advance(state, code["actions"][event], now)[0], timing=describe(code)))
    if traces:
        question["state_trace"] = traces


def record(graph, proof, digest, code, distinctions):
    """Make inferred state, transition and separating-path IDs local to one proof."""
    prefix = digest[:16]
    states = []
    for s in range(len(next(iter(code["actions"].values()))["next"])):
        node = graph.add_node(f"{prefix} / S{s}", "ControllerState")
        graph.add_edge(proof, node, 1.0, dict(role="has_state", state=s, initial=s == 0))
        states.append(node)
    for event, op in code["actions"].items():
        cuts = op["cuts"]
        for s, row in enumerate(op["next"]):
            for band, dest in enumerate(row):
                # Distinct inputs can have the same endpoints. Give each
                # transition an identity even when it returns to its source.
                name = f"{prefix} / S{s} / {event} / {band}"
                node = graph.add_node(name, "ControllerTransition")
                edge = dict(role="accepts", event=event, band=band,
                            output=code["outputs"][event]["values"][s][band],
                            minimum_us=str(cuts[band - 1] if band else 0))
                if band < len(cuts):
                    edge["maximum_us"] = str(cuts[band] - 1)
                graph.add_edge(states[s], node, 1.0, edge)
                graph.add_edge(node, states[dest], 1.0, dict(role="enters", state=dest))

    pairs = []
    for i, pair in enumerate(distinctions):
        node = graph.add_node(f"{prefix} / pair {i}", "StateDistinction")
        pairs.append(node)
        graph.add_edge(proof, node, 1.0, dict(role="distinguished_by", index=i, length=pair["length"]))
        for side, path in enumerate(pair["paths"]):
            current = INITIAL
            for step in path[:-pair["length"]]:
                current = advance(current, code["actions"][step["event"]], current[1] + step["after_us"])
            graph.add_edge(node, states[current[0]], 1.0,
                           dict(role="compares", side=side, output=path[-1]["expect"]))
    return pairs
