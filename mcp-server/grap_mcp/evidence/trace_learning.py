"""Identify controllers from observations, then test the frozen predictions on separate runs."""

from collections import defaultdict

from . import adequacy_search, hidden, hidden_fit, state_certificate, state_inference, state_product


class _Observations:
    """A source index over exact input prefixes, independent of any hypothesis."""

    def __init__(self):
        self.tree = state_inference.InputTrie()
        self.refs = defaultdict(list)

    def ingest(self, runs, training_size=0):
        before = len(self.refs)
        samples = repeated = 0
        for run in runs:
            node = 0
            for index, step in enumerate(run["steps"], 1):
                node = self.tree.add(node, step["event"], step["us"], step["output"])
                self.refs[node].append(dict(run=run["id"], step=index, line=step["line"], output=step["output"]))
                repeated += node <= training_size
                samples += 1
        return dict(runs=len(runs), samples=samples, new_prefixes=len(self.refs) - before,
                    repeated_from_training=repeated)

    def conflicts(self):
        for node, _, _, _ in self.tree.ordered():
            if len(self.tree.outputs[node]) > 1:
                rows = self.refs[node]
                yield dict(length=rows[0]["step"], outputs=sorted(self.tree.outputs[node]), rows=rows)

    def lookup(self, steps):
        node = now = 0
        for step in steps:
            now += step["after_us"]
            node = self.tree.children[node].get((step["event"], now))
            if node is None:
                return []
        return self.refs[node]


def _prefix_model(rows):
    """One state per exact input prefix. No cycles or unobserved continuations."""
    edges, parents = [], set()
    for i, (parent, event, us, value) in enumerate(rows, 1):
        gap = us - (rows[parent - 1][2] if parent else 0)
        edges.append({"from": str(parent), "to": str(i), "event": event, "after_us": gap, "expect": value})
        parents.add(parent)
    terminal = {str(i) for i in range(1, len(rows) + 1) if i not in parents}
    return dict(initial="0", transitions=edges, terminal=terminal)


def _verify(plan, model, observed, events):
    """Replay the finite sample with two interpreters. Never certify unseen behavior."""
    code = state_certificate.program(plan)
    state_certificate._validate_program(code, events)
    result = state_product.explore(model, code, state_product.MAX_STATES)
    if result["state"] == "counterexample":
        ref = observed.lookup(result["steps"])[0]
        return dict(ref, predicted=result["actual"])
    if result["state"] != "closed":
        raise ValueError(f'could not replay training prefixes ({result["state"]})')
    checked = state_certificate.check_invariant(model, code, result["invariant"])
    if checked["checks"] != len(model["transitions"]) or checked["overflow"]:
        raise ValueError("training replay missed an observation")
    plan["replayed"] = checked["checks"]
    plan["separation"] = state_certificate.check_separation(
        {"recordings": model}, code, plan["lower_bound"], plan["distinctions"])
    # The last row identifies an entire, uninterrupted path from reset.
    plan["witnesses"] = [[observed.lookup(path)[0] for path in pair["paths"]]
                         for pair in plan["distinctions"]]
    plan["state"] = "replayed"
    return None


def _experiments(plans, model, depth):
    if len(plans) < 2:
        return dict(state="insufficient", depth=depth, probes=[])
    questions = adequacy_search.search([dict(model=model)], plans, depth)
    for probe in questions["probes"]:
        hidden.explain(probe, {plan["rank"]: plan for plan in plans})
        # The symbolic search also serves the requirements workflow. Its
        # shared prefix here is a prediction, never an assertion or a law.
        for step in probe["history"]:
            step["predicted"] = step.pop("expect")
        gap = probe["gap"]
        gap["observed_us"] = gap.pop("declared_us")
    return questions


def _sample(rows, model, observed, events, limit):
    """Keep actual startup histories intact when the projected trie is too large.

    The first N breadth-first rows are closed under taking predecessors.
    A sampled fit is only retained if it also replays the unseen tail.
    """
    attempts = []
    for size in (64, 128, 256, hidden_fit.MAX_NODES):
        subset = rows[:size]
        missing = events - {e for _, e, _, _ in subset}
        trial = dict(prefixes=len(subset), missing_events=sorted(missing), rejected=[])
        attempts.append(trial)
        if missing:
            continue
        result = state_inference.fit_rows(subset, limit, "hidden")
        trial["search"] = result["hidden"]
        accepted = []
        for plan in result["candidates"]:
            failure = _verify(plan, model, observed, events)
            if failure:
                trial["rejected"].append(dict(failure, rank=plan["rank"]))
            else:
                plan["rank"] = len(accepted) + 1
                accepted.append(plan)
        if accepted:
            return accepted, attempts
    return [], attempts


def _fit(observed, limit, depth):
    rows, conflict = observed.tree.examples()
    if conflict:
        return dict(state="conflict", candidates=[])
    if len(rows) >= state_product.MAX_STATES:
        raise ValueError(f"training needs fewer than {state_product.MAX_STATES} distinct input prefixes")
    model = _prefix_model(rows)
    events = {e for _, e, _, _ in rows}
    if len(events) > state_inference.MAX_EVENTS:
        raise ValueError(f"training supports at most {state_inference.MAX_EVENTS} distinct events")
    # A single run longer than the node budget cannot shrink under any
    # timing partition. Distinct short runs can still collapse together.
    if any(refs[0]["step"] > hidden_fit.MAX_NODES for refs in observed.refs.values()):
        plans, info = [], dict(truncated=True)
    else:
        result = state_inference.fit_rows(rows, limit, "hidden")
        plans, info = result["candidates"], result["hidden"]
    if not plans and info["truncated"] and len(rows) > hidden_fit.MAX_NODES:
        plans, info["attempts"] = _sample(rows, model, observed, events, limit)
        info["sampled"] = True
    else:
        for plan in plans:
            if _verify(plan, model, observed, events):
                raise ValueError("the inferred controller disagrees with training")
    if not plans:
        return dict(state="incomplete" if info["truncated"] else "no_fit", search=info, candidates=[])
    return dict(state="learned", search=info, candidates=plans, experiments=_experiments(plans, model, depth))


def _test(plan, runs):
    failures = []
    for run in runs:
        state = hidden.INITIAL
        for index, step in enumerate(run["steps"], 1):
            event, now = step["event"], step["us"]
            value = hidden.read(plan, state, event, now) if event in plan["actions"] else None
            if value != step["output"]:
                failures.append(dict(run=run["id"], line=step["line"], step=index, event=event,
                                     us=now, phase=state[0], predicted=value, output=step["output"]))
                break
            state = hidden.advance(state, plan["actions"][event], now)
    status = "matched"
    if failures:
        status = "refuted" if any(f["predicted"] is not None for f in failures) else "unmodeled"
    return dict(rank=plan["rank"], state=status, matched=len(runs) - len(failures), failures=failures)


def learn(recordings, *, limit=8, depth=5):
    """Freeze the entire search, including proposed experiments, before reading holdout values."""
    if type(limit) is not int or not 1 <= limit <= 8 or type(depth) is not int or not 1 <= depth <= 8:
        raise ValueError("candidate limit and experiment depth must each be between 1 and 8")
    train = [r for r in recordings["runs"] if r["split"] == "train"]
    test = [r for r in recordings["runs"] if r["split"] == "holdout"]
    observed = _Observations()
    training = observed.ingest(train)
    fit = _fit(observed, limit, depth)
    report = dict(format="grap-trace-learning-v1", settings=dict(limit=limit, depth=depth),
                  recordings=recordings, training=training, fit=fit, state=fit["state"])
    if test:
        validation = report["holdout"] = observed.ingest(test, training["new_prefixes"])
        if fit["candidates"]:
            scores = validation["scores"] = [_test(plan, test) for plan in fit["candidates"]]
            validation["matches"] = [s["rank"] for s in scores if s["state"] == "matched"]
            validation["experiments"] = [observed.lookup([*q["history"], q]) for q in fit["experiments"]["probes"]]
            if validation["matches"]:
                report["state"] = "matched" if validation["new_prefixes"] else "repeated"
            else:
                report["state"] = "unmodeled" if any(s["state"] == "unmodeled" for s in scores) else "refuted"
    report["conflicts"] = list(observed.conflicts())
    if report["conflicts"]:
        report["state"] = "conflict"
    return report
