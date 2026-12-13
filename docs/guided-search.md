# Find and replay a failing input

The [watchdog example](../examples/session_controller.rs) passes its smoke
test. It still has a bug. A heartbeat from a previous armed period can make
the warning come on early in the next period. [Grap's explorer](../scripts/explore.py)
can find this failure without a fault switch, reduce it to six calls and save
those calls for retesting.

For a Cargo library, the [state machine workflow](state-machines.md) accepts
other event names, states, delays and expected results. It searches legal
histories for a shorter reproduction and checks the result in a fresh build.

[Build pygrap from this checkout](instrumentation.md#build-the-python-extension)
first. The Rust parser now reports borrowed receivers and literal switches.
Use PowerShell from the repository root and choose a **new output directory**
for each command. The source stays untouched.

## Preview the inputs

```powershell
$src = 'examples/session_controller.rs'
$rules = 'examples/heartbeat-rules.json'
python scripts/explore.py $src --profile $rules --drive missing-heartbeat --out target/session-plan
Start-Process target/session-plan/review.html
```

By default the explorer writes `plan.json`, `instrumented.rs` and an offline
`review.html`. You can inspect them without compiling or executing the input.
Only use `--run` with trusted local source. It invokes `rustc --edition=2021`
once and starts each test in a fresh process with your permissions and
environment. The temporary working directory provides no security isolation.
The explorer accepts a standalone Rust source file with a `main` function.
Cargo projects, external crates and archives are outside its scope.

## Start with the passing test

This optional step records the original `main`. You can also start the search
without prior evidence by omitting `--events` in the next command.

```powershell
python scripts/instrument.py $src --profile $rules --out target/session-smoke
rustc --edition=2021 target/session-smoke/instrumented.rs -o target/session-smoke/smoke.exe
$env:GRAP_TRACE = "$PWD\target\session-smoke\sample.json"
& target/session-smoke/smoke.exe
python scripts/trace_evidence.py $env:GRAP_TRACE --temporal --profile $rules --fail-on-violation
```

The smoke test checks one heartbeat in one armed period. Its recording
accounts for three of the 36 samples in the search. Prior recordings must
match the project and SHA-256 of the source bytes. Grap prioritizes histories
with the fewest recorded samples. It skips streams reporting lost events
when computing these priorities. Every verdict in the search uses a new run.

## Drive the watchdog

```powershell
python scripts/explore.py $src --profile $rules --drive missing-heartbeat --events $env:GRAP_TRACE --out target/session-search --run
Start-Process target/session-search/review.html
```

Expect exit code **1**. Open the confirmed counterexample, its independent
repeat and the simpler inputs. The warning table links each sampled value to
a run. The execution history links to the raw recordings.

| Logical time (µs) | Call | Significance |
| ---: | --- | --- |
| 0 | `arm` | Start the first period. |
| 1 | `heartbeat` | Store the last pulse. |
| 2 | `disarm` | End the first period. |
| 3 | `arm` | A fresh 300,000 µs timeout starts here. |
| 300,002 | `warning` | The controller returns true after only 299,999 µs. |
| 300,003 | `warning` | The warning is due now. |

The faulty `arm` keeps `last_pulse` from the first period. This test catches
the warning one microsecond before it is due. It does not establish the
exact instant the output first changed. Keeping both samples lets a fixed
implementation demonstrate the required transition.

The driver constructs one `Default` controller per process and calls its real
methods instead of the original smoke test. Each method must have a borrowed
receiver and one `now_us: u64` parameter. The `arm`, `heartbeat` and `disarm`
methods return unit. The `warning` method returns `bool`. Use the same
[requirement markers and event aliases](instrumentation.md) as the example.
The generated calls supply times. The recorded return value supplies the
observation, which [temporal replay](temporal.md) evaluates against the rule.

The search covers one or two armed periods, with zero, one or two heartbeats
per period. State changes are spaced one microsecond apart. Grap samples
the final period one microsecond before, at and one microsecond after the
timeout, measured from the latest arm or heartbeat. This gives 12 histories
and 36 boundary points. Reduction tries removing a period, a heartbeat or
the final sample, recomputing timestamps each time.

With the optional [post-disarm rule](temporal.md#start-with-the-300-ms-heartbeat),
the driver also samples the warning after each disarm and ends each history
with a disarm and a final warning sample. The boundary table counts only
armed samples. [Mutation testing](mutation-testing.md) can select a smaller
set of histories that retains detection of the tested edits.

## Retest a correction

Save `regressions.json` together with the original profile. To try the saved
input immediately, use the [other heartbeat controller](../examples/heartbeat_controller.rs),
which resets its clock on every arm.

```powershell
$suite = 'target/session-search/regressions.json'
$fixed = 'examples/heartbeat_controller.rs'
python scripts/explore.py $fixed --profile $rules --regress $suite --out target/session-retest --run
python scripts/explore.py $fixed --profile $rules --drive missing-heartbeat --out target/session-recheck --run
```

Both commands should exit **0**. To test a one-line fix instead, copy the
faulty example, add `self.last_pulse = None;` inside `arm` before setting
`armed_at`, and point `$fixed` at that copy.

Regression mode accepts a revised source and records both source hashes.
The profile must match byte for byte. Each saved input must be valid in the
current domain. Grap runs each distinct input twice and checks the current
recordings against the profile. It also compares a digest of the triggering
events for each saved check, such as watchdog calls and times or FIFO
insertions. If the triggering conditions change, an otherwise passing result
is inconclusive. An observed violation still fails. Use a fresh search after
changing the profile or deliberately changing the input domain.

## Explore concurrent behavior

```powershell
python scripts/explore.py examples/causal_controller.rs --profile examples/causal-profile.json --out target/pipeline-search --run
Start-Process target/pipeline-search/review.html
```

In switch mode the Rust parser finds literal presence tests such as
`std::env::args().any(|a| a == "--migrate")` in `main`. Grap tries the empty
input, the combined switches, then smaller subsets. For an inconclusive
recording it also tries removing one switch at a time. Use `--check delivery`
to select just the FIFO rule. With `--events`, previously unresolved checks
get first use of the reduction budget.

The [concurrent example](causal.md) has eight switch combinations.
`--reverse` exposes a FIFO violation. `--migrate` exposes both a wrong-thread
resume and a wrong-engine dispatch. With `--unlinked`, missing synchronization
can leave checks inconclusive. These experiments sample actual schedules.
They cannot establish correctness across all interleavings.

## Interpret the results

The default `--budget 32` counts process launches, including reductions and
confirmations. `--timeout 5` limits each execution in seconds. Planned seeds
can yield to reductions within that budget. A reduced input must reproduce
the same check and failure signature. A fresh confirmation must also match
the trigger digest. A different outcome is marked `unstable`. An unavailable
repeat is `unconfirmed`. Only confirmed cases go into `regressions.json`.
The selected input is local to the reductions tried and the available budget.

`report.json` contains the inputs, case IDs, purposes, capture hashes, verdicts
and confirmation links. `--json` also prints the report on standard output.
Counts include all checks across all runs, including repeats.

| Exit | Meaning |
| ---: | --- |
| 0 | Plan created, or every selected check observed for the completed run. |
| 1 | At least one violation, even if other checks remain unresolved or the failure varies. |
| 2 | Invalid input, build or execution error, exhausted budget or incomplete evidence without a violation. |
