"""Replay a bounded joint decision tree and find sufficient interview answers."""

from collections import Counter
from itertools import product

from . import joint_search, timed
from .adequacy_search import _minimum
from .distinguish import answer_law
from .induction_models import with_cutoffs
from .state_inference import _INITIAL, _advance, _read


MAX_PROGRAMS = 2048
MAX_TIMED_PROGRAMS = 4096
MAX_POLICY_CELLS = 200_000


def _capacity(codes, pool):
    # Keep the original policy and basis limits for sealed scalar interviews.
    if all(codes[f["rank"]]["family"] == "timed" for f in pool):
        return MAX_TIMED_PROGRAMS
    return MAX_PROGRAMS


def programs(codes, pool):
    for family in pool:
        rank = family["rank"]
        axes = family["ranges"]
        for point in product(*(range(lo, hi + 1) for lo, hi in axes.values())):
            values = dict(zip(axes, point))
            yield rank, values, with_cutoffs(codes[rank], values)


def _observe(code, question):
    stored = initial = _INITIAL[code["family"]]
    for step in question["history"]:
        event, now = step["event"], step["us"]
        if _read(code, stored, event, now) != step["expect"]:
            return None
        stored = _advance(initial, stored, code["actions"][event], now)
    return _read(code, stored, question["event"], question["us"])


def _replay(nodes, codes, pool):
    """Independently exercise each concrete program through the predicted partition."""
    visits = Counter()
    for rank, values, code in programs(codes, pool):
        i = 0
        while True:
            visits[i] += 1
            node = nodes[i]
            if "branches" not in node:
                if not any(f["rank"] == rank and all(lo <= values[e] <= hi for e, (lo, hi) in f["ranges"].items())
                           for f in node["structures"]):
                    raise ValueError("joint decision tree rejected a compatible program")
                break
            value = _observe(code, node)
            if str(value) not in node["branches"]:
                raise ValueError("concrete controller disagreed with the predicted history")
            i = node["branches"][str(value)]
    if any(visits[i] != node["remaining"] for i, node in enumerate(nodes)):
        raise ValueError("concrete response counts differ from the predicted partition")


def _lower_bound(codes, pool, total):
    """A tree of depth d can identify at most arity ** d programs."""
    arity = joint_search.max_responses([codes[f["rank"]] for f in pool])
    if arity < 2 and total > 1:
        raise ValueError("one possible response cannot separate several programs")
    levels, leaves = 0, 1
    while leaves < total:
        leaves *= arity
        levels += 1
    return levels


def _copies_timing(code, bounds, other, alternatives):
    """Sufficient condition for every timing assignment to have a matching rival.

    On each event with a movable branch, require a single such branch and
    an unconditional copy in the rival. Matching its cutoffs must be possible
    simultaneously, with the same clock writers for every input history.
    """
    # Equal writers can now fire on different histories. The extra lower
    # bound requires a separate equivalence argument for guarded programs.
    if any(timed.guards(code)) or any(timed.guards(other)):
        return False
    for event, out in code["outputs"].items():
        matched = False
        for mode, rule in enumerate(out.get("branches", ())):
            pairs = [bounds[timed.axis(event, mode, i)] for i in range(len(rule["cuts"]))]
            if all(lo == hi for lo, hi in pairs):
                continue
            copies = other["outputs"][event].get("branches", ())
            if matched or len(copies) != 1:
                return False
            twin = copies[0]
            if any(rule.get(k) != twin.get(k) for k in ("clock", "values", "absent")):
                return False
            clock = rule["clock"]
            if clock != timed.START and any(
                    op["clocks"][clock] != other["actions"][e]["clocks"][clock]
                    for e, op in code["actions"].items()):
                return False
            for i, (lo, hi) in enumerate(pairs):
                a, b = alternatives[timed.axis(event, 0, i)]
                if lo < a or hi > b:
                    return False
            matched = True
    return True


def _timing_bound(codes, pool):
    """An adversary can keep the larger half of one interval per answer.

    If a rival copies all informative answers, at least one separate question
    must distinguish it. First-disagreement questions have a common prefix.
    """
    best = None
    for family in pool:
        rank, bounds = family["rank"], family["ranges"]
        if codes[rank]["family"] != "timed" or family["remaining"] == 1:
            continue
        steps = sum((hi - lo).bit_length() for lo, hi in bounds.values())
        rival = next((f["rank"] for f in pool if f["rank"] != rank and
                      _copies_timing(codes[rank], bounds, codes[f["rank"]], f["ranges"])), None)
        depth = steps + int(rival is not None)
        if best is None or depth > best["depth"]:
            best = dict(rank=rank, intervals=steps, rival=rival, depth=depth)
    return best


def extend(laws, target, question, value):
    """Include accepted histories when locating the first gap in later questions."""
    if value == "exclude":
        return laws
    probe = dict(question, number=len(laws) + 1, prefix=len(question["history"]))
    rule = answer_law(target, question["history"], probe, value, ())
    return [*laws, dict(model=rule)]


def build(first, laws, target, codes, excluded, depth, slots, *, budget=MAX_POLICY_CELLS):
    """Expand only predicted numeric answers. New exclusions require a fresh tree."""
    total = first["remaining"]
    if total > _capacity(codes, first["structures"]):
        return dict(state="limited", reason="Too many programs to replay a complete tree."), None
    used = first["cells"]
    limited = dict(state="limited", reason="The decision tree exceeded its symbolic budget.")
    if used > budget or first["state"] == "incomplete":
        return limited, None
    nodes = [{}]
    counts = Counter()
    unresolved = 0
    pending = [(0, first, laws, 0)]
    while pending:
        index, row, active, level = pending.pop()
        node = nodes[index]
        node["remaining"] = row["remaining"]
        if row["state"] != "asking" or level == slots:
            node["structures"] = row["structures"]
            if row["state"] == "resolved":
                counts[level] += 1
            else:
                unresolved += row["remaining"]
            continue
        q = row["question"]
        node.update(history=q["history"], event=q["event"], us=q["us"], after_us=q["after_us"], branches={})
        for choice in q["choices"]:
            value = choice["value"]
            if level + 1 == slots or choice["remaining"] == 1:
                # No further question can be asked at this leaf.
                child = dict(choice, state="resolved" if choice["remaining"] == 1 else "capacity")
                following = active
            else:
                following = extend(active, target, q, value)
                child = joint_search.search(following, codes, choice["structures"], excluded, depth, {},
                                            budget=min(first["budget"], budget - used))
                if child["state"] == "incomplete":
                    return limited, None
                used += child["cells"]
            node["branches"][str(value)] = len(nodes)
            pending.append((len(nodes), child, following, level + 1))
            nodes.append({})
    _replay(nodes, codes, first["structures"])
    summary = dict(state="partial" if unresolved else "complete", nodes=len(nodes), cells=used,
                   resolved=total - unresolved, unresolved=unresolved,
                   histogram={str(k): counts[k] for k in sorted(counts)})
    if not unresolved:
        lower = _lower_bound(codes, first["structures"], total)
        if witness := _timing_bound(codes, first["structures"]):
            summary["timing_bound"] = witness
            lower = max(lower, witness["depth"])
        summary.update(worst_case=max(counts), lower_bound=lower, optimal=lower == max(counts))
    return summary, nodes


def basis(rounds, record, codes, initial):
    """Cover every alternative with at least one recorded history that rejects it."""
    answers = [(before, after["decision"]) for before, after in zip(rounds, [*rounds[1:], record])
               if "law" in after["decision"]]
    if sum(f["remaining"] for f in initial) > _capacity(codes, initial) or len(answers) > 16:
        return []
    masks, goal, accepted = [0] * len(answers), 0, []
    for i, (rank, values, code) in enumerate(programs(codes, initial)):
        rejected = False
        for j, (before, answer) in enumerate(answers):
            if _observe(code, before["question"]) != answer["value"]:
                masks[j] |= 1 << i
                rejected = True
        if rejected:
            goal |= 1 << i
        else:
            accepted.append((rank, values))
    winner, = record["structures"]
    if accepted != [(winner["rank"], {e: pair[0] for e, pair in winner["ranges"].items()})]:
        raise ValueError("replaying the full history did not recover the selected program")
    return [(answers[i][0]["number"], answers[i][1]["law"]) for i in _minimum(masks, goal)]
