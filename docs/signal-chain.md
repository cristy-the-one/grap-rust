# Which tasks carry the signal to the display?

A light sensor is sampled every 10 ms. A gateway may process the sample
every 20 ms before a 50 ms publisher sends it to a display ECU. The display
reads its inbox every 100 ms. Can the display tell us whether the gateway
ran? How much of the delay comes from the network?

In this synthetic example **two different routes produce identical display
values for every input waveform**. Grap finds one earlier measurement that
separates them. All commands work offline and never transmit frames.

## Fit, predict and check

Use Python 3.11 or newer and the project's `cantools` dependency. Run from
the repository root with a fresh directory for each `--out`.

```powershell
$p = 'examples/task-chain'
$base = @("$p/baseline.candump", '--dbc', "$p/cluster.dbc", '--signals', "$p/chain.json")
python scripts/learn_traces.py @base --out target/task-chain-fit
```

Open `target/task-chain-fit/review.html`. The [profile](../examples/task-chain/chain.json)
allows the gateway task to be present or bypassed. It allows a fixed
1–40 ms delay between publication and delivery. All four combinations
below explain the [first recording](../examples/task-chain/baseline.candump).

| Chain | 20 ms task | Transfer (ms) | Step response (ms) | P1 relay | P1 display | P2 display |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| C1 | Bypassed | 1–20 | 25–124.999 | 1 | 1 | 1 |
| C2 | Bypassed | 20.001–40 | 75–174.999 | 1 | 1 | 0 |
| C3 | Present | 1–20 | 25–124.999 | 0 | 1 | 1 |
| C4 | Present | 20.001–40 | 85–184.999 | 0 | 0 | 0 |

All times below are relative to reset. Start each run above 50 lx, cross
to 50 lx or less once and hold through the chosen readings. Windows
include both ends. The worksheet gives example values in physical units.
Choose values and timings the bench can reliably reproduce.

| Run | Change light level (µs) | Read relay (µs) | Read display (µs) |
| --- | ---: | ---: | ---: |
| P1 | 40,001–50,000 | 55,000–104,999 | 125,000–224,999 |
| P2 | 50,001–100,000 | — | 125,000–224,999 |

```powershell
$display = $base + @('--holdout', "$p/display-only.candump")
python scripts/learn_traces.py @display --out target/task-chain-display
```

Both [display readings](../examples/task-chain/display-only.candump) are 1.
C1 and C3 survive. At 125 ms both display tasks see the 105 ms publication.
With processing, that publication uses the 102 ms update, which uses
the 100 ms sample. With the bypass, the publisher reads the 100 ms
sample directly. The pattern repeats every 100 ms. Changing the stimulus
or polling the display more often cannot separate these routes.

**Read the relay at 57 ms in P1.** With a light change at 45 ms, the
55 ms publication uses the new 50 ms sample on the direct path. With
processing it uses the 42 ms update based on the old 40 ms sample.

```powershell
$relay = $base + @('--holdout', "$p/with-relay.candump")
python scripts/learn_traces.py @relay --out target/task-chain-relay
python scripts/learn_traces.py @relay --check target/task-chain-relay
```

[Line 6](../examples/task-chain/with-relay.candump#L6) reports relay value
0. Only C3 remains. The two test files illustrate the **same runs** with
different visibility. Use them in separate invocations. Training fixes
the alternatives, probes and worksheets. The review recommends the next
useful reading from those probes using the survivors so far.

## Follow two paths through one reading

In the second test run the input changes at 75 ms and the logger sees
night mode at 127 ms. The ECU can react to an earlier sample than the
one carried by its latest update.

| Task | Period (ms) | First delivery of the change (ms) | Update behind line 20 (ms) | Time on the slowest step (ms) |
| --- | ---: | ---: | ---: | ---: |
| Sample | 10 | 80 | 100 | 9.999 |
| Process | 20 | 82 | 102 | 12 |
| Publish | 50 | 105 | 105 | 33 |
| Render | 100 | 125 | 125 | 70 |

- **Reaction time is 50 ms** for this step, from 75 to 125 ms.
  The logger reads the output 2 ms later.
- **Sample age is 27 ms** at the reading, from 100 to 127 ms. Lines 19
  and 21 bracket the input used at 100 ms.
- **The slowest step takes 124.999 ms**. A change at 1 µs just misses
  the first sample. The four elapsed times in the last column add up
  to that bound. The last 70 ms include 1–20 ms of delivery time and
  50–69 ms waiting for the consumer. Each extra microsecond in transit
  removes one from the wait. The two maxima cannot occur together.

Within the surviving interval, speeding up delivery leaves the task
that reads each write unchanged. To measure transport more precisely,
timestamp the departure and arrival of the same message on a common
clock. The inferred task times depend on the clock and data flow
assumptions. They do not prove which software runs on a device.

What if the network loses some writes? With the same recordings, a
[second delivery model](signal-delivery.md#revisit-the-four-task-chain)
also fits and raises the worst-case reaction time to 184.999 ms. A change
at 145 ms distinguishes the models. You can then [test a faster task or
link](what-if.md) against every surviving chain.

## Supply your own captures

Use the [DBC recording contract](signal-delays.md#use-your-own-data) and
the complete [example profile](../examples/task-chain/chain.json).
Choose one input predicate, one output predicate and the `chain` analysis.
Give each alias and signal a distinct name. Use one capture clock and
align every run to the same reset event. Without `reset_id`, the first
selected frame in each file sets the origin.

- `stages` lists two to six periodic tasks in data flow order. Each has
  a unique lowercase `name`, a positive `period_us` and a `phase_us`
  from zero through one less than the period. Either time can be an
  integer or a list of discrete alternatives. Grap tries their Cartesian
  product, so every phase must fit the shortest listed period.
- `transfer_us` is an inclusive **range** of integer microseconds for
  the outgoing link. It defaults to `[0, 0]`. Each link uses one fixed
  delay across all writes and runs. An interior task with `optional`
  set to true can be bypassed. Bypassing removes that task and its
  outgoing link. Its predecessor sends directly to the next task
  with the predecessor's delay and delivery policy.
- `delivery` describes which write the next task reads. Omit it to use
  the latest delivered value. Supply one policy or a list to compare
  [stale reads, FIFO overflow and periodic loss](signal-delivery.md).
- A `tap` is a DBC predicate like `output` observing the task's published
  value before transfer. A tap can be absent from an individual run.
  Tapped stages are required. The last stage uses `output` and has no
  outgoing link or tap. An experiment marked `mapped=0` needs new
  instrumentation. Add a tap and repeat the analysis to use those readings.

All tasks start at zero. Each task publishes the selected predicate
level at every tick, including repeated values. A simultaneous input,
write or arrival is visible to the reader. Observations at that tick see
the updated value. The model assumes synchronized clocks, stable periods
and no missed invocations. It excludes variable delays, processing that
changes the predicate, clock drift and feedback. Use [sampled controllers](signal-memory.md)
for memory or [clock inference](signal-clock.md) for a single uncertain schedule.

## Audit the result

1. **Screen every reading.** Grap follows the selected updates backward
   to one input tick. Exact input measurements and equal adjacent levels
   within `max_gap_us` give independent evidence. Missing coverage leaves
   the level unknown. All readings using the same input tick in one run
   must agree, even inside a gap. Before the first delivery the value is
   zero. Support requires independently predicted low and high endpoint
   values in each split. Reset values and taps alone cannot supply it.
2. **Check the step illustration.** For a measured low/high pair Grap
   narrows the possible onset using every intermediate sample forced by
   taps or the output. If a single rise cannot explain those constraints,
   that interval supplies no step illustration. Multiple changes in an
   uncertain interval can still explain the run. The review also checks
   the previous endpoint update. A short low pulse can fall between ticks,
   so delivering a new high sample may leave the display unchanged.
3. **Check the timing bounds.** A delay changes which write a receiver
   sees only just after a difference between two ticks. These differences
   are spaced by the greatest common divisor of the two periods. Grap
   groups whole ranges with identical behavior. Consecutive ticks of
   the slowest task partition all step onsets by their input samples.
   Grap checks the ends of those intervals over any queue filling period
   and a full repeating cycle, including the loss schedule.
4. **Check the experiments.** Grap compares the selected input times at
   the endpoint, then mapped taps, then stages present in every surviving
   route. Distinct times admit a separating step. For up to eight distinct
   behaviors it minimizes the reading count at each tier. For larger sets
   of N behaviors, it splits remaining groups with at most N − 1 readings.
   This does not minimize the number of reset runs.
5. **Validate independently.** Credit for a planned reading requires a
   continuous input record from reset through that reading, with one rise
   bracketed entirely inside the change window. A run marked **Start high**
   instead requires a high input from reset through the reading. All
   active observations still test the routes. If the step readings alone
   miss an output level, the worksheet includes optional constant-input
   controls. The low readings at 227 ms in the example already provide
   that coverage.

`report.json` contains decoded rows, digests, compared paths and constraints.
`task-chains.csv` includes the elapsed time per stage on the fastest and
slowest paths. `record.csv` omits predictions and `experiments.csv` includes
them. Use actual captures for validation. With [pygrap built from this
checkout](instrumentation.md#build-the-python-extension), add `--graph` to
a fresh `--out` run. From a `TaskChain` in `graph-index.json` follow
`supported_by` or `contradicted_by` to a comparison, then `observed_at`
to a measured frame. Compare `sample_path` and `step_response` through
`executes`. The optional graph is outside the text reproduction check.

The [reader limits](signal-delays.md#how-to-read-the-result) apply. Grap
accepts up to 256 chains including delay classes and two million comparisons
per split, counting runs, input rows and active observations per candidate.
Timing and experiment planning each have a separate 200,000-event budget.
A limited comparison preserves completed results and leaves unchecked
differences unresolved. Exit 0 means at least one supported chain, exit 1
means insufficient evidence or all chains refuted, and exit 2 means invalid
input, a hard resource limit, an I/O error or failed reproduction.
