"""Independent checks of the delay bands, partial observations and separating experiments."""

from itertools import combinations, product
import random

import pytest

from grap_mcp.evidence import signal_delays as sd


def _samples(bits):
    return [dict(us=i, level=int(bit) if bit != "-" else None, line=i + 1)
            for i, bit in enumerate(bits) if bit != "."]


def _dataset(a, b, y, window=(0, 7)):
    config = dict(inputs=["a", "b"], signals={k: dict(max_gap_us=3) for k in ("a", "b", "response")},
                  delay_us=list(window))
    run = dict(id="T1/1", split="train",
               samples=dict(a=_samples(a), b=_samples(b), response=_samples(y)))
    return dict(config=config, runs=[run])


def _possible(rows, at):
    early = [r for r in rows if r["us"] <= at]
    late = [r for r in rows if r["us"] >= at]
    if early and late:
        a, b = early[-1], late[0]
        if a["level"] is not None and a["level"] == b["level"] and b["us"] - a["us"] <= 3:
            return [a["level"]]
    return [0, 1]


def _brute(samples, rule, delay):
    hits, failures = [0, 0], []
    for row in samples["response"]:
        if row["level"] is None:
            continue
        choices = [_possible(samples[k], row["us"] - delay) for k in rule["inputs"]]
        values = {int(rule["table"][int("".join(map(str, bits)), 2)]) for bits in product(*choices)}
        if len(values) == 1:
            if row["level"] not in values:
                failures.append(row["line"])
            else:
                hits[row["level"]] += 1
    return hits, failures


def _expand(ranges):
    return {i for a, b in ranges for i in range(a, b + 1)}


def test_every_band_and_exclusion_matches_brute_force_on_sparse_signals():
    rand = random.Random(703)
    for _ in range(100):
        data = _dataset(*("".join(rand.choices("..-0011", k=13)) for _ in range(3)))
        samples = data["runs"][0]["samples"]
        result = sd.analyze(data)
        for rule in result["rules"]:
            score = result["fit"]["scores"][rule["id"]]
            possible, supported = set(), set()
            counts = {}
            covered = set()
            for delay in range(8):
                hits, failures = _brute(samples, rule, delay)
                if not failures:
                    counts[delay] = hits
                    possible.add(delay)
                    if all(hits):
                        supported.add(delay)
                for ref in score["counterexamples"]:
                    low, high = ref["excluded_us"]
                    if low <= delay <= high:
                        assert ref["line"] in failures
                        covered.add(delay)
            assert covered == set(range(8)) - possible
            assert _expand(score["possible_us"]) == possible
            assert _expand(score["supported_us"]) == supported
            if possible:
                replay = score["replay"]
                options = supported or possible
                assert replay["delay_us"] == min(options, key=lambda x: (-sum(counts[x]), x))
                assert counts[replay["delay_us"]] == replay["matched"]


def test_disjoint_delays_and_unsigned_clock_limit_do_not_enumerate_ticks():
    end = 2**64 - 1
    data = _dataset("010101", "", ".....1", (0, end))
    result = sd.analyze(data)
    identity = result["fit"]["scores"]["H1"]
    assert identity["possible_us"] == [[0, 0], [2, 2], [4, 4], [6, end]]
    assert identity["state"] == "unresolved" and identity["supported_us"] == []
    data["runs"][0]["samples"]["response"][0]["us"] = end
    data["config"]["delay_us"] = [end-1, end]
    assert sd.analyze(data)["fit"]["scores"]["H1"]["possible_us"] == [[end-1, end-1]]


def test_only_equal_bracketed_inputs_establish_continuity_and_no_post_reset_history():
    assert sd._segments(_samples("1..11.0...0.-.0"), 3) == [[0, 4, 1], [6, 6, 0], [10, 10, 0], [14, 14, 0]]
    assert sd._evaluate("0001", (0, None)) == 0
    assert sd._evaluate("0001", (1, None)) is None
    data = _dataset("000", "111", "00", (1, 1))
    data["runs"].append(dict(id="T1/2", split="train", samples=dict(a=[], b=[], response=_samples("1"))))
    assert sd.analyze(data)["fit"]["scores"]["H1"]["replay"]["unknown"] == 2


def test_validation_cannot_move_a_delay_to_rescue_an_explanation():
    train = _dataset("010101", "000000", "010101", (0, 1))
    trial = _dataset("010101", "000000", ".01010", (0, 1))
    assert sd.analyze(train)["fit"]["scores"]["H1"]["possible_us"] == [[0, 0]]
    assert sd.analyze(trial)["fit"]["scores"]["H1"]["possible_us"] == [[1, 1]]
    train["runs"].append(dict(trial["runs"][0], id="H1/1", split="holdout"))
    result = sd.analyze(train)
    assert result["holdout"]["scores"]["H1"]["state"] == "refuted"
    assert result["state"] == "refuted"


def test_repeated_levels_are_insufficient_and_all_unknown_signals_stay_possible():
    data = _dataset("0000", "", "0000", (0, 0))
    result = sd.analyze(data)
    assert result["state"] == "insufficient" and not result["fit"]["supported"]
    assert result["fit"]["scores"]["H3"]["replay"]["unknown"] == 4
    assert result["fit"]["scores"]["H5"]["replay"]["matched"] == [4, 0]
    assert result["fit"]["scores"]["H6"]["state"] == "refuted"


def test_minimum_interventions_separate_all_two_input_truth_tables():
    data = _dataset("", "", "0")
    result = sd.analyze(data)
    assert len(result["rules"]) == 14 and len(result["experiments"]) == 4
    words = {tuple(p["predicted"][rule["id"]] for p in result["experiments"]) for rule in result["rules"]}
    assert len(words) == 14  # Three binary answers distinguish at most eight.
    names = list("abcd")
    rules = [dict(id=str(n), inputs=keys, table=bits) for n, (keys, bits, _) in enumerate(sd._rules(names))]
    trials = sd._experiments(dict(inputs=names, delay_us=[0, 5]), rules)
    assert len(rules) == 68
    for a, b in combinations(rules, 2):
        assert any(p["predicted"][a["id"]] != p["predicted"][b["id"]] for p in trials)


def test_unfinished_search_never_returns_an_unchecked_survivor(monkeypatch):
    monkeypatch.setattr(sd, "MAX_OVERLAPS", 0)
    with pytest.raises(ValueError, match="overlapping"):
        sd.analyze(_dataset("01", "11", "00"))
