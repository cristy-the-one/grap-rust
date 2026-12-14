# Learn a controller directly from recordings

A device reports link loss and recovery. You have logs of its inputs and
notifications, with no state diagram, Rust project or written timing rule.
Can a small deterministic controller explain what happened? Which new
experiment would expose a wrong explanation?

Run the [trace learner](../scripts/learn_traces.py) from the repository
root with Python 3.11 or newer. The default workflow is offline and uses
the standard library. Every example here uses synthetic observations.

If you can request new runs from reset and name the exact events and
delays to test, [active identification](active-identification.md) can
start from these recording formats or from an empty log. It tests a
behavioral claim for a declared maximum number of states.

## Make a prediction before looking at the next run

```powershell
$p = 'examples/link-recordings'
python scripts/learn_traces.py "$p/watcher.csv" --out target/watcher-fit
```

Open `target/watcher-fit/review.html`. The [training CSV](../examples/link-recordings/watcher.csv)
contains 11 runs and 64 observations. There are 43 distinct timed input
prefixes. The learner finds five states and checks ten pairs of actual
histories that force those states apart. All three shortlisted controllers
replay every observation without assumed table cells. They disagree on
the recovery threshold.

The proposed experiments start from independent resets. Inputs use
absolute microseconds since reset. Send `miss` at 100000, 200000 and
300000, then `good` at 349998. All candidates predict 0, 0, 1, 0.
The final good frame separates them.

| Final time (µs) | Gap (µs) | #1 · 49999 | #2 · 50000 | #3 · 50001 |
| ---: | ---: | ---: | ---: | ---: |
| 399997 | 49999 | −1 | 0 | 0 |
| 399998 | 50000 | −1 | −1 | 0 |

`record.csv` is a blank recording sheet for the proposed inputs.
Give the operator a copy without the predictions. Confirm that each
sequence is permitted, start each run from reset and enter the actual
timestamps and outputs. A blank output is an error. `experiments.csv`
includes predictions for comparison. The command never sends frames.

## Test on unseen measurements

```powershell
$trial = @("$p/watcher.csv", '--holdout', "$p/probe.candump", '--can-map', "$p/frames.json")
python scripts/learn_traces.py @trial --out target/watcher-test
python scripts/learn_traces.py @trial --check target/watcher-test
```

The [CAN capture](../examples/link-recordings/probe.candump) contains two
runs. Eight observations repeat training prefixes. Only two test new
input histories. Line 7 reports 0 and rules out #1. Line 13 reports −1
and rules out #3. **Only #2 matches both runs.** Its 50,000 µs threshold
is consistent with these observations. Other controller structures and
unmeasured inputs remain open.

Use `--holdout` once per test file. The candidates, their distinguishing
histories and the experiment selection are fixed from training alone.
The report lists each candidate's first discrepancy per held-out run.
An unknown event stops that replay because the next state is unknown.
Repeated inputs are counted separately from novel histories. A recording
that repeats only known inputs receives the status `repeated`. Byte-identical
files are rejected even if their names differ.

## Investigate a disagreement

```powershell
python scripts/learn_traces.py "$p/watcher.csv" "$p/disagreement.jsonl" --out target/watcher-conflict
```

This run deliberately exits 1. The [additional recording](../examples/link-recordings/disagreement.jsonl)
reports 0 after the third missed frame. Four other runs report 1 after the
same sequence at the same times. The report retains all five file, run
and line references. Inspect initial conditions, dropped frames, timing
resolution and configuration changes before treating this as a device fault.

A training conflict prevents fitting. A conflict involving held-out data
keeps the original hypotheses visible and marks the overall result
`conflict`. A new input that defeats every candidate without contradicting
an earlier observation receives the separate status `refuted`.

To study one response in detail, use the
[hidden variable search](hidden-variables.md) with `--context`. On the
same watcher recordings it finds that two earlier consecutive misses
distinguish the notification. Adding the conflicting run forces at
least two different startup modes under deterministic replay.

## Recording contract

CSV and JSON Lines use exactly these fields. CSV needs a header. JSON Lines
needs one object per physical line. Both use UTF-8. Blank lines are ignored
and still count toward line numbers.

| Field | Meaning |
| --- | --- |
| `run` | File-local string identifier for one independent startup. ASCII letters, digits, dot, underscore and hyphen, up to 64 characters. Begin with a letter, digit or underscore. |
| `us` | Integer time from reset in microseconds, from 0 to 2⁶⁴ − 1. |
| `event` | Lowercase ASCII identifier beginning with a letter, then letters, digits or underscores, up to 48 characters. |
| `output` | Signed 32-bit integer measured on that input. Use 0 for silence only when the recording actually establishes silence. |

Runs can be interleaved. File order resolves equal timestamps within
each run. A backward clock is rejected. Runs with the same ID in separate
files start independently. Use a single device configuration and a known
reset for each run. Include every input that can change the behavior
under study.

For SocketCAN `candump -L` data frames, use a `.log` or `.candump` file
and an explicit [frame map](../examples/link-recordings/frames.json).
The supported layout carries the event code and its observed response
in distinct zero-based bytes of the **same diagnostic frame**. In the
example, `710` resets the run and `711` carries the event in byte 0 and
the signed response in byte 1. The decoder uses integer timestamp
arithmetic and accepts one to six fractional digits. Three-digit and
eight-digit hexadecimal IDs distinguish standard and extended frames.
A second `#` plus a flags nibble introduces a CAN FD payload.

The reader counts unrelated data frames. It rejects unmapped event
bytes, incomplete samples, missing resets and backward timestamps on
the selected frames. For signals on separate IDs, use
[asynchronous signal analysis](signal-delays.md) with a DBC and
predicate profile. That mode compares delayed signal levels without
assigning responses to individual requests. If the task period and
phase are known, [sampled controller inference](signal-memory.md)
can also compare timers, cancellation, latches and hysteresis on
separate IDs. Use [clock inference](signal-clock.md) to estimate the
period, phase and jitter of one task. When several tasks pass the
signal along, [compare execution chains](signal-chain.md) to separate
transport time from scheduling waits and plan intermediate measurements.
If the receiver can read an older update, [compare delivery policies](signal-delivery.md)
and check whether an early reading can distinguish them.
Add [`--what-if`](what-if.md) to compare proposed clock, delivery and route
changes on the surviving chains. The original measurements and planned
experiments stay unchanged.
Use [`--resources`](resource-scheduling.md) to check periodic CPU jobs
and bus frames, either on the fitted chains alone or with `--what-if`.
Add [`--synthesize`](architecture-synthesis.md) to search allowed schedule
changes under a deadline and CPU and bus limits. Grap ranks feasible
designs and exports the selected settings for a one-design replay.
The general controller learner above uses explicit input and output pairs.

## Reproduce and inspect the evidence

- `report.json` includes the normalized observations, source names and
  SHA-256 digests, the CAN map if supplied, candidate tables, search
  limits, predicted experiments and validation results. Treat its
  contents as you would the original recordings.
- `review.html` works offline. A pair's source row identifies the last
  observation of its complete history from reset.
- `controllers.rs` contains one independent Rust module per candidate
  and replay tests built solely from training. `Controller::step` returns
  `None` for unknown events or a backward clock and leaves state unchanged.
- `--check` recomputes the report and text exports byte for byte from the
  same explicit files, filenames, order and options. Keep the originals
  if you need to repeat the analysis. It checks reproducibility. Capture
  authenticity is outside its scope.
- With [pygrap installed](instrumentation.md#build-the-python-extension),
  add `--graph` to a fresh `--out` run. `graph-index.json` gives node IDs.
  From a `ControllerHypothesis`, follow `distinguished_by` then `witnessed_at`
  to the supporting observations. Follow `predicts` then `observed_at` to
  the experiment results, or `refuted_at` to a mismatching row. The optional
  native index is a derivative and is outside the text replay check.

```powershell
rustc --edition 2021 --test target/watcher-test/controllers.rs -o target/watcher-tests.exe
& .\target\watcher-tests.exe
```

## Limits and result codes

The [hidden-state learner](hidden.md) uses the current state, event and
gap since the preceding input or startup. It supports six event names,
eight states and two delay boundaries. `--limit` chooses 1–8 shortlisted
candidates, default 8. `--depth` bounds proposed experiments to 1–8 inputs,
default 5. The search stops after 50,000 symbolic cells. A missing
separating experiment within the budget leaves the difference unresolved.

The reader accepts up to 64 recording files, 32 MiB including the map,
100,000 observations and 65,535 distinct training prefixes. If a long
run exceeds the 512-node fitting budget, Grap tries the first 64, 128,
256 and 512 prefixes in breadth-first order. It retains only candidates
that replay **all** training prefixes. This sampling never introduces
a synthetic reset. A failure late in a run can therefore reject every
sampled model. The report records sampling, omitted events and first
discrepancies. A pass establishes agreement only on the finite recordings.

| Exit | Meaning |
| ---: | --- |
| 0 | Learned a controller, matched the held-out runs or replayed only repeated inputs. Check the precise status. |
| 1 | Conflict, no fit, incomplete fit, unmodeled input or every candidate refuted. The report remains available. |
| 2 | Invalid input, I/O error or a failed reproduction check. |

A successful `--check` preserves the original analysis exit code.
