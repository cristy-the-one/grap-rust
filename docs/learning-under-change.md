# When did the behavior change?

A queue used to defer work after two retries. Now it sometimes defers
after one. Did the rule change? Was one acquisition faulty? Did the
original model miss something?

Start with a [verified controller](active-identification.md) and fresh,
ordered measurements from the same repeatable preparation. Grap checks
two explanations in turn.

1. Can the original table still predict the readings within the fault
   allowance?
2. Can **any** single deterministic rule explain the calibration and
   the new measurements, even with unlimited memory?

Only the second test can force a change in behavior. A change in the
observed relationship could also come from a missing input, changed
test conditions, an unreliable reset or more faults than allowed.

## Watch a rule stop working

Run the synthetic example from the repository root with Python 3.11 or
newer. Use fresh output directories. The scripts only read measurements
and write local files.

```powershell
$q = 'examples/identification'
$p = 'examples/learning-under-change'
python scripts/investigate.py --identify "$q/queue.json" --budget 84 --supply "$q/queue.csv" --out target/change-original
python scripts/track_changes.py --baseline target/change-original/certificate.json "$p/early.csv" --max-faults 1 --out target/change-early
```

The [first four runs](../examples/learning-under-change/early.csv)
all send a retry at 5 µs and a submission at 15 µs from reset. A
submission returns 0 for acceptance and 1 for deferral. The frozen
table predicts 0 each time. Run 3 returns 1. One faulty acquisition
could explain this, so the finding is `noise_possible`.

Now add [two runs](../examples/learning-under-change/later.csv) with the
same timing. Keep the same fault allowance across all six runs.

```powershell
python scripts/track_changes.py --append target/change-early "$p/later.csv" --learn-budget 148 --out target/change-later
python scripts/track_changes.py --check target/change-later
```

Open `target/change-later/review.html`. Run 5 is the first point at which
one fault can no longer explain all the observations. **That is the
detection time.** The change itself must have occurred earlier if there
was only one change.

| Run | 1 | 2 | 3 | 4 | 5 | 6 |
| --- | --- | --- | --- | --- | --- | --- |
| Observed submission | 0 | 0 | 1 | 0 | 1 | 1 |
| Change after 2 | 0 | 0 | 1 | **fault** | 1 | 1 |
| Change after 4 | 0 | 0 | **fault** | 0 | 1 | 1 |

A change after 3 would require **two** faulty runs. Grap reports the
two feasible positions separately. With zero faults the same sequence
requires three changes. The example in the review chooses one feasible
explanation and cites the two measured histories that disagree. Its
exclusions are conditional on that choice.

To find out **why** this happened, [compare possible mechanisms](explaining-change.md)
with `python scripts/investigate.py --explain target/change-later --budget 15 --out target/change-why`.
This uses both feasible positions and reserves the same fault allowance
across the timeline and new trials. The separate study below learns a
replacement table without assuming a single edit.

## Learn the current rule

Both one-change explanations put runs 5 and 6 in the final interval.
The optional `--learn-budget 148` created an independent identification
study under `current/` using just those runs. It retained the original
three-state limit and allowed one faulty acquisition. The learner
reserves earlier source names to prevent reuse on resume. It receives
neither the old table nor earlier answers.

```powershell
python scripts/investigate.py --resume target/change-later/current --supply "$p/confirm.csv" --out target/change-relearned
python scripts/investigate.py --check target/change-relearned
python scripts/investigate.py --verify-model target/change-relearned/certificate.json
```

After [22 more trials](../examples/learning-under-change/confirm.csv)
costing 148 units, the verified replacement needs two states. A single
retry now suffices. Submitting clears that state. Compare the original
and replacement by replaying `retry → submit`. The two tables return
`0 → 0` and `0 → 1` respectively.

For a real study, use the [blind worksheet](active-identification.md#use-your-own-data)
in `current/` and return a filled copy with `investigate.py --resume`
and `--reply`. Use fresh sources. Keep the preparation and timings
fixed. This study assumes the final behavior persists through the new
trials. It conservatively allows the full monitoring fault count
across the reused suffix and follow-up trials together. It never
assumes a particular earlier exclusion was a real fault.

## Expose a gap in a model

Repeat the calibration with an assumed maximum of two states. The
shorter study never tests a submission after two retries. Its table
always predicts acceptance.

```powershell
$small = Get-Content -Raw "$q/queue.json" | ConvertFrom-Json
$small.max_states = 2
$small | ConvertTo-Json -Depth 5 | Set-Content -Encoding utf8 target/change-small.json
python scripts/investigate.py --identify target/change-small.json --budget 27 --supply "$q/queue.csv" --out target/change-small
python scripts/track_changes.py --baseline target/change-small/certificate.json "$p/unseen.csv" --max-faults 1 --learn-budget 0 --max-states 3 --out target/change-gap
```

[Two independent runs](../examples/learning-under-change/unseen.csv)
now contradict the table at step 3. Both agree with each other.
One rule with more memory can explain every reading. The finding is
`model_gap_possible`. The new study can challenge the state bound
without rewriting the old certificate. Use `--add-budget` when resuming
a study stopped for cost.

## Read the result

| Finding | What the data establish under the assumptions |
| --- | --- |
| `consistent` | Every new run matches the table. An untested change could remain hidden. |
| `noise_possible` | Discarding at most the allowed number of new runs would reconcile the table with the observations. |
| `model_gap_possible` | The table fails beyond the allowance. A single deterministic rule still fits the measured histories. |
| `change_required` | No single deterministic rule fits all the observations within the allowances. |

- `report.json` lists each original forecast and first mismatch. A
  measured prefix means that exact input sequence and timing occurred
  during calibration. It does not certify the individual reading.
- `model_rejected_at` and `stationarity_rejected_at` are one-based run
  numbers. A null value means the evidence has yet to rule out that
  explanation. `sensitivity[b]` gives the fewest changes required when
  up to `b` new runs may be faulty.
- `boundaries` lists every feasible position for each successive change
  in an explanation with the fewest changes. Position 0 is immediately
  after calibration. Positions in different lists can depend on one
  another. `example` gives one jointly feasible choice. `current_from`
  is the first run after the latest possible final change, or 1 when
  no change is required. Additional unobserved changes remain possible.

## Supply ordered measurements

Use [CSV or JSON Lines](learn-traces.md#recording-contract) with
`run,us,event,output`. Pass files in acquisition order. Keep each run
in one contiguous block with a fresh identifier across all files and
the baseline. Timestamps are microseconds since preparation within a
run. The script never sorts by name or by time across resets. Each event
and delay must match the certificate's input menu.

Use 1 to 256 new runs with 1 to 64 steps each, up to 8,192 new steps in
total. `--max-faults` defaults to 0 and accepts 0 to 3. A run counts once
even if several outputs are wrong. Choose limits based on independent
acquisitions. Renaming a duplicate cannot provide new evidence.

- `--baseline` verifies the original certificate. `--append` checks the
  previous snapshot and extends its ordered history under the same fault
  allowance. Request a fresh learning study on the extended timeline
  with `--learn-budget`. Continue an existing learner with `investigate.py`.
- `--check` uses the self-contained `journal.json` to reproduce the
  report, review and optional initial learning study byte for byte.
  Keep the original data for provenance. Replay cannot authenticate
  measurements or verify their physical order.
- With [pygrap installed](instrumentation.md#build-the-python-extension),
  add `--graph` to an export. Follow `example_change → contrasts` from
  the study to inspect the two measurements for each example boundary.
  The graph is a derived index outside the byte comparison.
- A completed analysis exits 0 for any finding. Invalid inputs and
  failed checks exit 2. Read `state` in the report to act on a diagnosis.

## How Grap locates changes

Each run starts from the same preparation. Behavior may change only
between runs. Two runs conflict if their responses differ anywhere
along a shared timed input prefix. Without a state bound, agreement
on all shared prefixes is sufficient. The observed histories themselves
form a deterministic tree, with an output on each edge.

The [solver](../mcp-server/grap_mcp/evidence/change_points.py) records
conflicting pairs as bit sets. To keep an incoming run it must discard
all conflicting earlier runs still present. Alternatively, it can discard
the incoming run. It keeps only minimal sets within the allowances.
Calibration forms one initial interval with its own fault bound from
the certificate. All raw calibration runs participate again, including
earlier exclusions, because relaxing the state bound can change which
readings fit.

Grap prices each contiguous interval once. A forward and backward
dynamic program combines intervals under a single allowance for new
faults. It minimizes the number of changes, then chooses one example
using the fewest new exclusions and earliest cuts. For the reported
positions it combines all compatible prefix and suffix costs, including
solutions that use more faults than the example.
