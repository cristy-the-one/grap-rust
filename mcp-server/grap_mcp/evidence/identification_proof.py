"""Check a bounded behavioral claim from reset runs without invoking the learner."""

from itertools import combinations

from . import identification_inputs as contract


FORMAT = "grap-identification-proof-v1"
RESET_FORMAT = "grap-reset-proof-v1"
FAULT_FORMAT = "grap-fault-proof-v1"


def _require(ok, reason):
    if not ok:
        raise ValueError(f"invalid identification proof: {reason}")


def _word(word, menu):
    _require(isinstance(word, list) and len(word) <= contract.MAX_LENGTH
             and all(isinstance(k, str) and k in menu for k in word), "unknown input sequence")
    return tuple(word)


def _replay(runs, menu, rows, limit):
    """Count complete matching transcripts independently of the learner's votes."""
    _require(isinstance(runs, list), "expected reset runs")
    labels, refs, sources = {(): 0}, {}, set()
    counts, excluded = {}, []
    steps = 0
    for run in runs:
        _require(isinstance(run, dict) and set(run) == {"inputs", "outputs", "source"}, "invalid reset run")
        contract.validate_run(menu, **run)
        source = run["source"]
        steps += len(run["inputs"])
        _require(source not in sources and steps <= contract.MAX_STEPS, "repeated source or too many steps")
        sources.add(source)
        prefix = ()
        for key, value in zip(run["inputs"], run["outputs"], strict=True):
            edge = rows[labels[prefix]][key]
            if value != edge["output"]:
                excluded.append(source)
                _require(len(excluded) <= limit, "measurement disagrees with table beyond the fault limit")
                break
            prefix += (key,)
            labels[prefix] = edge["to"]
            refs.setdefault(prefix, (value, source))
            counts[prefix] = counts.get(prefix, 0) + 1
    for word, count in counts.items():
        if count <= limit:
            del labels[word], refs[word]
    return labels, refs, excluded


def _separators(access, pairs, refs, menu):
    missing = set(combinations(range(len(access)), 2))
    suffixes = [set() for _ in access]
    _require(isinstance(pairs, list) and len(pairs) == len(missing), "need one distinction per pair")
    for pair in pairs:
        _require(isinstance(pair, dict) and set(pair) == {"states", "suffix", "outputs", "sources"}, "bad distinction")
        indices = pair["states"]
        _require(isinstance(indices, list) and all(type(i) is int for i in indices) and tuple(indices) in missing,
                 "invalid state pair")
        missing.remove(tuple(indices))
        word = _word(pair["suffix"], menu)
        _require(word and all(access[i] + word in refs for i in indices), "missing separating observation")
        evidence = [refs[access[i] + word] for i in indices]
        _require(pair["outputs"] == [x for x, _ in evidence] and all(type(x) is int for x in pair["outputs"])
                 and pair["sources"] == [s for _, s in evidence] and evidence[0][0] != evidence[1][0],
                 "the cited measurements do not separate the states")
        for i in indices:
            suffixes[i].add(word)
    return suffixes


def verify(certificate):
    """Return checked counts, or reject an unsupported table or state bound."""
    fields = {"format", "profile", "model", "access", "distinctions", "runs"}
    _require(isinstance(certificate, dict) and fields <= set(certificate), "missing certificate fields")
    profile, rows = certificate["profile"], certificate["model"]
    contract.validate(profile)
    _require("max_states" in profile, "a model needs a repeatable starting state")
    limit = contract.fault_limit(profile)
    expected = FORMAT
    if limit is not None:
        fields.add("excluded_sources")
        expected = RESET_FORMAT if "resets" in profile else FAULT_FORMAT
    _require(set(certificate) == fields and certificate["format"] == expected, "unknown certificate format")
    bound, menu = profile["max_states"], profile["inputs"]
    _require(isinstance(rows, list) and 1 <= len(rows) <= bound, "state count")
    for row in rows:
        _require(isinstance(row, dict) and row.keys() == menu.keys(), "incomplete row")
        for edge in row.values():
            _require(isinstance(edge, dict) and set(edge) == {"output", "to"} and type(edge["to"]) is int
                     and 0 <= edge["to"] < len(rows) and type(edge["output"]) is int, "invalid transition")
    labels, refs, excluded = _replay(certificate["runs"], menu, rows, limit or 0)
    _require(certificate.get("excluded_sources", []) == excluded, "exclusions disagree with replay")
    _require(isinstance(certificate["access"], list) and len(certificate["access"]) == len(rows), "state access")
    access = [_word(p, menu) for p in certificate["access"]]
    _require(not access[0] and all(labels.get(p) == i for i, p in enumerate(access)), "unreachable state")
    pairs = certificate["distinctions"]
    suffixes = _separators(access, pairs, refs, menu)

    # The access runs reach n different physical states. Every other reachable
    # state lies within m-n inputs of that set. Check all their outgoing steps
    # and one layer of destinations. Two different labels on the same physical
    # state would disagree on a shared, actually measured suffix.
    frontier = set(access)
    checked = set()
    transitions = signatures = 0
    for depth in range(bound - len(rows) + 2):
        following = set()
        for word in frontier:
            _require(word in labels, "missing transition measurement")
            for suffix in suffixes[labels[word]]:
                _require(word + suffix in labels, "missing continuation measurement")
                signatures += 1
            if depth <= bound - len(rows):
                following.update((*word, key) for key in menu)
                transitions += len(menu)
        checked.update(frontier)
        frontier = following - checked
    result = dict(states=len(rows), max_states=bound, pairs=len(pairs), prefixes=len(refs),
                  transitions=transitions, signatures=signatures)
    if limit is not None:
        result.update(fault_limit=limit, excluded_sources=excluded)
    if "resets" in profile:
        effects = {}
        for key in profile["resets"]["test"]:
            image = {row[key]["to"] for row in rows}
            effects[key] = "retains" if len(image) > 1 else "restores" if image == {0} else "reinitializes"
        result["effects"] = effects
    return result
