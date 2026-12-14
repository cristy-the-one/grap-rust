"""Executable checks for the cross-domain perturbation experiment."""

from pathlib import Path
import runpy

import pytest


experiment = runpy.run_path(str(Path(__file__).resolve().parents[2] / "docs/experiments/paired_checks.py"))
Trial, score = experiment["Trial"], experiment["score"]


def test_a_changed_answer_can_still_be_wrong_and_an_unknown_is_never_a_pass():
    trial = Trial(1, 2, 3, "yes", "no")
    for wrong in ("maybe", None):
        result = score([trial], {1: "yes", 2: wrong, 3: "yes"}.get)
        assert result["control"] == 1 and result["change"] == result["both"] == 0
        assert result["unresolved"] == int(wrong is None)
    # The change and control are both correct, but the original is wrong.
    result = score([trial], {1: "no", 2: "no", 3: "yes"}.get)
    assert result["base"] == result["change"] == result["control"] == result["both"] == 0


def test_bad_keys_and_reversed_pairs_are_rejected_before_prediction():
    base = Trial("a", "b", "c", "one", "two")
    for other in (base, Trial("b", "a", "d", "two", "one"), Trial("b", "d", "e", "three", "one"),
                  Trial("x", "y", "x", "one", "two"), Trial("x", "y", "z", "one", "one")):
        with pytest.raises(ValueError):
            score([base, other], lambda _: pytest.fail("invalid cases reached prediction"))


def test_controls_expose_wrong_decision_rules_across_domains():
    report = experiment["run"]()
    for name in ("indexed_typed", "sharded_typed", "scheduled"):
        row = report[name]
        assert row["unresolved"] == 0 and row["both"] == row["trials"] > 0
    for name in ("indexed_unfiltered", "sharded_unfiltered"):
        row = report[name]
        assert row["base"] == row["trials"] and row["change"] == row["control"] == 0
        assert row["first_failure"]["actual"] == ["A", "A", "C"]
    load = report["load_only"]
    assert load["change"] == 0 and load["control"] == load["trials"] // 2
