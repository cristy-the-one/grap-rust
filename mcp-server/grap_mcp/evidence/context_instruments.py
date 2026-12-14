"""Translate a supported explanation or an evidence gap into a capture request."""


def _instruction(name, config):
    kind, _, key = name.partition(".")
    if kind == "value":
        age = config["max_age_us"].get(key)
        limit = f" at most {age} us old" if age is not None else " since reset"
        return f"Sample {key} before the decision. Record its timestamp and use the latest value{limit}."
    if kind == "mode":
        return f"Latch the most recent event among {', '.join(config['modes'][key])} since reset."
    return {
        "elapsed_us": "Record elapsed microseconds from reset.",
        "gap_us": "Time the gap since the preceding input or reset in microseconds.",
        "previous": "Record the preceding input or START at reset.",
        "count": f"Count earlier {key} events since reset, excluding the current input.",
        "streak": f"Count consecutive {key} inputs immediately before the decision.",
        "age_us": f"Record microseconds since the last {key} input.",
    }[kind]


def recommend(report):
    config, fit = report["config"], report["fit"]
    request = dict(target=config["target"], state=report["state"])
    if report["collisions"]:
        modes = report.get("observed_modes") or fit["latent"]
        return dict(request, state="startup", minimum=modes["minimum"], bits=modes["bits"],
                    action="Replay the conflicting prefixes from reset. Capture startup configuration, "
                           "persistent state and reset cause before the first input. Check timing and dropped events.")
    if "witness" in fit:
        left, right = [report["training"][i]["values"] for i in fit["witness"]]
        missing = [v for v, c in fit["catalog"].items()
                   if c["state"] == "missing" and v.startswith(("value.", "mode."))]
        disabled = [v for v, c in fit["catalog"].items() if c["state"] == "disabled"
                    and None not in (left[v], right[v]) and left[v] != right[v]]
        return dict(request, missing=missing, disabled=disabled,
                    action="Fill the gaps or enable a distinguishing variable. If neither is available, "
                           "capture earlier event order and configuration changes.")
    if not fit["candidates"]:
        return dict(request, action=fit.get("reason", "No sufficient combination within max_terms. "
                                           "Try more conditions or measure another signal."))
    choice = fit["candidates"][0]["id"]
    if validation := report.get("holdout"):
        choice = validation["recommendation"]
        if not choice:
            return dict(request, action="Check the held-out discrepancies and measure uncovered ranges "
                                        "before choosing instrumentation.")
    candidate = next(c for c in fit["candidates"] if c["id"] == choice)
    variables = candidate["variables"]
    actions = [dict(variable=v, cost=config["costs"][v], action=_instruction(v, config)) for v in variables]
    return dict(request, candidate=choice, cost=candidate["cost"], variables=variables, measurements=actions,
                action=("Record these variables just before each target. Preserve run boundaries and sample order."
                        if variables else "One output was observed. Vary the operating conditions before inferring a dependency."))
