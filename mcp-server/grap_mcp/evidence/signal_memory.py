"""Infer sampled controllers from partially observed inputs, preserving whole-run consistency."""

from itertools import product

from . import signal_search, signal_ticks, state_rust


MAX_CHECKS = 5_000_000


def _rules(clock):
    releases = [1, *range(2, 2 + len(clock["release_values"])), None]
    gates = [False, True] if clock["cancel"] else [False]
    fixed = "max_qualify_us" in clock
    limit = clock["max_qualify_us"] // clock["period_us"] if fixed else clock["max_qualify_periods"]
    for periods in range(1 + limit):
        for resume, release, cancel in product([False, True] if periods else [False], releases, gates):
            yield dict(periods=periods, qualify_us=periods * clock["period_us"] if fixed else None,
                       resume=resume, release_band=release, cancel=cancel)


def _describe(rule, clock, spec):
    if rule["qualify_us"] is None:
        text = [f'{rule["periods"] + 1} qualifying ' + ("ticks" if rule["periods"] else "tick")]
    else:
        text = [f'{rule["qualify_us"]:,} us']
    if rule["periods"]:
        text.append("retain count" if rule["resume"] else "restart count")
    band = rule["release_band"]
    if band is None:
        text.append("latch")
    elif band == 1:
        text.append("clear on loss")
    else:
        op = ">=" if spec["op"] == "le" else "<="
        text.append(f'clear at {op} {clock["release_values"][band - 2]} {spec["unit"]}'.rstrip())
    if clock["cancel"]:
        text.append(("clear on " if rule["cancel"] else "ignore ") + clock["cancel"])
    return ", ".join(text)


def _action(rule, event):
    if rule["cancel"] and event["cancel"]:
        return "clear"
    if event["band"] == 0:
        return "count"
    if rule["release_band"] is not None and event["band"] >= rule["release_band"]:
        return "release"
    return "hold"


def _advance(states, actions, active, resume):
    """Bit i represents i qualifying ticks. The high bit is the saturated ON state."""
    pending = states & (active - 1)
    result = 0
    if "clear" in actions:
        result |= 1
    if "count" in actions:
        result |= (pending << 1) | (states & active)
    if "hold" in actions or "release" in actions:
        result |= pending if resume else int(bool(pending))
        if states & active:
            if "hold" in actions:
                result |= active
            if "release" in actions:
                result |= 1
    return result


def controller(rule, clock):
    """Compile the selected hypothesis to the same Mealy tables used by the trace learner."""
    last = rule["periods"] + 1
    actions, outputs = {}, {}
    for name, event in clock["events"].items():
        op = _action(rule, event)
        targets = []
        for state in range(last + 1):
            if op == "clear":
                dest = 0
            elif op == "count":
                dest = min(last, state + 1)
            elif state == last:
                dest = 0 if op == "release" else last
            else:
                dest = state if rule["resume"] else 0
            expected = _advance(1 << state, {op}, 1 << last, rule["resume"])
            if expected != 1 << dest:
                raise ValueError("state-set replay disagrees with the compiled controller")
            targets.append(dest)
        actions[name] = dict(cuts=[], next=[[dest] for dest in targets])
        outputs[name] = dict(kind="states", values=[[int(dest == last)] for dest in targets])
    return dict(family="hidden", rank=rule["rank"], states=last + 1, actions=actions, outputs=outputs)


def _score(rule, events, runs, prior=None):
    """Filter one frontier with observations. Keep an independent one for genuine predictions."""
    active = 1 << (rule["periods"] + 1)
    mapping = {name: _action(rule, event) for name, event in events.items()}
    hits, unknown, examples = [0, 0], 0, []
    for run in runs:
        reachable = consistent = 1
        for index, tick in enumerate(run["ticks"], 1):
            actions = {mapping[name] for name in tick["events"]}
            reachable = _advance(reachable, actions, active, rule["resume"])
            consistent = _advance(consistent, actions, active, rule["resume"])
            for sample in tick["responses"]:
                bit = sample["observed"]
                mask = active if bit else active - 1
                if not consistent & mask:
                    # Earlier outputs can exclude an otherwise feasible input history.
                    failure = dict(sample, run=run["id"], tick=index, predicted=1 - bit,
                                   conditional=bool(reachable & mask))
                    return dict(state="refuted", failure=failure, matched=hits, unknown=unknown, examples=examples)
                consistent &= mask
                if reachable & ~mask:
                    unknown += 1
                else:
                    if not hits[bit]:
                        examples.append(dict(sample, run=run["id"], tick=index, predicted=bit))
                    hits[bit] += 1
    supported = all(hits) and (prior is None or prior["state"] == "supported")
    return dict(state="supported" if supported else "unresolved", matched=hits, unknown=unknown, examples=examples)


def _evaluate(rules, clock, runs, prior=None):
    size = sum(1 + sum(1 + len(t["responses"]) for t in run["ticks"]) for run in runs)
    if size * len(rules) > MAX_CHECKS:
        raise ValueError("too many memory comparisons, shorten the capture or reduce the search range")
    scores = {r["id"]: _score(r, clock["events"], runs, prior[r["id"]] if prior else None) for r in rules}
    possible = [key for key, s in scores.items() if s["state"] != "refuted"]
    supported = [key for key in possible if scores[key]["state"] == "supported"]
    state = ("refuted" if not possible else "insufficient" if not supported else
             "single" if len(possible) == 1 else "ambiguous")
    return dict(state=state, possible=possible, supported=supported, scores=scores)


def _training(schedules):
    """Rust can replay any prefix with one unambiguous event per tick from reset."""
    for run in schedules:
        steps = []
        for tick in run["ticks"]:
            if len(tick["events"]) != 1:
                break
            rows = tick["responses"]
            steps.append(dict(event=tick["events"][0], us=tick["us"], output=rows[0]["observed"] if rows else None))
        if any(s["output"] is not None for s in steps):
            yield dict(steps=steps)


def rust(report):
    clock = report["recordings"]["config"]["memory"]
    plans = [controller(r, clock) for r in report["rules"] if r["id"] in report["fit"]["possible"]]
    train = (r for r in report["schedules"] if r["split"] == "train")
    intro = (f'//! Call once per tick from reset, first at {clock["phase_us"]} us, then every '
             f'{clock["period_us"]} us. The caller supplies the clock.\n'
             '//! See report.json for the event bands. Tests use known input prefixes only.\n')
    return intro + state_rust.standalone(plans, _training(train), sparse=True)


def hypotheses(clock, config):
    spec = config["signals"][clock["trigger"]]
    return [dict(r, rank=i, id=f"M{i}", expression=_describe(r, clock, spec))
            for i, r in enumerate(_rules(clock), 1)]


def analyze(recordings):
    """Choose controllers and a single experiment from training before testing the held-out runs."""
    config = recordings["config"]
    clock = config["memory"]
    schedules = list(signal_ticks.project(recordings))
    training = [r for r in schedules if r["split"] == "train"]
    rules = hypotheses(clock, config)
    fit = _evaluate(rules, clock, training)
    remaining = [r for r in rules if r["id"] in fit["possible"]]
    fit["release_bounds"] = list(signal_ticks.release_bounds(recordings, training, remaining))
    search = signal_search.shortest(remaining, clock, controller)
    if 0 < len(remaining) <= signal_search.MAX_MODELS:
        fit["rust_checks"] = sum(s["output"] is not None for run in _training(training) for s in run["steps"])
    report = dict(format="grap-signal-memory-v1", recordings=recordings, schedules=schedules,
                  rules=rules, fit=fit, search=search, state=fit["state"])
    test = [r for r in schedules if r["split"] == "holdout"]
    if test and remaining:
        result = _evaluate(remaining, clock, test, fit["scores"])
        survivors = [r for r in remaining if r["id"] in result["possible"]]
        result["release_bounds"] = list(signal_ticks.release_bounds(recordings, schedules, survivors))
        result["observations"] = signal_search.observations(search["steps"], test)
        report.update(holdout=result, state=result["state"])
    return report
