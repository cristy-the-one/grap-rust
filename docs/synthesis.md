# Infer controller state from executable requirements

Two different histories can reach the same input at the same instant.
In the [restart timer](../examples/restart-timer/src/lib.rs), the model
requires a warning for `arm@1 → sample@101` and quiet for
`arm@1 → pulse@2 → sample@101`. An event name and the current time
alone cannot distinguish them. What does the implementation need to remember?

`--synthesize` searches a bounded set of controller designs. It learns
from the declared events, timestamps and expected outputs. It receives
no reference implementation, internal field values or oracle state names.
The Rust parser finds the private fields and dispatch method to replace
in an isolated build. The original source, laws and exit code stay intact.

To check a design beyond the training depth, use [controller proofs](controller-proofs.md).
Confirmed failures become new inputs for later candidates.

The default search below covers the scalar families. Use
[`--timed`](timed.md) to infer two independent clocks, a mode bit
and up to four output regions per branch. It includes `--prove`.

## Compare two models

[Build pygrap from this checkout](instrumentation.md#build-the-python-extension).
Use PowerShell from the repository root and fresh output directories.
Preview performs inference without Cargo. Use `--run` only with trusted
code. Cargo builds and executes the project with your permissions.

```powershell
$timer = 'examples/restart-timer'
$links = "$timer/links.json"
$original = "$timer/rules.json"
$out = 'target/timer-synthesis'
python scripts/challenge.py $timer --profile $links --laws $original --out "$out-plan" --synthesize
if ($LASTEXITCODE) { throw 'Preview failed' }
python scripts/challenge.py $timer --profile $links --laws $original --out $out --synthesize --run
if ($LASTEXITCODE -ne 1) { throw 'Expected the original timer failure' }
```

Now suppose a sample while off must return quiet. Run the
[generalization experiment](generalize.md#run-the-experiment) once to
produce the hypotheses. Select the broader quiet hypothesis by meaning
and check its hash. This is a separate experiment, with no change to the
original model.

```powershell
$trial = 'target/timer-generalized'
$report = Get-Content -Raw -Encoding UTF8 "$trial/challenge.json" | ConvertFrom-Json
$grid = $report.laws.silence.diagnosis.comparison.generalization
$quiet = $grid.rules | Where-Object {
    $_.state -eq 'off' -and $_.event -eq 'sample' -and $_.scope -eq 'state' -and $_.expect -eq 0
}
if (-not $quiet.law) { throw 'No quiet hypothesis' }
$rules = "$trial/evidence/$($quiet.law)"
if ((Get-FileHash $rules).Hash -ne $quiet.sha256) { throw 'Hypothesis changed' }
$expanded = 'target/timer-synthesis-quiet'
python scripts/challenge.py $timer --profile $links --laws $rules --out $expanded --synthesize --distinguish --run
if ($LASTEXITCODE -ne 1) { throw 'Expected the original timer failure' }
Start-Process "$expanded/review.html"
```

The counterexample at the top describes the original build. Read **State
synthesis** for separate results on the proposed implementations.

| Update policies fitting the model | Tried | Original 81 cases | With 104 off-state cases |
| --- | ---: | ---: | ---: |
| No stored state | 1 | 0 | 0 |
| One Boolean | 64 | 0 | 0 |
| Timestamp starting at zero | 27 | 3 | 0 |
| Optional timestamp starting empty | 64 | 8 | 2 |

The plain timestamp can remember the latest arm or pulse. It confuses
100 µs since startup with 100 µs since arming. Both remaining designs
use one `Option<u64>`. Arming stores the time. Disarming clears it. An
empty timestamp means quiet. While active, a sample warns at age 100 µs
or greater. The difference is what a pulse does to an empty timestamp.

## Resolve one ambiguity at a time

With `--distinguish`, Grap also attempts reset diagnosis and can run
a separate experiment outside the model. From startup, `pulse@1 →
sample@101` returns quiet with a conditional refresh and warning with
an unconditional timestamp write. The model omits this sequence. The
requirement owner may also decide that the sequence is forbidden.

Each proposed answer includes the common prefix outputs observed in both
runs. The following loop checks **both** hypotheses independently. Each
adds one history and leaves exactly one fitting update policy. If the
suite is full, the report labels standalone cases and this loop stops.

```powershell
$run = Get-Content -Raw -Encoding UTF8 "$expanded/challenge.json" | ConvertFrom-Json
$design = $run.synthesis[0]
$question = $design.comparison.question
if (-not $question.includes_suite) { throw 'Expected combined alternatives' }
foreach ($option in $question.alternatives) {
    $file = "$expanded/evidence/$($option.law)"
    if ((Get-FileHash $file).Hash -ne $option.sha256) { throw 'Changed answer' }
    $dest = "target/synthesis-closed-$($option.value)"
    python scripts/challenge.py $timer --profile $links --laws $file --out $dest --synthesize --run
    if ($LASTEXITCODE -ne 1) { throw 'Expected the original timer failure' }
    $answer = Get-Content -Raw -Encoding UTF8 "$dest/challenge.json" | ConvertFrom-Json
    $only = $answer.synthesis[0]
    $prior = $design.candidates[$option.ranks[0] - 1]
    if ($only.fits -ne 1 -or $only.verified -ne 1 -or $only.candidates[0].source_sha256 -ne $prior.source_sha256) {
        throw 'The new model did not reproduce the selected implementation'
    }
}
```

## Search and evidence boundaries

- Grap expands saved replays and joins all library laws for the same
  method by exact timed input prefix. Conflicting expectations block
  synthesis for that method. Each history starts at time zero with a new
  controller. Inputs use nondecreasing `u64` times in microseconds.
- For up to six distinct events it enumerates one update per event.
  A Boolean can keep, set, clear or toggle. A timestamp can keep, stamp
  or clear. An optional timestamp can also refresh only while present.
  Terminal-only events keep state because their writes are unobserved.
- Each event reads before it writes. Outputs can be constants, flag or
  presence decisions, or one threshold on absolute time or elapsed time,
  with a separate empty result when applicable. Grap infers the output
  values and feasible cutoff interval. It uses the upper endpoint and
  flags a default early result for an unobserved empty branch.
- Counts refer to update policies within these families. They do not prove
  global minimality, unique cutoffs, smaller memory layout or correctness
  on arbitrary histories. The compiler tries one representative per
  fitting family before further policies. It favors fewer writes, then
  conditional refresh over unconditional stamping when tied.
  `--synthesis-limit` bounds builds per method (default 2, range 1–8).
- Only a `library` driver with a plain local event match, a wildcard
  fallback, fully modeled literal arms, private scalar or optional scalar
  fields and derived `Default` is eligible. The parser rejects unsupported
  declarations and calls. Review any patch for source comments, callers,
  side effects and behavior outside the supplied model.
- The runner rechecks all expanded laws, linked tests for active
  requirements and any reproduced failures in separate paired processes.
  A failed build, changed lock, failed assertion, missing test or unstable
  result earns no patch. The optional comparison searches up to 4,096
  sequences of one to three event/delay pairs from the model. Only
  predictions confirmed twice by every compared build become questions.
- In `challenge.json`, inspect `synthesis[].candidates`. Artifact paths are
  relative to `evidence/`. The graph links `VerificationLaw` to
  `StateCandidate` through `synthesized`, then to each `TestDefinition`
  through `checked_by`. A confirmed `RequirementQuestion` links to each
  compared design through `observed_on`, with the output and both logs.
