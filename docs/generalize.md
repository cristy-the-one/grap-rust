# Test a proposed rule across histories and delays

A [distinguishing experiment](distinguish.md) found two answers to one
question. After arming at 1 µs, a pulse at 2 µs and disarming at 4 µs, what
should a sample at 101 µs return? Resetting the pulse on arm gives quiet.
Resetting on disarm gives a warning.

Suppose the intended requirement is **“While off, the timer shall return
quiet on every sample.”** The [supplied model](../examples/restart-timer/rules.json)
does not require or permit sampling while off in its transition table.
The new rule is a hypothesis. A decision about whether that call belongs
in the interface still rests with the requirement owner.

## Run the experiment

[Build the Python extension](instrumentation.md#build-the-python-extension)
from this checkout. Use PowerShell from the repository root and new output
directories. The preview generates the original tests without invoking
Cargo. Use `--run` only on trusted local code that can accept exploratory
inputs. Builds, drivers and tests run with your permissions.

```powershell
$timer = 'examples/restart-timer'
$links = "$timer/links.json"
$out = 'target/timer-generalized'
python scripts/challenge.py $timer --profile $links --laws "$timer/rules.json" --out "$out-plan" --generalize
if ($LASTEXITCODE) { throw 'Preview failed' }
python scripts/challenge.py $timer --profile $links --laws "$timer/rules.json" --out $out --generalize --run
if ($LASTEXITCODE -ne 1) { throw 'Expected the original timer failure' }
Start-Process "$out/review.html"
```

`--generalize` includes [diagnosis](diagnosis.md) and [comparison](distinguish.md).
The executed example exits **1** because the original timer fails the
original model. The extra experiments leave the verdict, input rules,
candidate rankings and patches unchanged.

## Read the result

Grap tests each answer first across different histories at the same
delay, then across several delays in the same state. The clock starts at
zero. A delay is relative to the preceding input or to zero at startup.
The controller receives the cumulative time.

There are 13 distinct ways to reach `off` with room for another event
at depth seven. This count includes startup, a single disarm without a
pulse, sessions with multiple pulses and repeated restarts. Two different
histories that finish at the same timestamp are still separate tests.

| Proposed output while off | Delay after previous input | Reset on disarm | Reset on arm |
| --- | --- | ---: | ---: |
| Quiet | 97 µs | 6 / 13 | **13 / 13** |
| Quiet | All eight sampled delays | 30 / 104 | 41 / 104 |
| Warning | 97 µs | 7 / 13 | 0 / 13 |
| Warning | All eight sampled delays | 74 / 104 | 63 / 104 |

Each cell counts matches. At 102 µs, just one microsecond after the
distinguishing sample, both resets warn on the same three-event prefix.
That one shared failure rules out both candidates for the broader quiet
hypothesis. It does not show that the hypothesis is impossible.

Open **Compare histories by delay** to see how prior events affect each
output. Each column represents a separate run from a fresh controller.
**All repeated observations and logs** links both raw transcripts per
candidate and input.

## Check another implementation

The [alternative controller](../examples/restart-timer/alternatives/quiet.rs)
uses one optional timestamp. `None` represents off. An arm establishes a
new timestamp, a pulse updates it only while armed and disarming clears
it. Sampling while off returns quiet. This example was written to test
the hypothesis and stays outside the original library.

Run the exported quiet hypothesis on a separate copy. These commands use
the variables and report from the previous section.

```powershell
$report = Get-Content -Raw -Encoding UTF8 "$out/challenge.json" | ConvertFrom-Json
$trial = $report.laws.silence.diagnosis.comparison.generalization
$quiet = $trial.rules | Where-Object {
    $_.state -eq 'off' -and $_.event -eq 'sample' -and $_.scope -eq 'state' -and $_.expect -eq 0
}
if (-not $quiet.law) { throw 'No executable quiet hypothesis' }
$hypothesis = "$out/evidence/$($quiet.law)"
if ((Get-FileHash $hypothesis).Hash -ne $quiet.sha256) { throw 'Hypothesis changed' }
$copy = "$out-quiet"
if (Test-Path -LiteralPath $copy) { throw 'Choose a new directory' }
Copy-Item -LiteralPath $timer -Destination $copy -Recurse
Copy-Item -LiteralPath "$timer/alternatives/quiet.rs" -Destination "$copy/src/lib.rs"
python scripts/challenge.py $copy --profile $links --laws $hypothesis --out "$out-control" --run --mutate 'src/lib.rs::Timer::step'
```

The alternative passes all 185 histories twice. Those are the original 81
plus 104 new cases. The suite also detects all six mutations in this
implementation. The result covers the sampled inputs. A finite experiment
cannot prove the behavior for all possible histories or delays.

To derive alternative controllers from the same hypotheses, try
[state synthesis](synthesis.md). The search infers update rules and
the timeout without reading this reference implementation.

## How Grap builds the checks

1. Start with questions that separated at least two verified candidates.
   For each observed answer, propose a constant result for that state and
   event at the original delay and across the sampled delays. No answer
   becomes an approved requirement automatically.
2. Expand any saved replay back to its full model. Collect distinct legal
   prefixes at the chosen state, stopping before a terminal or the depth
   limit. Include the empty prefix when the state is initial.
3. Include zero delay, the question delay, the model's declared delays
   for that event and the immediate neighbors of those boundaries. For
   this question the delays are 0, 96, 97, 98, 99, 100, 101 and 102 µs.
   Exclude negative delays and clocks that cannot fit in a `u64`. A clock
   overflow leaves a gap in coverage.
4. Share executions across proposed answers. Each verified implementation
   gets a fresh build without instrumentation. For each input, replay the
   prefix with assertions and measure the final result in two separate
   test processes. Require agreement with earlier runs of identical inputs.
5. A single repeatable mismatch refutes that candidate for that hypothesis.
   A candidate fits only when every planned input matches. A panic,
   missing observation or inconsistent result earns no credit. If every
   candidate has a counterexample, the verdict is `none_fit`, even if
   their counterexamples differ.
6. Export one independent laws file per consistent hypothesis. Add a
   terminal observation for each new delay. Preserve every existing
   transition and every other supplied law. A contradiction with an
   existing expected result is marked `conflict` and gets no file.
   If a model would exceed the compiler's limits, the report records
   the reason and keeps the measured evidence.

The three search budgets are independent. `--diagnosis-limit` bounds
reset edits, `--probe-limit` bounds distinguishing inputs, and
`--generalize-limit` bounds additional history and delay combinations
per failing law (default 128, range 1–512). The last budget is shared
across questions. Grap rotates among state and event pairs, trying the
original delays first. A truncated search cannot establish a full match
for an incompletely tested hypothesis.

## Inspect the evidence

Read `laws.<id>.diagnosis.comparison.generalization` in `challenge.json`.
Each rule includes its scope, delays, counts, candidate assessments and
any counterexample numbers. A `common_witness` points to a probe on which
every candidate disagreed with that rule. Paths are relative to `evidence/`.
The generated Rust, run reports, individual logs and hypothesis files have
SHA-256 hashes for review.

In the graph, `generalizes` links a `RequirementQuestion` to a
`CandidateRule`. Follow `assesses` for each `ResetCandidate` result.
For a demonstrated mismatch, follow `refuted_by` to a `ProbeObservation`
and `observed_on` to the corresponding candidate, observed return value
and two log paths.
