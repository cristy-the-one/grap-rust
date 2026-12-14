# What does the display remember?

A display switches to night mode 500 ms after the first low-light sample.
Does it require continuous darkness? Does one bright cycle erase the count?
Once the display is on, what switches it off?

Grap compares sampled controllers against time-stamped DBC signals. It keeps
track of which input histories remain possible, then searches for a single
experiment that gives every surviving controller a different output history.
The examples use a synthetic display and a known 100 ms evaluation period.
All commands run offline and read recordings without transmitting CAN frames.

## Run the experiment

From the repository root, use Python 3.11 or newer with the project's
`cantools` dependency. Choose a fresh directory for each `--out` command.

```powershell
$p = 'examples/display-signals'
$base = @("$p/qualify.candump", '--dbc', "$p/display.dbc", '--signals', "$p/memory.json")
python scripts/learn_traces.py @base --out target/display-memory-fit
```

Open `target/display-memory-fit/review.html`. The
[training recording](../examples/display-signals/qualify.candump)
leaves eight of 78 controllers. They all switch on at the sixth consecutive
dark tick and off at 100 lx. The first through sixth ticks span five
periods, or 500 ms. Three questions remain open.

| Question | Alternative A | Alternative B |
| --- | --- | --- |
| What does a bright tick do before activation? | Restart the count | Retain the count until darkness returns |
| What releases an active display? | Any loss of darkness | Brightness at or above 80 lx |
| What happens when the lamps switch off? | Ignore the change | Cancel progress and clear night mode |

A 15-tick sequence distinguishes all eight controllers in one run.
Only three binary readings are needed to distinguish their predictions.
Two more readings let every candidate demonstrate both output levels.

| Tick | Input and observation | Purpose |
| ---: | --- | --- |
| 1–5 | Dark with lamps on. Read tick 1. | Confirm day mode and build a partial count. |
| 6 | Raise brightness to 65 lx for one tick. | Interrupt the count before activation. |
| 7 | Return to darkness and read the output. | A retained count reaches six. A restarted count reaches one. |
| 8 | Switch the lamps off for one tick, still in darkness. | Exercise cancellation. |
| 9–14 | Restore the lamps and stay dark. Read ticks 12 and 14. | Test cancellation at tick 12 and confirm activation at tick 14. |
| 15 | Return to 65 lx and read the output. | Separate immediate release from hysteresis. |

The worksheet `record.csv` omits predictions. Each `value_<alias>` is an
example **physical value**. For instance, the `override` predicate means
`Lighting.Lamps == 0`, so a worksheet value of 1 disables the override.
Equivalent values within a band give the same prediction. The
`read` column marks distinguishing and control readings.
Check that the proposed combination and schedule are feasible on the bench.
Use an actual capture for validation.

```powershell
$test = $base + @('--holdout', "$p/interrupted.candump")
python scripts/learn_traces.py @test --out target/display-memory-test
python scripts/learn_traces.py @test --check target/display-memory-test
```

The [independent example](../examples/display-signals/interrupted.candump)
returns **1, 0, 1** at ticks 7, 12 and 15. Only M64 matches. It remembers
the count across an interruption, clears on override and uses hysteresis.
The first contradictions for the other controllers are at lines 29, 33
and 61. The full check uses even the responses outside the experiment.

**How precisely is the release threshold known?** The profile tests 80 lx.
The display stays on at 65 lx and switches off at 100 lx. Under the tested
hysteresis model those observations require **65 lx < release ≤ 100 lx**.
The profile's choice of 80 lx is one compatible setting. Tick 16 supplies
the upper bound after the distinguishing experiment has ended.

```powershell
python scripts/learn_traces.py @base --holdout "$p/missing-lux.candump" --out target/display-memory-gap
```

[Removing the light frame at tick 15](../examples/display-signals/missing-lux.candump)
leaves a 200 ms gap, longer than the 110 ms limit. The display could
have stayed on because it was still dark. M62 and M64 both remain possible.

## Isolate the timer question

Add [a second training run](../examples/display-signals/release.candump)
that exercises release and cancellation. M58 and M64 remain. They differ
only in whether the pending count survives an interruption.

```powershell
$pair = @("$p/release.candump") + $test
python scripts/learn_traces.py @pair --out target/display-memory-pair
```

The shortest experiment now takes **seven ticks**. Apply five dark ticks,
one intermediate tick, then one dark tick. Read the output on tick 7.
Six ticks cannot distinguish the policies. Activation needs six qualifying
samples, and a distinguishing history needs at least one interruption.
M58 also needs a longer run to demonstrate its high output. The held-out
capture includes that continuation.

## Use other recordings

The [memory profile](../examples/display-signals/memory.json) uses the same
[DBC](../examples/display-signals/display.dbc), `channel`, optional
`reset_id`, input predicates, output predicate and gap limits as the
[fixed-delay analysis](signal-delays.md#use-your-own-data). Select exactly
one analysis per profile. Use `memory` for a known clock, `clock` to fit
one schedule, `chain` for [several communicating tasks](signal-chain.md)
or `delay_us` for a fixed delay. Provide independent files for training
and validation. Repeat `--holdout` for additional test captures.

| Field in `memory` | Meaning |
| --- | --- |
| `period_us` | Positive integer time between evaluations. |
| `phase_us` | First evaluation relative to reset, from 0 through one less than the period. |
| `trigger` | Alias of the qualifying input. If present, the only other input is a candidate cancellation predicate. |
| `max_qualify_us` | Search from immediate activation through this inclusive limit in whole periods, up to 64 periods. |
| `release_values` | Optional list of up to four distinct physical thresholds. For a `le` trigger each must be higher. For `ge` each must be lower. An `eq` trigger supports immediate release or a latch. |

Each threshold must create a distinct band representable by the DBC signal.
The worksheet picks values using the bit width, signedness, scale, offset
and declared physical range. A DBC range of `[0|0]` is treated as unspecified.
The search assumes independent control of the two inputs. Real hardware
or mutually exclusive multiplexed signals may restrict feasible sequences.

### Timing and missing data

- Reset initializes the output and count to zero. Without `reset_id`, the
  first selected frame in each file sets the origin. Use that option only
  if the recording starts from the assumed state.
- At each tick Grap evaluates the inputs, updates the controller, then
  compares all active output samples before the next tick. A sample exactly
  on a tick sees the updated state. Inactive and pre-clock outputs are
  listed separately. The output gap limit annotates the timeline.
- Exact input samples take priority. For a pair of adjacent active samples
  within the gap limit, equal predicate results are assumed stable.
  A threshold crossing leaves its time unknown. Missing endpoints, gaps
  over the limit and inactive branches allow every band. Each uncertain
  tick may take any compatible input. No slew rate or cross-signal
  correlation is assumed.
- A candidate can require consecutive qualifying samples or retain the
  pending count across nonqualifying ticks. A release condition applies
  once active. A latch stays on until reset or an enabled override.
  Cancellation takes priority over qualification and clears the count.
- An output is compatible if a continuous input history from reset can
  explain it and all earlier readings. A separate calculation ignores
  earlier outputs and counts only predictions forced by the inputs.
  Support requires forced matches at both levels in each evaluated split.
  A model may remain possible without that support.
- Release bounds use adjacent measured ticks starting in the ON state.
  If cancellation could explain an OFF reading, that transition supplies
  no release bound for a controller with cancellation. Bracketed inputs
  give conservative bounds from the endpoint values. Bounds are necessary
  conditions. Other candidate parameters can impose additional constraints.

The task schedule, reset behavior and output visibility are assumptions.
Unknown phase, transport latency or asynchronous updates inside one
period may invalidate this model. Agreement cannot establish causation.
If the period and phase are unknown, use
[clock inference](signal-clock.md) to compare schedules and bound the
timing variation required by the recordings.

### Search and reproducibility

Training fixes the hypotheses, experiment, CSV predictions and Rust code.
Holdout scoring can eliminate controllers. It credits an experimental
reading only when the entire input prefix is known from reset and matches
the proposed bands. A reading on a different history still tests the
controller. Separate runs are never stitched together.

For two through eight remaining controllers, breadth-first search tracks
their states and which controllers have emitted identical output histories.
A pair that has already differed stays distinguished. The first complete
separation minimizes ticks from reset over the profile's events. Grap then
finds a minimum set of readings for that sequence and adds the fewest
control readings for the missing levels with those choices fixed. The
report flags any levels that still require another experiment.

The search stops at 50,000 distinct configurations. A limited search
reports partial separation without claiming optimality. More than eight
survivors require additional training for experiment planning. The
[reader limits](signal-delays.md#how-to-read-the-result) also apply to
recording size and sample count. Memory analysis permits 100,000 ticks
overall and five million controller comparisons per split, counting each
run, tick and measured response.

- `report.json` contains the exact signal rows, tick alternatives,
  counterexamples, state paths for the experiment and release bounds.
  `--check` reproduces the report and text exports from explicit inputs.
- `controllers.rs` contains the training survivors when there are at most
  eight and at least one known input prefix with a response. Call
  `step` once per scheduled tick using event names from the report.
  The caller enforces the clock. Rust tests stop at the first uncertain
  input in each run and advance through missing responses without
  asserting a value.
- With [pygrap installed](instrumentation.md#build-the-python-extension),
  add `--graph` to a new `--out` run. From a `ControllerHypothesis`, follow
  `contradicted_by` to a `MemoryComparison`, then `at_tick` and
  `previous_tick` to examine the input history. Follow `constrained_by`
  to a `ReleaseBound` and `uses_sample` to the original brightness frame.
  The optional graph is outside the text replay check.

Exit 0 means at least one supported controller, possibly with alternatives.
Exit 1 denotes insufficient evidence or all candidates refuted. Exit 2
denotes invalid input, a failed replay or a resource error.
