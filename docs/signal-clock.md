# Which task clock explains a CAN recording?

A display reports night mode 110 ms after reset and returns to day mode
at 210 ms. A task starting at 10 ms and running every 50 ms could count
three dark samples. A 100 ms task with the same phase could count two.
Both produce exactly the same transitions in the first recording.

Grap searches over integer periods, phases and sampled controllers.
It can design a pulse that affects only one of those schedules. All
examples below are synthetic. The commands read files offline and never
transmit CAN frames.

## Try the example

Use Python 3.11 or newer and the project's `cantools` dependency.
Run from the repository root with a fresh directory for each `--out`.

```powershell
$p = 'examples/display-signals'
$base = @("$p/clock-baseline.candump", '--dbc', "$p/display.dbc", '--signals', "$p/clock.json")
python scripts/learn_traces.py @base --out target/display-clock-fit
```

Open `target/display-clock-fit/review.html`. The
[training recording](../examples/display-signals/clock-baseline.candump)
admits four combinations with zero jitter. Each period allows either
restarting or retaining the pending count after an interruption.
At the [profile's](../examples/display-signals/clock.json) ±50 µs
limit, 30,604 combinations survive. Grap uses all of them to choose
the following experiment.

| Time after reset (µs) | Input or observation |
| ---: | --- |
| 9,800–10,200 | Keep the light level at or below 50 lx. |
| 59,850–60,150 | Raise it above 50 lx. Only the faster task evaluates here. |
| 109,900–110,100 | Restore the low light level. |
| 110,100–159,899 | Read the display mode. The faster group predicts 0 and the slower group predicts 1. |

Keep the inputs stable throughout the indicated windows. Allow for
physical settling time and verify that the stimulus is feasible on the
bench. `record.csv` provides a blank worksheet with example physical values.
`experiments.csv` includes the predictions. Use an actual capture for validation.

```powershell
$test = $base + @('--holdout', "$p/clock-probe.candump")
python scripts/learn_traces.py @test --out target/display-clock-test
python scripts/learn_traces.py @test --check target/display-clock-test
```

The [test recording](../examples/display-signals/clock-probe.candump)
contains three reset-delimited runs. Lines 10 and 27 report night mode
inside the planned readout window. The third run interrupts the slower
task during qualification. Only M5 survives. It retains the pending
count, activates after two qualifying samples and clears on loss of
the trigger.

## Two different timing questions

| Question | Result for the combined recordings |
| --- | --- |
| Which schedules work within ±50 µs? | 729 period–phase pairs with periods from 99,974 through 100,026 µs. |
| What is the least jitter that permits any solution? | ±37 µs. At this limit only a 100,000 µs period and 10,000 µs phase fit. |

The two transition windows in the test file give a direct lower bound.
Lines 8–9 require the first rise at 109,963 µs. Lines 25–26 require
the next run's rise at 110,037 µs. Even allowing ±50 µs per update,
the corresponding nominal ticks could be at most 174 µs apart. The
shortest period considered is 40,000 µs, so both rises must correspond
to the same tick number. The 74 µs separation requires at least 37 µs
of deviation on each side of a common nominal time. Grap then constructs
a complete replay at that bound. Lowering `max_jitter_us` to 36 refutes
the model.

The result depends on the selected controller family and timing assumptions.
The fitted deviation can include publication latency, timestamp uncertainty
and scheduling jitter. It gives a lower bound on the variation needed to
explain the observations. It does not measure a worst-case scheduling guarantee.
When the signal passes through several tasks, use
[distributed execution analysis](signal-chain.md) to compare their schedules
and bound the delay between them.

## Supply your own captures

The [memory guide](signal-memory.md#use-other-recordings) describes
the DBC, inputs, reset frames, output and physical predicates. Replace
the fixed `memory` section with a `clock` section. The following example
uses one trigger and no separate cancellation signal.

```json
{
  "clock": {
    "period_us": [40000, 120000],
    "max_jitter_us": 50,
    "trigger": "dark",
    "max_qualify_periods": 2
  }
}
```

- `period_us` is an inclusive range of positive integer microseconds.
  Grap covers every integer period in the range and every integer phase
  from zero through one less than that period.
- `max_jitter_us` is a nonnegative integer. Twice this bound must be
  smaller than the minimum period so adjacent execution windows are disjoint.
- `trigger` names the qualifying predicate. The optional second input
  can cancel the count and clear the output. Optional `release_values`
  work as in the fixed-clock profile.
- `max_qualify_periods` is the maximum number of extra ticks after
  the first qualifying sample, from zero through 64. Candidate durations
  therefore scale with the period. Every candidate uses a fixed count.

For period P, phase F and deviation bound J, tick k has nominal time
`F + kP` for k starting at zero. The actual evaluation may occur anywhere
within ±J of that time, clipped to the unsigned 64-bit time domain.
Each tick can move independently. Drift, missed invocations and phases
that differ between resets are outside this model.

Reset means output zero and an empty pending count. A reading before
the first update must agree with zero. Without `reset_id`, each file's
first selected frame defines the origin. Use this only for aligned
startup captures. All runs must share one period, phase and controller.
A simultaneous input is visible to the update. A simultaneous response
measures the updated output.

## How to audit the result

1. A measured change between samples a and b requires at least one
   update in the inclusive interval `[a + 1, b]`. Grap uses differences
   between these windows to reject impossible period ranges. For each
   remaining period it intersects the allowed phases, including intervals
   that wrap around the period boundary.
2. Grap splits phase ranges only when a tick window crosses a change
   in available input values or the position of a response. Time choices
   within one resulting interval give the same possible observations.
   One joint choice assigns both the input read by an update and the
   responses before and after it.
3. State sets propagate through the entire run. A candidate remains
   possible if a single continuous history explains every reading.
   Earlier readings can rule out a history. A second calculation ignores
   measured outputs to check independent support. Support requires
   both output levels to be forced by the inputs in each split, at
   readings after an update and outside ambiguous execution windows.
4. Allowing larger deviations preserves possible histories. Grap
   therefore uses binary search to find the smallest compatible jitter.
   It retains the full result at the configured limit, even if a
   smaller bound singles out one solution. Each phase interval belongs
   to one period and controller. Combining independent minima and maxima
   can invent impossible schedules.
5. Grap reconstructs one example using the tightest bound and replays
   its concrete inputs with the controller interpreter. The example
   tick times are inferred. Input and output lines point to measured
   frames. An asterisk in the review marks a choice among uncertain inputs.

The experiment planner groups contiguous period ranges and merges
overlapping execution windows. It checks a constant trigger and a single
interruption, with cancellation inactive, through twelve periods of the
fastest surviving clock. It publishes a probe only if every combination
in each range agrees on a reading and at least two ranges disagree.
A test reading counts toward the probe only when that run confirms
the full stimulus windows. Every active reading still participates in
the combined check.

### Exports and limits

- `report.json` includes all normalized inputs and the separate training
  and combined results. `envelope` uses the requested limit. When the
  minimum differs, `tight` contains the separate result at that minimum.
  `clock-bands.csv` lists inclusive phase intervals by period, controller
  and jitter. `--check` reproduces the text exports from explicit inputs.
- Add `--graph` with [pygrap installed](instrumentation.md#build-the-python-extension).
  In `graph-index.json`, start at the combined search under `searches.holdout`.
  Follow `bounded_by`, `requires_update` and `observed_at` to inspect
  the frame pairs behind the jitter bound. Follow `illustrated_by`,
  `illustrates` and `checked_against` for the replay. The native graph
  is separate from the text reproduction check.
- Search allows 100,000 periods after the initial filter, 100,000
  ticks per run, 25,000 compatible bands per sweep and 12 million
  work units per split search, including minimum-jitter queries.
  A resource error stops publication. Narrow the period range or use
  a shorter capture with several well-separated transitions. The
  separate experiment planner skips large problems above 32 merged
  windows or 512 distinct groups of execution counts and controllers.
- Exit 0 means at least one supported combination at the requested
  jitter limit. Exit 1 means insufficient evidence or no solution.
  Exit 2 means invalid input, a resource error or failed reproduction.
