# Which condition could be missing?

A 400 mm parcel at the east station goes through automatically. A
401 mm chilled parcel at the west station goes to manual inspection.
The current model predicts automatic handling for both. **Width,
temperature and station all changed.** Which one matters?

Grap can propose small revisions to a failed model, choose a controlled
experiment and test its predictions on fresh readings. A proposal
remains a hypothesis. The original conflict stays visible. All readings
in this guide are synthetic.

To let Grap choose and score one measurement at a time, run the
[autonomous investigation](autonomous-investigation.md) on the same
parcels. The walkthrough below shows how to inspect each step manually.

When the inputs are timestamped recordings, try
[discovering hidden variables](hidden-variables.md). Grap can reconstruct
timing, event history and the latest sensor readings at each decision.

## Find the first distinguishing test

Use Python 3.11 or newer at the repository root. Start with the
[parcel cases and original model](../examples/decision-checks/diversion.json)
and the [first two readings](../examples/decision-checks/diversion-fit.csv).

```powershell
$p = 'examples/decision-checks'
$train = @('--observations', "$p/diversion-fit.csv")
$fit = @("$p/diversion.json", '--explain') + $train
python scripts/check_decisions.py @fit --out target/parcel-fit
python scripts/check_decisions.py @fit --check target/parcel-fit
```

Open `target/parcel-fit/review.html`. The two commands return **1**
because the original model conflicts with the evidence. A successful
`--check` also prints a reproduction message. Exit 2 indicates an input
or reproduction error. Choose a fresh directory for each `--out`.

The search finds three equally short ways to send the second parcel to
inspection. The full answer tables are in `hypotheses.json`.

| Send a parcel to manual inspection when… | Chilled, 400 mm, east | Ambient, 400 mm, west | Ambient, 401 mm, east |
| --- | --- | --- | --- |
| H1 · The station is west | Auto | Manual | Auto |
| H2 · The parcel is chilled | Manual | Auto | Auto |
| H3 · Width exceeds 400 mm | Auto | Auto | Manual |

The last column is the explicit check in the question. H1 and H2 agree
on it, yet they predict different outcomes at the west station. The
discovery planner distinguishes **entire prediction tables**.

1. Keep the 400 mm parcel at the east station. Chill it. This costs 1.
   Manual inspection would leave only H2.
2. If the result is automatic, send an ambient 400 mm parcel west.
   This costs 2. Manual inspection leaves H1. Automatic handling leaves H3.

The worst-case cost is **3**. Testing width first costs 5 by itself.
The cost applies if one of the proposed tables is right. A result
outside the predicted branches can refute all of them.

## Challenge the surviving explanation

Use `--holdout` for fresh observations. The same fitting inputs produce
the same proposed tables each time. The new results can eliminate
proposals and change the next test. They cannot change a forecast.

```powershell
$cold = $fit + @('--holdout', "$p/diversion-cold.csv")
$west = $cold + @('--holdout', "$p/diversion-west.csv")
$rejected = $west + @('--holdout', "$p/diversion-challenge.csv")
python scripts/check_decisions.py @cold --out target/parcel-cold
python scripts/check_decisions.py @west --out target/parcel-west
python scripts/check_decisions.py @rejected --out target/parcel-refuted
```

The [chilled parcel](../examples/decision-checks/diversion-cold.csv)
passes automatically. The [west station](../examples/decision-checks/diversion-west.csv)
sends the ambient parcel to inspection. H1 alone remains.

Grap now proposes a way to challenge H1. Keep the parcel at the west
station and change its width from 400 to 402 mm. H1 predicts manual
inspection. The [402 mm result](../examples/decision-checks/diversion-challenge.csv)
is automatic. **All three proposals have failed.** Compare the
`hypotheses.json` files in the four reports. Their bytes are identical.

## Start a new round

Promote the previous tests to fitting observations explicitly. Reserve
the two unused cases for a separate check.

```powershell
$more = @('--observations', "$p/diversion-cold.csv", '--observations', "$p/diversion-west.csv")
$more += @('--observations', "$p/diversion-challenge.csv")
$revised = $fit + $more
$checked = $revised + @('--holdout', "$p/diversion-check.csv")
python scripts/check_decisions.py @revised --out target/parcel-revised
python scripts/check_decisions.py @checked --out target/parcel-checked
python scripts/check_decisions.py @checked --check target/parcel-checked
```

The shortest remaining rule sends parcels to inspection at **the west
station when width is at most 401 mm**. With temperature fixed, it
predicts different results for 401 mm parcels at the two stations.
Both [fresh readings](../examples/decision-checks/diversion-check.csv)
match. The original model still fails. Evaluate the revised answer
table separately to see what the evidence now supports.

```powershell
$proposed = @('target/parcel-revised/hypotheses.json') + $train + $more
$proposed += @('--observations', "$p/diversion-check.csv")
python scripts/check_decisions.py @proposed --out target/parcel-replay
python scripts/check_decisions.py @proposed --check target/parcel-replay
```

This last evaluation returns **0**. The east station's 400 and 401 mm
readings directly verify the stated requirement. A match on seven cases
does not establish the physical cause or the true boundary for every
width. Another control policy could agree on these inputs.

## Break a correlation with a new input

Suppose that every chilled parcel in the available cases also went west.
The station and temperature rules would give identical forecasts.
Try a smaller catalog with `mcp-server` on your Python path.

```python
import json
from pathlib import Path
from grap_mcp.evidence import decisions

spec = json.loads(Path("examples/decision-checks/diversion.json").read_bytes())
keys = ["reference", "diverted", "wide"]
spec["cases"] = {k: spec["cases"][k] for k in keys}
spec["models"] = {"normal": dict.fromkeys(keys, "auto")}
rows = [
    {"case": "reference", "answer": "auto", "source": "A"},
    {"case": "diverted", "answer": "manual", "source": "B"},
    {"case": "wide", "answer": "auto", "source": "C"},
]
discovery = decisions.analyze(spec, rows, explain=True)["discovery"]
assert len(discovery["candidates"]) == 1
assert len(discovery["candidates"][0]["rules"]) == 2
print(discovery["contrast"])
```

Grap suggests taking the diverted 401 mm parcel at the west station
and changing only `chilled` to `false`. This combination is absent from
the smaller catalog. Assuming the original model would send it through
automatically, the temperature rule predicts automatic handling and the
station rule predicts manual inspection. Check that the input and that
baseline prediction are valid before running the experiment.

## Try the release policy

The [release decision](decision-checks.md#challenge-the-conclusion) also
contains a conflict. Run the same search without specifying any fields
to investigate.

```powershell
$p = 'examples/decision-checks'
$gate = @("$p/release.json", '--explain', '--observations', "$p/observations.csv")
$gate += @('--observations', "$p/exception.csv")
python scripts/check_decisions.py @gate --out target/release-explanation
```

One proposal keeps the signature policy but blocks any preview that
it would otherwise admit. A preview of the fully ready build costs 1
and tests a new consequence of this rule. If admitted, it refutes
the proposal under exact readings.

## How Grap searches

- Use [a decision question](decision-checks.md#supply-your-own-question)
  with named models. Include unmeasured cases and measurement costs.
  A blank `record.csv` from the first run binds observations to those
  inputs. In Python call `decisions.analyze(spec, readings, explain=True,
  holdout=fresh)` and inspect `result["discovery"]`.
- Grap first checks whether the observations could fit any fixed answer
  per case. If the readings themselves conflict beyond the
  [fault allowance](uncertainty.md#describe-the-uncertainty), check the
  sources and missing context. Adding a condition cannot separate two
  identical inputs.
- For each original model or completion, replace one predicted label
  with another, either everywhere that label occurs or under one or two
  simultaneous conditions. Uniform integer and decimal fields support
  `<=` and `>` cuts between distinct listed values. Other fields use
  typed equality. The search uses the supplied input grid, original
  predictions and fitting readings. Expected answers never train a rule.
- Keep the alternatives needing the fewest faulty sources, then the
  fewest conditions. These are preferences for simplicity. They assign
  no probabilities. Every tied rule is kept under its prediction table.
  An H number identifies a table within one fit and can change on refit.
- Held-out sources must be disjoint from fitting sources. Group repeated
  observations that can fail together under the same ID. The fault
  allowance is shared across both sets. An interval excluding a forecast
  contradicts it. An interval containing that forecast and other labels
  remains inconclusive for that forecast.
- When several tables survive, an optimal plan minimizes the worst
  additional cost with fresh sources returning one label each. Follow
  `discovery.plan.steps` from index 0. A leaf identifies a hypothesis.
  A single surviving table can instead suggest the cheapest untested
  departure from a parent model. The report names a measured one-field
  control when available.
- Sometimes two rules for the same model agree everywhere on the grid.
  Grap can suggest changing one input on an observed case to break
  that correlation. Confirm the combination is feasible and check the
  required baseline prediction before adding the case. This suggestion
  has no assumed cost and contributes no evidence. With explicit costs
  and model dependencies, the [investigation runner](experiment-invention.md)
  can generate these combinations and ask for fresh measurements.
- A search considers at most 64 distinct labels for exact questions,
  64 tied prediction tables and 1,024 tied rules. It has a default budget
  of 250,000 work units for predicates, candidate checks and scoring.
  [Uncertainty limits](uncertainty.md#read-the-plans) apply to partial
  models and adaptive plans. A limited search reports no winner.
  `no_match` means the tested rule family failed. Multiple independent
  changes, a missing input or hidden state may require a richer model.
- The original decision always uses all readings. `--check` reproduces the
  optional proposal file as well as the report, review and worksheet.
  For `--designs` the worksheet remains bound to its original search
  report. Use `--holdout` in that context to keep the same input binding.
- With [graph export](decision-checks.md#read-the-result), follow
  `proposes` then `revises` to the parent model, or `forecasts` to the
  cases. `holdout_example` gives one reading per outcome and its count.
  `distinguish_next` and `challenge_next` identify experiments. Proposals
  have a separate node type from the models supplied by the engineer.
