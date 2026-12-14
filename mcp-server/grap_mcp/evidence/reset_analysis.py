"""Matched restart trials, direct witnesses and recovery from an unknown prior state."""

from heapq import heappop, heappush

from .identification_inputs import MAX_LENGTH


def _cost(menu, word):
    return sum(menu[key]["cost"] for key in word)


def contrast(menu, evidence, restart):
    """Match only responses strictly after the restart. Its acknowledgement can vary."""
    groups = {}
    for word, (output, _) in evidence.samples.items():
        for i, key in enumerate(word[:-1]):
            if key != restart:
                continue
            before, suffix = word[:i], word[i + 1:]
            by_value = groups.setdefault(suffix, {})
            arm = _cost(menu, before), len(before), before
            if output not in by_value or arm < by_value[output]:
                by_value[output] = arm

    best = None
    for suffix, answers in groups.items():
        if len(answers) < 2:
            continue
        a, b = sorted(answers.values())[:2]
        price = a[0] + b[0] + 2 * _cost(menu, suffix)
        option = price, len(suffix), suffix, a[2], b[2]
        if best is None or option < best:
            best = option
    if best is None:
        return None
    _, _, suffix, left, right = best
    arms = []
    for before in (left, right):
        word = (*before, restart, *suffix)
        arms.append(dict(before=list(before), output=evidence.samples[word][0],
                         sources=evidence.support[word][:evidence.limit + 1]))
    return dict(suffix=list(suffix), arms=arms)


def _recovery(menu, rows, destinations):
    """Shortest cost path in the subset machine to the original starting state."""
    start = tuple(sorted(set(destinations)))
    queue, seen = [(0, 0, (), start)], set()
    while queue:
        cost, length, word, states = heappop(queue)
        if states in seen:
            continue
        seen.add(states)
        if states == (0,):
            return dict(inputs=list(word), cost=cost)
        for key, action in menu.items():
            following = tuple(sorted({rows[i][key]["to"] for i in states}))
            if following not in seen:
                heappush(queue, (cost + action["cost"], length + 1, (*word, key), following))


def findings(profile, evidence, rows=None):
    results = {}
    for key in profile["resets"]["test"]:
        item = results[key] = dict(effect="unresolved")
        if witness := contrast(profile["inputs"], evidence, key):
            item.update(effect="retains", witness=witness)
        if rows:
            destinations = [row[key]["to"] for row in rows]
            item.update(destinations=destinations, recovery=_recovery(profile["inputs"], rows, destinations))
            if len(set(destinations)) == 1:
                item["effect"] = "restores" if destinations[0] == 0 else "reinitializes"
    return results


def _design(menu, restart, access, pairs):
    """Insert a restart before a continuation that already separates two histories."""
    options = []
    for pair in pairs:
        suffix = pair["suffix"]
        words = [[*access[i], restart, *suffix] for i in pair["states"]]
        if max(map(len, words)) <= MAX_LENGTH:
            options.append((sum(_cost(menu, w) for w in words), words, pair))
    if options:
        _, words, pair = min(options, key=lambda x: (x[0], x[1]))
        return dict(words=words, restart=restart, suffix=pair["suffix"], prior_outputs=pair["outputs"])


def probe(profile, evidence, plan, designs, available):
    """Test one matched pair per restart before continuing the full identification."""
    menu, options = profile["inputs"], []
    for key, result in plan["resets"].items():
        if "witness" in result:
            continue
        if key not in designs:
            if not (design := _design(menu, key, plan["access"], plan["distinctions"])):
                continue
            designs[key] = design
        pair = designs[key]
        for side, word in enumerate(pair["words"]):
            if tuple(word) in evidence.samples:
                continue
            cost = profile["reset_cost"] + _cost(menu, word)
            options.append(dict(inputs=word, cost=cost, purpose="reset_probe", side=side, comparison=pair))
    if options:
        trial = min(options, key=lambda t: (t["cost"], t["inputs"]))
        if trial["cost"] <= available or trial["cost"] < plan["next"]["cost"]:
            return trial
    return plan["next"]
