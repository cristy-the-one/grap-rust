# How robust is this conclusion?

A timer puts completion somewhere between 99.990 and 100.010 ms. The
deadline is 100 ms. A preview suggests the second queue fixes the delay,
but one acquisition source could be wrong. Is it worth running another
preview, or is it time to measure on the line?

Grap gives separate answers for **predicting the effect** and **verifying
the requirement**. The first can use a model of how the bench relates to
the line. Verification relies on measurements of the cases under test.
Both can allow bad sources and uncertain readings. The examples on this
page are synthetic.

The [autonomous investigation](autonomous-investigation.md#verify-a-prediction-with-independent-sources)
can step through these queue readings one at a time and decide when
to move from a bench prediction to a direct test on the line.

## Try the queue example

Use Python 3.11 or newer from the repository root. The [queue question](../examples/decision-checks/queue.json)
defines two models. In both, the primary queue is late. With isolated
queues, the secondary queue is on time on both bench and line. With a
shared bottleneck, it is late in both environments. A bench run costs 1
and a line run costs 8.

```powershell
$p = 'examples/decision-checks'
$first = @("$p/queue.json", '--observations', "$p/queue-first.csv")
$repeat = $first + @('--observations', "$p/queue-repeat.csv")
$line = $repeat + @('--observations', "$p/queue-line.csv")
python scripts/check_decisions.py "$p/queue.json" --out target/queue-open
python scripts/check_decisions.py @first --out target/queue-first
python scripts/check_decisions.py @repeat --out target/queue-repeat
python scripts/check_decisions.py @line --out target/queue-line
python scripts/check_decisions.py @line --check target/queue-line
```

Open `target/queue-first/review.html`. Each row below includes all earlier
readings. Costs are the smallest worst-case **additional** costs under
the assumptions below.

| Evidence so far | State | Predict change or hold | Verify on the line |
| --- | --- | --- | --- |
| None | Open | Preview first, at most 3 | Primary first, at most 40 |
| [Two primary runs, a coarse timer and one preview](../examples/decision-checks/queue-first.csv) | Open | Repeat preview, at most 2 | Secondary first, at most 24 |
| [Another on-time preview](../examples/decision-checks/queue-repeat.csv) | Pending | Change predicted | Secondary first, at most 24 |
| [Two on-time secondary runs](../examples/decision-checks/queue-line.csv) | Resolved | Change established directly | Passed |

After the first preview, the shared bottleneck is still possible if
`Bench B1` is wrong. If a fresh preview agrees, the shared explanation
would require **both** bench sources to be wrong. This exceeds the limit
of one. If it disagrees, either explanation still fits with one faulty
source. A third fresh preview decides between them.

The coarse timer spans the deadline, so it leaves both line outcomes
possible. Two agreeing, precise readings from fresh line sources suffice.
If they disagree, a third is needed. This is why the plan budgets
3 × 8 units even though the example uses only 2 × 8. The two plans are
alternatives. Recompute after each acquisition.

## Describe the uncertainty

Start with a [decision question](decision-checks.md#supply-your-own-question)
and add the `uncertainty` property shown here.

```json
{
  "uncertainty": {
    "outcomes": ["on time", "late"],
    "upper_bounds": [100000],
    "max_faults": 1
  }
}
```

- Declare 2 to 16 distinct labels. For numeric measurements give one
  fewer strictly increasing integer upper bounds than labels. Here the
  unit is microseconds. The first bin includes 100000, the second starts
  at 100001. Omit the bounds for categorical questions.
- A model can give a label, a list of allowed labels or `null` for each
  case. An omitted case permits every label. Omitting all models permits
  every assignment. An assignment chooses one **fixed** answer per case
  for all repeats. List separate models to express dependencies between
  cases. If the true answer varies with operating conditions, include
  those conditions in the inputs or use [workload profiles](#compare-workloads).
- Fill a copy of `record.csv`. Use `answer` for one label or `possible`
  for a JSON array such as `["green","amber"]` or a closed interval such
  as `{"low":99990,"high":100010}`. An interval permits every bin it
  intersects. A source with both cells empty records an inconclusive
  attempt. In Python put the label, list, dictionary or `None` in
  `answer` when calling [decisions.analyze](decision-checks.md#reuse-the-engine-from-python).
- Use the **same source ID** for readings that can fail together, including
  copied logs and repeated exports from one device. The fault allowance
  covers distinct source IDs across the whole study, including future
  tests. It defaults to zero and accepts integers through three. Firm
  conclusions depend on grouping sources correctly.
- Worksheet digests bind the [usual inputs](decision-checks.md#collect-evidence)
  plus the labels and bin boundaries. Change the fault allowance or
  revise a prediction to study the same observations under a different
  assumption. Changing the bins requires a fresh worksheet.

### Interpret the evidence

For each assignment Grap collects the sources with at least one reading
that excludes its answer. The size of that set is the exact minimum
number of sources that would have to be wrong for the assignment to fit.
A disagreeing source counts once even if it supplies several readings.
Every assignment inside the allowance survives. No likelihoods or prior
probabilities are assumed.

Each comparison shows the smallest such number for **change** and for
**hold**, with one example and its sources. If no declared alternative
supports an effect, widening the allowance alone cannot introduce it.
If nothing fits, `conflict` identifies one smallest set to investigate.
This does not identify which instruments are actually faulty. Unmodeled
behavior could explain the same evidence.

If every model exceeds the allowance, [search for missing conditions](missing-conditions.md).
The search keeps the same source groupings and fault allowance. Use
fresh sources to test proposed explanations.

For a direct requirement Grap considers every pair of labels consistent
with the two endpoints' readings and the shared fault allowance. A pass
requires every such pair to pass. If all fail, the requirement fails.
Otherwise a graded check remains pending. In particular disjoint ranges
can prove a change while the individual values remain uncertain.

### Read the plans

- `plan` settles all undecided effects within the stated alternatives.
  `verification` addresses the first pending pair requirement, or one
  outstanding expected label if no pair needs checking. It ignores other
  cases and all model predictions. The cost covers that requirement alone.
- Each step assumes a **fresh source returning one label**. If the source
  is reused, the reading is an interval or no answer arrives, include the
  new evidence and run the tool again. No finite completion cost is
  promised for arbitrarily many inconclusive attempts.
- The planner considers every affordable measurement and every possible
  answer. A mismatch spends one remaining fault for that assignment.
  Equivalent states share a solution. Cost ties favor a cheaper first
  step and then the case ID. In `report.json`, start at `steps[0]` and
  follow `branches[label]` to the next index. A leaf has `effects`
  aligned with the listed check numbers, or a verification `verdict`.
- At most 1,024 model assignments can be expanded before filtering.
  Narrow larger questions. Each adaptive search allows up to 256
  assignments times fault layers, 250,000 answer inspections and 4,096
  output steps. A `limited` plan claims no optimum. `inseparable`
  identifies inaccessible cases that distinguish two remaining answers.
- Source lists longer than eight names include a hexadecimal `source_mask`
  for the full set. Bit zero denotes the first entry in `uncertainty.sources`.
  Optional [graph export](decision-checks.md#read-the-result) uses
  `bounded_by` for evidence, `disagrees_with` for incompatible readings,
  `measure_next` for prediction and `verify_next` for direct verification.
  The `compares` edge carries `change_faults` and `hold_faults` for each
  attainable effect. The `tested_under` edges link workload profiles
  to their input reports.

## Compare workloads

The [architecture search](architecture-synthesis.md#run-and-replay)
finds 15 feasible schedules for the nominal workload. What survives
when rendering and graphics require more CPU time? Run that section
first and keep its `$p` and `$probe` variables in your PowerShell session.

```powershell
$workload = Get-Content -Raw -LiteralPath "$p/resources.json" | ConvertFrom-Json
foreach ($case in @('slow','busy')) {
  $workload.tasks.render.cost_us = if ($case -eq 'slow') {1050} else {1150}
  $workload.background.graphics.cost_us = if ($case -eq 'slow') {3000} else {4000}
  $path = "target/$case-profile.json"
  $workload | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $path -Encoding utf8
  $opts = $probe + @('--synthesize', "$p/synthesize.json", '--resources', $path)
  python scripts/learn_traces.py @opts --out "target/scenario-$case"
  python scripts/learn_traces.py @opts --check "target/scenario-$case"
}
$compare = @('--designs', 'target/architecture/report.json')
$compare += @('--scenario', 'slow', 'target/scenario-slow/report.json')
$compare += @('--scenario', 'busy', 'target/scenario-busy/report.json')
python scripts/check_decisions.py @compare --out target/common
python scripts/check_decisions.py @compare --check target/common
```

| Design | Nominal, 15 feasible | Slow, 10 feasible | Busy, 8 feasible |
| --- | --- | --- | --- |
| D166, move graphics | 105.599 ms | Render misses its deadline by 2.050 ms | Panel requires 6.3% against a 6% cap |
| D167, raise render priority | 105.599 ms | 106.049 ms | Same panel overload |
| D201, move render to the spare CPU | 105.599 ms | 106.049 ms | 106.149 ms |

Of the 288 designs, **8 meet all three profiles**, 7 meet some and
273 meet none. D201 publishes every 20 ms and renders every 50 ms on
`panel_aux`. Graphics keeps its original 75.25 ms phase. The smallest
response margin is 18.851 ms against the 125 ms deadline.

Replay the common choice as a single design in each workload.

```powershell
foreach ($case in @('nominal','slow','busy')) {
  $path = if ($case -eq 'nominal') {"$p/resources.json"} else {"target/$case-profile.json"}
  $opts = $probe + @('--resources', $path, '--synthesize', 'target/common/robust-design.json')
  python scripts/learn_traces.py @opts --out "target/common-$case"
}
```

- Use a nominal search with a selection and up to 15 additional, fully
  evaluated reports. Keep the fitted evidence, grid, objectives, initial
  job placement, priorities and deadlines fixed. Service costs, frame
  lengths, bus rates and background release phases can vary. A profile
  with no feasible choices rules out a common design. An incomplete
  search cannot establish that conclusion.
- `workloads.csv` covers the **full grid** with per-profile responses or
  the first failure. Grap takes the largest reported value of each
  objective across profiles, applies the original objective order and
  breaks ties by grid order. The ranking uses the precision saved in
  the reports. The one-edit comparisons still explain the neighborhood
  of the nominal winner. Their outcome now means meeting every profile.
- The conclusion covers only the supplied profiles and modeled schedules.
  It gives no guarantee for intermediate loads, arbitrary jitter or other
  platforms. The comparison reads reports. Use `learn_traces.py --check`
  to reproduce each underlying search from its original inputs.
- Each `--out` needs a fresh directory. The decision command exits with
  0 for `resolved`, 1 for other analysis states including `infeasible`
  and 2 for invalid inputs or replay mismatches. An infeasible study
  produces no `robust-design.json`.
