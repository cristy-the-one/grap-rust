"""Audit a frozen controller and localize changes without assuming a state limit."""

from . import change_points, identification, identification_inputs, identification_proof, recordings


def _forecast(model, calibration, runs):
    measured = set()
    for run in calibration:
        prefix = ()
        for key in run["inputs"]:
            prefix += (key,)
            measured.add(prefix)
    for i, run in enumerate(runs, 1):
        forecast = identification.predict(model, run["inputs"])
        entry = dict(run, number=i, forecast=forecast)
        for step, (expected, observed) in enumerate(zip(forecast, run["outputs"], strict=True), 1):
            if expected != observed:
                entry["mismatch"] = dict(step=step, predicted=expected, observed=observed,
                                         measured=tuple(run["inputs"][:step]) in measured)
                break
        yield entry


def _contrasts(example, calibration, runs):
    """Cite a directly measured difference at each cut in one feasible partition."""
    excluded = set(example["excluded"])
    previous, start = {}, 0
    for end in [*example["cuts"], len(runs)]:
        answers = {}
        for run in [*calibration, *runs[start:end]]:
            if run["source"] in excluded:
                continue
            word = ()
            for key, value in zip(run["inputs"], run["outputs"], strict=True):
                word += (key,)
                answers.setdefault(word, (value, run["source"]))
        if previous:
            # Otherwise these two eras could merge with the same exclusions.
            word = min((w for w in answers if w in previous and previous[w][0] != answers[w][0]),
                       key=lambda w: (len(w), w))
            pair = previous[word], answers[word]
            yield dict(inputs=list(word), outputs=[v for v, _ in pair], sources=[s for _, s in pair])
        previous, start, calibration = answers, end, ()


def analyze(certificate, runs, *, max_faults=0, price_final=False):
    """Compare two null hypotheses, first a fixed table and then any stationary rule."""
    baseline = identification_proof.verify(certificate)
    recordings._integer(max_faults, 0, 3, "max_faults")
    if not isinstance(runs, list) or not 1 <= len(runs) <= identification.MAX_RUNS:
        raise ValueError(f"provide 1 to {identification.MAX_RUNS} chronological runs")
    calibration, profile = certificate["runs"], certificate["profile"]
    sources = {r["source"] for r in calibration}
    steps = 0
    for run in runs:
        if not isinstance(run, dict) or set(run) != {"inputs", "outputs", "source"}:
            raise ValueError("each run needs inputs, outputs and source")
        identification_inputs.validate_run(profile["inputs"], **run)
        if run["source"] in sources:
            raise ValueError("each run needs a fresh source distinct from calibration")
        sources.add(run["source"])
        steps += len(run["inputs"])
        if steps > identification_inputs.MAX_STEPS:
            raise ValueError("too many recorded steps")

    history = list(_forecast(certificate["model"], calibration, runs))
    misses = [r["number"] for r in history if "mismatch" in r]
    rejected = misses[max_faults] if len(misses) > max_faults else None
    fit = change_points.locate(calibration, runs, baseline.get("fault_limit", 0), max_faults, price_final=price_final)
    fit["example"]["contrasts"] = list(_contrasts(fit["example"], calibration, runs))
    if fit["minimum_changes"]:
        state = "change_required"
    elif rejected:
        state = "model_gap_possible"
    else:
        state = "noise_possible" if misses else "consistent"
    return dict(state=state, question=profile["question"], baseline=baseline, history=history,
                max_faults=max_faults, mismatches=len(misses), model_rejected_at=rejected, **fit)


def relearn(certificate, report, *, budget, max_states=None):
    """Start an independent study on the suffix common to all minimum-change fits."""
    profile = dict(certificate["profile"])
    if max_states is not None:
        profile["max_states"] = max_states
    if "resets" in profile:
        profile["resets"] = dict(profile["resets"], max_faults=report["max_faults"])
    elif report["max_faults"] or "max_faults" in profile:
        profile["max_faults"] = report["max_faults"]
    start = report["current_from"] - 1
    initial = [{k: row[k] for k in ("inputs", "outputs", "source")} for row in report["history"][start:]]
    reserved = [row["source"] for row in certificate["runs"] + report["history"][:start]]
    return identification.Session(profile, initial, budget=budget, reserved_sources=reserved)
