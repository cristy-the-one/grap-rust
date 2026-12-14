# Discover hidden variables in recordings

A queue sometimes defers a job after a retry. An engineer can log the
queue depth, a low-power flag or both. Which measurements would explain
the difference? How could a fresh run expose a misleading correlation?

Use `--context` to study one event. Grap reconstructs what was observable
just before each response, searches for small tables that fit every
training example and proposes a test when several explanations fit.
If identical input histories produce different answers, it also bounds
the information that could be missing at startup.

The examples use synthetic data. Run them from the repository root with
Python 3.11 or newer. The core workflow uses the standard library. Choose
a fresh directory for each `--out`.

## Separate two explanations

Start with the [queue recordings](../examples/context/queue.csv) and
[measurement profile](../examples/context/queue.json).

```powershell
$p = 'examples/context'
$queue = @("$p/queue.csv", '--context', "$p/queue.json")
python scripts/learn_traces.py @queue --out target/context-fit
```

Open `target/context-fit/review.html`. Each run calls `submit` at 50 µs.
A response of 0 means proceed and 1 means defer. In all eight runs,
economy mode is on exactly when the backlog is high. Both tables explain
all 12 pairs of observations with different responses.

| Table | Observed condition for deferral | Capture cost |
| --- | --- | ---: |
| H1 | At least two retries and economy mode on | 2 |
| H2 | At least two retries and backlog at least 8 | 5 |

H1 is cheaper to measure. This says nothing about which table will make
better predictions. Expand either table to see how many runs support
each cell and which two observations would become indistinguishable if
you removed one test.

**Change the backlog alone.** Experiment P1 replays job 3 from reset.
Keep both retries and leave economy mode off. Arrange for backlog 8 in
place of 3 at 40 µs. H1 predicts 0 and H2 predicts 1. Check that the
conditions can actually be set independently before running such a test.

```powershell
$tested = $queue + @('--holdout', "$p/challenge.csv")
python scripts/learn_traces.py @tested --out target/context-tested
python scripts/learn_traces.py @tested --check target/context-tested
```

The [fresh recordings](../examples/context/challenge.csv) break the
correlation in both directions. The first run implements P1 exactly.

| Run | Retries | Economy | Backlog | H1 | H2 | Observed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| test1 | 2 | 0 | 8 | 0 | 1 | 1 |
| test2 | 2 | 1 | 2 | 1 | 0 | 0 |

Only H2 matches both. Grap now recommends counting retries since reset
and sampling backlog no more than 10 µs before `submit`. The original
tables, experiment choices and predictions stay byte-for-byte identical.
The recordings still leave backlog values 4 through 7 unresolved. A
useful follow-up is to keep both retries and measure inside that gap.
Agreement on finite runs cannot establish the cause.

## When even the entire input history agrees

If different startup settings could come from a restart that leaves
state behind, [compare identical follow-ups after a restart](imperfect-resets.md).
The continuous recording example works even with an unknown initial state.

```powershell
$reader = @("$p/reader.csv", '--context', "$p/reader.json")
python scripts/learn_traces.py @reader --out target/context-reader
python scripts/learn_traces.py @reader --check target/context-reader
```

Both commands intentionally return **1**. The [four runs](../examples/context/reader.csv)
all contain `arm` at 5 µs and `read` at 10 and 20 µs. No calculation on
the recorded inputs alone can give all four observed response sequences.

| Run | First read | Second read | One possible initial setting |
| --- | ---: | ---: | --- |
| reset1 | 0 | 0 | M1 |
| reset2 | 0 | 1 | M2 |
| reset3 | 1 | 0 | M3 |
| reset4 | 0 | 0 | M1 |

Assume exact measurements and a deterministic response to the timed input
history plus one unobserved setting fixed for the whole run. **Three
settings are necessary and sufficient on these recordings.** A single
Boolean at startup cannot distinguish the first three runs. Each pair
disagrees on at least one shared history. The assignment above shows
how two bits could suffice.

The [algorithm](../mcp-server/grap_mcp/evidence/context_modes.py) groups
runs by successive input histories and answers. Different answers to
the same history require disjoint sets of settings, so their counts add.
Branches with different input histories can reuse settings, so the
largest branch determines the count. Grap returns both a set of
pairwise incompatible runs and an assignment using that many labels.
It permits an arbitrary response for each observed history and label.

This bound concerns the recorded target only. The labels need no physical
counterpart and other assignments may work. Check reset cause, retained
state and configuration before the first event. Check timestamp resolution,
missing events and noise too. The status stays `conflict` until the
measurements support an explanation.

## Describe what you can measure

Use the [paired recording format](learn-traces.md#recording-contract)
with CSV, JSON Lines or mapped candump files. The [reader profile](../examples/context/reader.json)
only names a `target`. The queue profile also declares two sensors.

```json
{
  "target": "submit",
  "sensors": ["backlog", "economy"],
  "max_age_us": {"backlog": 10, "economy": 5},
  "costs": {"value.backlog": 4}
}
```

Each run starts at reset. File order breaks ties between timestamps.
A sensor row supplies a measurement in its `output` field. Only earlier
sensor rows can contribute a value. Other rows are input events. The
learner excludes run IDs, future observations and every non-sensor
output from its predictors, including previous target responses.

| Available variable | Value immediately before the target |
| --- | --- |
| `elapsed_us` | Time since reset |
| `previous` and `gap_us` | Last input and time since it, starting at `START` and reset |
| `count.retry` | Number of earlier `retry` inputs since reset |
| `streak.retry` | Consecutive `retry` inputs immediately preceding the target |
| `age_us.retry` | Time since the last `retry`, unknown until the first |
| `value.backlog` | Latest backlog reading within its inclusive age limit, or since reset if no limit is set |
| `mode.power` | Most recent transition in a declared group such as `"modes": {"power": ["wake", "sleep"]}` |

Grap builds counts, streaks and ages for every training input, including
the target itself. Sensor samples leave the input sequence and latches
unchanged. A mode is unknown until a group member occurs. A missing
or stale value at any training decision excludes that variable from the
search. The catalog records the reason. No missing value is filled in.

`costs` assigns positive integer costs to variables. The default is 1.
Set a cost to `null` to exclude the variable. A variable costs the same
whether one or several tests use it. `max_terms` bounds the number of
binary tests per table from 1 to 3 and defaults to 2.

## Read the evidence

- `context.json` freezes the training result, configuration and any
  experiment plan. `context.csv` gives the reconstructed values for each
  target, including source run and line. Empty fields mean unknown.
- `report.json` includes the recordings, all table cells, source hashes,
  witnesses and validation scores. Training and validation row indices
  are zero-based within their own arrays. `instrumentation.json` gives the
  cheapest supported capture plan or describes what is missing.
- When experiments are available, `experiments.csv` lists the requested
  sensor values and final predictions. Give the operator a copy of
  `record.csv` and the controlled conditions. Enter actual times and
  outputs on every line, including sensor readings. Supply the completed
  file with `--holdout`. Grap never drives the system.
- `--check` recomputes the text exports from the same explicit files and
  options. Add `--graph` to `--out` with [pygrap installed](instrumentation.md#build-the-python-extension)
  for a separate native graph and `graph-index.json`. From a hypothesis
  follow `requires → necessary_for → compares` to its evidence or
  `refuted_at` to a counterexample. From the study follow
  `conflicts_on → disagrees_at` for contradictory readings or
  `needs_mode → assigned_to` for one labeling. The graph is outside the
  byte comparison.

## Scope of the search

The [search](../mcp-server/grap_mcp/evidence/context_search.py) picks
two training rows with different outputs that the current tests still
group together. Every successful extension must separate them. Grap
branches on those tests and keeps every solution within the bound for
which removing any one test breaks the fit. Tables are ranked by
capture cost, then test count. Each table cell gives one exact integer
response. A numeric test uses the low and high sides of adjacent
observations. Its outer ranges extend beyond the samples. A value
strictly between those two bounds, an unseen category, a missing reading
or an unseen combination yields an unknown prediction.

The planner tries one change per training prefix of at most 64 steps.
It can vary a sensor reading, move the last input, shift the sequence
relative to reset, omit an earlier action or substitute a transition
in the same group. It requires a prediction from every table. The
adaptive plan minimizes the worst total number of recorded steps over
the generated experiments. This cost is separate from capture cost.
If tables always agree on these experiments they stay grouped.
`partial` separates groups, `inseparable` found no split, and `limited`
means a limit prevented a complete plan.

All recordings together may contain up to 100,000 rows in 64 files and
32 MiB including metadata. The context search accepts 512 training and
4,096 held-out target rows, up to 32 input names, 32 sensors and 32 mode
groups. It caps the search at 2,048 candidate tests, 64 explanations and
250,000 work units. Experiment generation and planning have separate
work budgets. A limited fit makes no claim about the cheapest measurement.

| Exit | Result |
| ---: | --- |
| 0 | `single` or `ambiguous` on training, `matched` on a holdout with new histories, or `repeated` on known histories only |
| 1 | `conflict`, `no_fit`, `limited` fit, `refuted` or `unmodeled`. The report remains available. |
| 2 | Invalid input, I/O failure or failed reproduction |

A successful `--check` preserves the analysis exit code. An exact input
history includes each event and timestamp from reset through the target,
plus all declared sensor readings. A contradiction on such a history
takes precedence over model scores. New evidence can raise the bound
on startup settings without changing the saved training result.
