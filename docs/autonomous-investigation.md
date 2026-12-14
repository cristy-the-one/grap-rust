# Run an autonomous investigation

An east station accepts a 400 mm parcel. A west station diverts a
401 mm chilled parcel. An existing model said both would pass. How can
you tell whether width, temperature or station matters with 18 units of
measurement budget?

Grap can [plan a test](decision-checks.md), [revise a failed model](missing-conditions.md)
and [reason about unreliable readings](uncertainty.md). The
[investigation runner](../scripts/investigate.py) combines these steps.
It commits to a case and a forecast before asking for a reading. A new
observation can eliminate an explanation, trigger another search or settle
a requirement. Every round has a receipt in a replayable journal.

When the listed cases leave two explanations tied, use
[`--invent`](experiment-invention.md) to let Grap design a new
combination or narrow an interval with different measured answers.
When the same input behaves differently after earlier events, start
an [identification study](active-identification.md) with `--identify`.
It learns how the response depends on a sequence of timed inputs.

## Run five experiments

Use Python 3.11 or newer from the repository root. The examples are
synthetic. Use a fresh directory for each `--out`. The core runner needs
only the standard library.

```powershell
$p = 'examples/decision-checks'
$parcel = @("$p/diversion.json", '--observations', "$p/diversion-fit.csv")
$pool = @('--supply', "$p/diversion-cold.csv", '--supply', "$p/diversion-west.csv")
$pool += @('--supply', "$p/diversion-challenge.csv", '--supply', "$p/diversion-check.csv")
python scripts/investigate.py @parcel --budget 18 @pool --out target/parcel-study
python scripts/investigate.py --check target/parcel-study
```

Open `target/parcel-study/review.html`. The two [initial readings](../examples/decision-checks/diversion-fit.csv)
are already known. The planner sees each additional result only after
choosing its case. Each of the first three proposed rules changes the
original model in a different way.

| Round | Case and purpose | Result | What changed | Cost |
| ---: | --- | --- | --- | ---: |
| 1 | Chill the 400 mm east parcel | Auto | Temperature alone fails | 1 |
| 2 | Send the ambient 400 mm parcel west | Manual | Only the west station rule survives | 2 |
| 3 | Increase width to 402 mm at the west station | Auto | The surviving rule predicted manual. All three rules have failed. | 4 |
| 4 | Test the revised rule at 401 mm in the west | Manual | Its first fresh prediction matches | 6 |
| 5 | Verify the 401 mm east parcel against the reference | Auto | The required unchanged outcome passes directly | 5 |

The revised rule predicts inspection for **west station parcels up to
401 mm** on these cases. Round 3 refutes the first generation, G1. The
same reading then becomes part of the five observations used to fit G2.
It earns G2 no validation credit. The report retains the original
conflict, the frozen tables for both generations and each prediction made
before its measurement. A hypothesis ID such as H1 is local to its generation.

## Pause for a reading

```powershell
python scripts/investigate.py @parcel --budget 18 --out target/parcel-open
python scripts/investigate.py --resume target/parcel-open @pool --out target/parcel-continued
```

The first command returns 1 and asks for `cold`. Continuing from this
snapshot gives the same journal as running all five rounds at once.

For manual collection, give the operator the inputs from the review and
a **copy** of `record.csv`. Fill in `answer` and a fresh `source`, keep
the request and input hashes unchanged, then use
`--resume target/parcel-open --reply trial.csv --out target/parcel-next`.
An uncertain question also accepts a JSON list or interval in `possible`.
Keep the saved snapshot intact. Even another measurement of the same
case receives a different request ID.

- `--observations` supplies existing evidence on a new study.
  `--supply` accepts a [decision CSV](decision-checks.md) with input
  hashes or [JSON Lines](experiment-invention.md#supply-measurements)
  with the question and complete inputs. Only requested
  readings enter the investigation. File and row order break ties
  between readings of the same case.
- A missing requested reading pauses the session for free. A reading
  with a source and no result is an inconclusive trial and incurs its cost.
  Reusing a prior acquisition cannot buy independent corroboration.
  On resume the runner skips identical consumed trials supplied again.
- A fresh source ID must represent a separate acquisition. The software
  can check distinct labels. Independence depends on how you collected
  the evidence.

## Continue after the budget runs out

```powershell
python scripts/investigate.py @parcel --budget 3 @pool --out target/parcel-stop
python scripts/investigate.py --resume target/parcel-stop --add-budget 15 @pool --out target/parcel-finish
```

The first command stops after two trials with exit 1. The remaining
station rule has yet to face its challenge. The second explicitly adds
15 units. The journal preserves the original limit and both earlier
decisions. A larger budget from the beginning could lead to different
experiments.

Grap first seeks a plan with the smallest worst-case cost to settle the
requested effects, or to distinguish whole tables during a revision.
If a complete distinction is impossible or costs too much, it searches
the affordable sequences. It minimizes the worst remaining disagreement
over possible answers. For every pair of possible worlds that disagree
on the objective, count the product of their weights. A world's weight
is one plus the number of additional faulty sources it can tolerate.
With exact observations this simply counts disagreeing pairs.
Ties favor lower immediate cost and then case name.

The bound assumes informative, single-outcome readings from fresh
sources within the declared uncertainty model. An interval, an
inconclusive trial or a new model search can change the remaining cost.
Grap replans after each trial. The guarantee applies to the current
planning stage. A challenge or direct verification can cost extra.
Unavailable cases have `"cost": null`.

## Verify a prediction with independent sources

```powershell
$line = @("$p/queue.json", '--observations', "$p/queue-first.csv", '--budget', '17')
$line += @('--supply', "$p/queue-repeat.csv", '--supply', "$p/queue-line.csv")
python scripts/investigate.py @line --out target/queue-study
```

The [queue question](../examples/decision-checks/queue.json) permits one
faulty source. A second bench preview costs 1 and eliminates the shared
bottleneck model. The requirement concerns the line. Grap spends 8 units
on each of two independent line measurements before reporting a pass.

## Connect a measurement function

With `mcp-server` on your Python path, pass a callable that acquires only
the requested measurement. This example uses a deterministic simulator.
The CLI never invokes external experiments.

```python
import json
from pathlib import Path
from grap_mcp.evidence import investigation

spec = json.loads(Path("examples/decision-checks/sorter.json").read_bytes())
study = investigation.Session(spec, budget=3)

def measure(request):
    width = request["inputs"]["width_mm"]
    answer = "lane B" if width > 400 else "lane A"
    return dict(case=request["case"], answer=answer, source="simulation-" + request["id"])

report = study.run(measure)
assert report["state"] == "resolved"
assert investigation.replay(study.journal()).report() == report
```

The callable receives `id`, `case`, `inputs` and `cost`. Returning
`None` pauses the investigation. For asynchronous use, retrieve
`study.request` and later call `study.submit(request_id, reading)`.
Persist `study.journal()` between runs. The caller controls access to
hardware and services.

## Evidence and limits

- `journal.json` stores the question, optional experiment profile, initial evidence, budget and
  accepted events. `--check` rebuilds the choices from each prefix and
  checks the journal, `report.json`, offline review and any pending
  worksheet byte for byte. It reads no file paths from the journal.
  This checks reproducibility. It cannot authenticate an acquisition.
- Add `--graph` with [pygrap installed](instrumentation.md#build-the-python-extension).
  In `graph-index.json`, follow `refuted_at → motivated` from generation
  1 through the 402 mm observation to generation 2. Each generation's
  `learned_from` edges add readings to the prefix inherited through
  `supersedes`. The optional native
  graph is outside the replay comparison.
- A revision uses the [bounded exception search](missing-conditions.md).
  Grap stops when a requirement fails or the evidence is inconsistent.
  A revised explanation needs a fresh test on a changed case. With no
  such case available it can remain `unconfirmed`. Agreement on a
  finite catalog cannot establish cause.
- The [decision limits](decision-checks.md) apply. A session accepts
  up to 64 new measurements, 128 journal events including budget
  increases, a cumulative budget of 10¹² units and a 32 MiB journal.
  A search limit leaves the result unresolved.
- Exit 0 means `resolved`. Inspect the basis of each conclusion to
  distinguish measured and inferred effects. Exit 1 preserves the
  findings and stopping reason, including a pause for input. Exit 2
  indicates invalid input, an I/O error or a failed reproduction check.
