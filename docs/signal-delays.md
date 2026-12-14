# Which signal explains a delayed response?

A display switches to night mode after the ambient light drops and the
lamps come on. Both changes occur in different CAN messages, and the
display reports its mode on a third schedule. Which input matters?

The [synthetic example](../examples/display-signals) tests a family of
explanations. Each rule reads one or two input conditions at the same
fixed delay before a measured response. Grap retains every integer delay
consistent with the available measurements and proposes experiments to
separate the remaining rules.

## Try the recordings

Run from the repository root with Python 3.11 or newer and the project's
`cantools` dependency. Use a fresh directory for each `--out` run. The
command only reads files and never transmits CAN frames.

```powershell
$p = 'examples/display-signals'
$base = @("$p/together.candump", '--dbc', "$p/display.dbc", '--signals', "$p/signals.json")
python scripts/learn_traces.py @base --out target/display-training
```

Open `target/display-training/review.html`. The [first run](../examples/display-signals/together.candump)
leaves four of fourteen rules possible. The low-light input and lamps
change together closely enough that each rule can explain the response.

| Rule | Training delays (µs) | Bright, lamps on | Dark, lamps off |
| --- | ---: | ---: | ---: |
| H1 · dark | 4,001–23,999 | 0 | 1 |
| H3 · lamps | 2,001–21,999 | 1 | 0 |
| H5 · dark AND lamps | 2,001–21,999 | 0 | 0 |
| H7 · dark OR lamps | 4,001–23,999 | 1 | 1 |

A single binary result cannot distinguish four rules. Grap finds the
two columns above by selecting a smallest set of constant input assignments
that separates every pair. `experiments.csv` includes predictions.
`record.csv` omits them and provides a worksheet for an operator. Confirm
that the input combinations are feasible before trying them on a bench.
Use an actual capture for validation.

```powershell
$test = $base + @('--holdout', "$p/apart.candump")
python scripts/learn_traces.py @test --out target/display-validation
python scripts/learn_traces.py @test --check target/display-validation
```

Open `target/display-validation/review.html`. The
[held-out file](../examples/display-signals/apart.candump) contains three
independent runs. Lines 13 and 28 both report day mode under the two
separating assignments. Only **dark AND lamps** remains possible.

The third run narrows the delay. The ambient light stays low. The lamp
signal is off at 49,000 µs and on at 50,000 µs.

| Display sample | What it rules out |
| --- | --- |
| Line 53 · day at 64,000 µs | At a delay of 14,000 µs, the input time is 50,000 µs, when both inputs are true. This contradicts day mode. The same applies to every shorter delay left after training. |
| Line 54 · night at 65,000 µs | At 16,000 µs the input time is 49,000 µs, when the lamps are off. This contradicts night mode. Every longer surviving delay also fails. |

The remaining interval is **14,001–15,999 µs**. The report illustrates
15,000 µs because that delay gives the most comparable held-out samples.
Nine low and three high samples match, and six samples lack sufficient
input coverage. All 1,999 surviving delays remain in the result.

## Check the limits of the evidence

```powershell
python scripts/learn_traces.py @base --holdout "$p/gap.candump" --out target/display-gap
```

This command deliberately exits 1. In the [gap example](../examples/display-signals/gap.candump),
two low-light samples arrive 60,000 µs apart. The configured limit is
10,000 µs. Equal endpoint values cannot bridge the gap. None of the four
training rules has evidence for both output levels in this capture.
A missing sample supplies no evidence that the measured level was zero.

A tested rule can agree because the signals share another cause. The
analysis does not establish physical causation. The interval describes
a relationship between measured signals and can include scheduling and
transport delay. An unmeasured input, a latched mode, hysteresis, variable
latency or two different path delays can invalidate the model.
With a known task schedule, use the same DBC reader to
[test for controller memory](signal-memory.md) on independent signal
samples. For explicit input and output pairs with controller memory, see
[learning from recordings](learn-traces.md).

## Use your own data

Supply one [DBC](../examples/display-signals/display.dbc), one
[profile](../examples/display-signals/signals.json) and timestamped
`candump -L` data frames. Pass additional training files as positional
arguments and repeat `--holdout` for separate test files. All files use the
same channel, predicates and delay range. Identical file contents are
rejected. Related captures with different bytes can still overlap, so use
independent runs when evaluating generalization.

- `channel` selects one common capture clock. Standard and extended frame
  IDs remain distinct. Payload lengths must match the DBC. The decoder
  supports classic and FD data frames, signed integer signals, bit layout,
  scaling, offsets and multiplexing. Inactive branches are unknown.
- `reset_id` is an optional three- or eight-digit hexadecimal string.
  Each such frame starts a fresh run. When omitted, each file starts a
  separate run at the first selected frame. Frames before a required
  reset, backward timestamps and conflicting samples of one signal at
  the same instant are errors. Different signals at the same timestamp
  are simultaneous. File order does not imply causation.
- `delay_us` is an inclusive pair of unsigned integer microsecond bounds.
  Both inputs to a rule use the same delay for every run. The held-out
  analysis can only narrow the training intervals.
- `inputs` maps one to four unique aliases to predicates. `output` is one
  response predicate. Use a distinct `Message.Signal` for each. Compare
  its physical value with a numeric `value` using `eq`, `ge` or `le`.
  `max_gap_us` is the largest interval across which equal input levels
  may be treated as stable. Choose it from the actual publication period
  and jitter. For outputs the limit marks gaps in the review. Responses
  are evaluated only at actual sample times.

## How to read the result

The timeline marks observed samples with dots. Two equal input levels
are joined only within their gap limit. Different endpoint values leave
the intervening times unknown. The checker never carries the first
sample backward or the last sample forward. A partial input still gives
a prediction if every completion agrees. For instance, a known false
input forces an AND to be false.

For each constant input region `[a, b]` and output time `t`, Grap evaluates
all delays in `[t − b, t − a]` together. The search compares identity,
inversion and the ten two-input Boolean functions that depend on both
inputs. It rules out a delay on the first known disagreement and retains
disjoint intervals separately. The JSON report distinguishes two sets.

- `possible_us` includes every delay with no known contradiction.
- `supported_us` also requires at least one matching low and high
  response at that same delay in every evaluated split.

Training fixes the rules, initial ranges and experiment choices. Grap
credits a held-out experiment only if every selected input stays known
at the proposed level over the complete configured delay window. The
suggested assignments distinguish the Boolean rules. Additional timing
observations can narrow delays within a rule.

`report.json` includes the source digests, normalized samples, input rows
and counterexamples. `--check` recomputes the text exports from explicit
inputs. With [pygrap installed](instrumentation.md#build-the-python-extension),
add `--graph` to a fresh `--out` run. Starting at a `SignalHypothesis` in
`graph-index.json`, follow `contradicted_by` or `supported_by` to a
`DelayComparison`, then `uses_sample` or `observed_at` to the original
`SignalSample`. `decoded_as` identifies the DBC signal. The optional graph
is outside the text replay check.

The reader accepts 64 capture files, 32 MiB including the profile and
DBC, and 100,000 selected samples. The search limits each split to two
million overlapping input regions and output samples. A budget error
stops publication.

| Exit | Result |
| ---: | --- |
| 0 | `single` or `ambiguous`. At least one rule is supported. Inspect all possible alternatives. |
| 1 | `insufficient` or `refuted`. The report remains available. |
| 2 | Invalid inputs, a budget failure or a failed reproduction check. |
