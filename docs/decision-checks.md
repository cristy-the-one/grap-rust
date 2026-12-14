# Which input changes the decision?

Consider four possible policies for admitting a build to a release queue.
They agree that broken tests block a ready build and renaming a tag leaves
the decision unchanged. They disagree about signatures and reviews.

**Grap can settle all four comparisons with at most three units of
diagnostic cost.** The deciding observation can be a cheap preview of a
different build. The report keeps that inference separate from testing
the actual release. All examples here are synthetic.

The examples below use exact labels. For intervals, incomplete predictions,
repeated measurements from fallible sources or several workload profiles,
see [reasoning under uncertainty](uncertainty.md).
For a budgeted sequence of measurements, see
[autonomous investigation](autonomous-investigation.md).

## Try a decision with several explanations

Run from the root with Python 3.11 or newer. The decision engine and
offline review use the standard library. Choose a fresh directory for
each `--out`.

```powershell
$p = 'examples/decision-checks'
python scripts/check_decisions.py "$p/release.json" --out target/gate-open
$readings = @("$p/release.json", '--observations', "$p/observations.csv")
python scripts/check_decisions.py @readings --out target/gate-measured
python scripts/check_decisions.py @readings --check target/gate-measured
```

Open `target/gate-open/review.html`. The [question file](../examples/decision-checks/release.json)
describes the cases, four candidate policies and two explicit checks.
The first command exits with status 1 because decisions remain open.

| Case compared with the ready build | Before measurement | After the [five readings](../examples/decision-checks/observations.csv) |
| --- | --- | --- |
| Tests fail | Must change | Measured change, check passed |
| Tag changes | Must hold | Measured hold, check passed |
| Signature missing | Depends on policy | Predicted change, supported by unsigned preview |
| Review missing | Depends on policy | Predicted change, supported by unreviewed preview |

The two preview experiments cost 1 and 2. A release costs 6. The planner
first asks for `try_unsigned`.

- If admitted, only the `review` policy remains. The signature does not
  affect admission in this comparison. Removing review does.
- If blocked, try `try_unreviewed`. Admission leaves `signature`. A second
  block leaves `both` and `legacy`. These two disagree about the regular
  preview, yet **agree on all requested effects**, so the planner stops.

The diagnostic cost covers the questions needed to settle the effects
*within the models*. The directly checked requirements still need the
three release readings `ready`, `broken` and `renamed`. The five readings
in the example cover both goals.

### Challenge the conclusion

```powershell
python scripts/check_decisions.py @readings --observations "$p/exception.csv" --out target/gate-conflict
```

The [extra release](../examples/decision-checks/exception.csv) succeeds
without review even though the corresponding preview was blocked. No
listed policy fits both observations. Grap names this pair as sufficient
to expose the conflict. It retains measured results and withdraws the
prediction about the unmeasured unsigned release. Inspect the readings,
check that the environments match, then reconsider the policies.

Add `--explain` to investigate the missing condition. The
[release example](missing-conditions.md#try-the-release-policy) proposes
a rule for previews and a fresh experiment that could rule it out.

## Check observed behavior without a model

```powershell
python scripts/check_decisions.py "$p/sorter.json" --observations "$p/sorter.csv" --out target/sorter
```

The [parcel specification](../examples/decision-checks/sorter.json) gives
three cases and their expected lanes. It omits models and explicit pairs.
Grap automatically compares inputs that differ in one field.

| Input | Expected | [Recorded](../examples/decision-checks/sorter.csv) | Result |
| --- | --- | --- | --- |
| 400 mm, white label | Lane A | Lane A | Baseline |
| 401 mm, white label | Lane B | Lane C | Changed to the wrong lane |
| 400 mm, blue label | Lane A | Lane A | Control passed |

The first pair fails even though the output changed. The two edited cases
differ in width **and** label, so Grap never attributes the difference
between those cases to one factor. With missing data and no models,
the plan lists each necessary endpoint once and flags unavailable cases.

## Find interactions in an existing schedule

First [run the architecture search](architecture-synthesis.md#run-and-replay).
Then use the generated report as a decision table.

```powershell
python scripts/check_decisions.py --designs target/architecture/report.json --out target/design-effects
```

Grap compares the chosen design with each one-field edit, then each such
neighbor with the variants that add a second edit. For D166 that gives
51 designs and 90 comparisons. In 26 comparisons feasibility changes.
In 64 it stays the same. A rejection can have a different cause on each
side. The report carries the first failing check from the search.

| Render priority | Graphics at 76 ms | Graphics at 75.25 ms | Effect of moving graphics earlier |
| ---: | --- | --- | --- |
| 2 | D166 meets limits | D165 misses the render deadline by 1.6 ms | Changes feasibility |
| 0 | D168 meets limits | D167 meets limits | Preserves feasibility |

All other settings match. This four-case comparison explains why raising
render priority can remove the need to shift graphics. Moving render to
the spare CPU has a similar effect. The adapter treats the search results
as predictions. Reproduce the input with `learn_traces.py --check` to
audit the original workload and schedules. The decision review reads
the supplied report without running a new simulation.

## Supply your own question

Start with the [release policy](../examples/decision-checks/release.json)
or [sorter](../examples/decision-checks/sorter.json). All files use UTF-8.

- `question` states the decision and its scope. Put any fixed context that
  affects interpretation here, including the system version if relevant.
- `cases` maps unique IDs to `inputs`. Every case has the same named fields
  and a distinct combination of values. Values can be nonempty strings,
  finite numbers or Booleans. Use consistent types and units. An integer,
  a decimal and a Boolean are distinct types. IDs and field names start
  with a letter and use up to 64 ASCII letters, digits, dots, dashes or
  underscores.
- Optional case properties are `expected` for the required answer and
  `cost` for the cost of a new measurement. Cost defaults to 1. Use a
  positive integer up to a billion, or `null` if a new measurement is
  unavailable. Existing evidence still counts.
- Optional `checks` select ordered pairs by `base` and `edit`. Each must
  change exactly one field. Use `expect` with `change` or `hold` to state
  a requirement. The reader rejects reversed duplicates and inconsistent
  expectations. Omitting `checks` selects all one-field comparisons.
- Optional `models` map model names to complete predictions for every case.
  Each model represents one deterministic alternative. Answers are exact,
  case-sensitive strings. The engine compares both endpoints **within
  each model** before checking agreement across models. A model predicting
  A → B and another predicting B → A agree that the answer changes.
  Models never vote, and expected answers never filter the candidates.
- Optional [`uncertainty`](uncertainty.md#describe-the-uncertainty) declares
  the possible outcomes. This allows partial predictions and adds a
  `possible` column to the worksheet. The following rules for exact
  readings and conflicts apply when this option is absent.

### Collect evidence

Run once without observations. Fill a copy of `record.csv`. Keep the case
ID and input digest unchanged. Supply an answer and its source reference,
or just a source to record an inconclusive attempt. An entirely blank
answer and source leave the case unmeasured. Include every file you want
to retain using repeated `--observations`. Input digests bind the question,
case ID and typed inputs. Revising a prediction or expected label keeps
existing readings usable. For `--designs` the original report digest also
binds the worksheet.

Repeated equal answers keep their provenance. Conflicting readings of a
single case suspend model inference. A conflict across cases produces an
inclusion-minimal set that rules out every listed model. Removing any one
case **from that set** restores at least one candidate. A forced prediction
similarly identifies sufficient readings to exclude all opponents. Another
smaller explanation may exist.

### Read the result

- `report.json` contains inputs, file digests, observations with CSV line
  numbers, model exclusions, predicted transitions and the measurement
  plan. The HTML highlights one matched four-case example per ordered pair
  of interacting fields. The two comparisons must use the same edit, with
  only one other input varying between them. The result is local to these
  cases and assumptions.
- `resolved` means every requested effect is settled and every explicit
  expectation has passed. An unscored conditional prediction can be
  resolved. `pending` means explicit checks still need measurements.
  `open` means some effects remain unknown or model-dependent. `failed`
  indicates an observed violation. `conflict` takes precedence. The
  command exits with 0 for `resolved`, 1 for the other analysis states
  and 2 for invalid inputs or an unsuccessful reproduction.
- The planner minimizes worst-case **total** cost over adaptive sequences
  of available tests, breaking ties by first cost and case ID. It partitions
  remaining models by each test's answers, recursively solves the hardest
  branch and reuses solved subsets. A pair with different conclusions but
  identical available answers proves that full resolution is impossible.
  Grap lists the unavailable observations that separate that pair.
- Use at most 256 cases, 64 input fields, 64 models, 1,024 checks and
  4,096 observations from up to 64 CSV files. Files share a 32 MiB limit.
  These bounds apply to the selected neighborhood in design mode. Narrow
  the original search if it exceeds them. Planning stops after a budget
  of 250,000 answer-group inspections. A `limited` plan claims no optimum.
- `--check` regenerates all three text artifacts from the same explicit
  files and compares their bytes. This checks reproducibility. It cannot
  establish whether a reading was authentic or the alternatives exhaustive.
  With [pygrap installed](instrumentation.md#build-the-python-extension),
  add `--graph` to a new `--out` run. In the measured release example start
  at `checks["3"]` in `graph-index.json` and follow `supported_by` then
  `measured_by` to the preview. `edits_to` points to the still unmeasured
  release. The native graph is a derived index outside the byte check.

### Reuse the engine from Python

With `mcp-server` on your Python path, the same analysis works on ordinary
dictionaries. Use `None` for an inconclusive observation. To compare a
live predictor with independent expected outputs, see the shared
[paired scorer](../mcp-server/grap_mcp/evidence/paired.py) and the
[retrieval and scheduling experiment](geometric-reasoner-review.md#what-the-method-caught-in-grap).

```python
import json
from pathlib import Path
from grap_mcp.evidence import decisions

question = json.loads(Path("examples/decision-checks/release.json").read_bytes())
rows = [{"case": "try_unsigned", "answer": "block", "source": "synthetic preview A"}]
study = decisions.analyze(question, rows)
assert study["plan"]["tree"]["case"] == "try_unreviewed"
assert study["plan"]["worst_cost"] == 2
```
