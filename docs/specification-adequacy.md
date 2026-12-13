# Find unanswered questions in a timed requirement

A timer passes all 81 tests. Six different controllers even have
[checked certificates](controller-proofs.md) for every history the table
allows. One warns at 99 µs after arming. The other five stay quiet.
Which behavior should the requirement permit?

`--adequacy` finds this disagreement using the
[sparse table](../examples/restart-timer/sparse.json) alone. It requires
no reference implementation, held-out rule, or list of delays to try.
The original Rust build gets a separate column for comparison.

For one question at a time, use the [requirements interview](interview.md).
Each answer starts a new search and can change which question comes next.

## Run the experiment

[Build the Python extension](instrumentation.md#build-the-python-extension)
from this checkout. From the repository root in PowerShell, use a fresh
output directory. Remove `--run` for a preview without Cargo. Only run
trusted projects. The experiment compiles and executes Rust, including
calls outside the declared event sequences.

```powershell
$timer = 'examples/restart-timer'
$links = "$timer/links.json"
$rules = "$timer/sparse.json"
$out = 'target/timer-adequacy-demo'
python scripts/challenge.py $timer --profile $links --laws $rules --out $out --adequacy --run
if ($LASTEXITCODE) { throw 'Expected the original sparse suite to pass' }
$report = Get-Content -Raw -Encoding UTF8 "$out/challenge.json" | ConvertFrom-Json
$review = $report.synthesis[0].adequacy
if ($review.state -ne 'confirmed') { throw "Comparison was $($review.state)" }
Start-Process "$out/review.html"
```

Open **Specification adequacy**. Every row starts with a fresh timer.
Times following `@` are absolute microseconds. The delay is measured
from the preceding event, or zero at startup. The table shows the last
output. Zero means quiet and one means warning.

| Input | Final delay | Original | #3 | #4 | #5 | #6 | #7 | #8 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `arm@1 → sample@100` | 99 | 0 | 1 | 0 | 0 | 0 | 0 | 0 |
| `sample@100` | 100 | 1 | 1 | 0 | 1 | 0 | 1 | 0 |
| `arm@1 → disarm@3 → sample@101` | 98 | 1 | 0 | 1 | 1 | 1 | 0 | 0 |
| `pulse@1 → sample@101` | 100 | 1 | 1 | 0 | 1 | 1 | 1 | 0 |

Designs #1 and #2 failed on longer **declared** histories during proof.
All six remaining designs passed the tests and the independent certificate
check. Their columns are distinct. Four questions separate all 15 pairs.
No three questions can do so within this search. The original matches
#5 on these four observations alone.

The depth matters. With `--adequacy-depth 1` the search separates nine
pairs. At depth two it separates 14. Allowing a third event makes it
possible to arm, disarm and then sample. That resolves the last pair.

Expand the first question. The sparse table covers samples after 10,
100 and 101 µs. Design #3 remembers a disarm or a pulse and ignores the
arm. At time 100 it sees an age of 100. A controller that remembers the
arm sees an age of 99. Holding the arm at time 1, exactly one integer
delay separates these outputs. The [fuller table](../examples/restart-timer/rules.json)
independently requires quiet there.

The other questions concern which events are permitted. For example,
may a pulse before the first arm start the timer? A reviewer can decide
that a sequence is forbidden or requires a different output entirely.
Candidate counts do not determine the intended behavior.

## Try a possible answer without changing the project

Each question links to one laws file per measured answer. Each file
adds only the single sequence, including the agreed earlier outputs.
The combined files below the questions contain one observed answer per
row, grouped by the designs that produced the entire column. They keep
the expanded original suite. If the combined file would exceed 32 laws
or 512 cases, Grap omits it. Individual answers use standalone files
when adding even one case would exceed those limits.

For this experiment only, suppose we require quiet in all four cases.
Select the measured all-zero column by value, so the example does not
depend on the candidate numbering.

```powershell
function Get-QuietHypothesis([string]$Folder) {
    $run = Get-Content -Raw -Encoding UTF8 "$Folder/challenge.json" | ConvertFrom-Json
    $trial = $run.synthesis[0].adequacy
    if ($trial.state -ne 'confirmed') { throw "Comparison was $($trial.state)" }
    $answer = $trial.answers | Where-Object { ($_.values | Where-Object { $_ -ne 0 }).Count -eq 0 }
    if (-not $answer.law) { throw 'No combined quiet hypothesis' }
    Join-Path "$Folder/evidence" $answer.law
}
$four = Get-QuietHypothesis $out
python scripts/challenge.py $timer --profile $links --laws $four --out "$out-four" --adequacy --run
if ($LASTEXITCODE -ne 1) { throw 'Expected three new failures on the original' }
```

The original now fails questions 2, 3 and 4. A fresh search finds three
certified designs and two more questions. Does a sample 100 µs after
disarming warn? Does it matter whether the controller was armed first?
The previous 98 µs delay left both decisions open.

```powershell
$six = Get-QuietHypothesis "$out-four"
python scripts/challenge.py $timer --profile $links --laws $six --out "$out-six" --adequacy --run
if ($LASTEXITCODE -ne 1) { throw 'Expected failures on the original' }
$last = Get-Content -Raw -Encoding UTF8 "$out-six/challenge.json" | ConvertFrom-Json
$design = $last.synthesis[0].candidates | Where-Object { $_.proof.state -eq 'proved' }
$certificate = "$out-six/evidence/$($design.proof.certificate)"
python scripts/check_certificate.py $timer --profile $links --laws $six --certificate $certificate
if ($LASTEXITCODE) { throw 'Certificate check failed' }
```

This leaves one certified design in the search. It stores a timestamp
on arm, refreshes it only while armed and clears it on disarm. The report
says `insufficient`. A single survivor gives no second design to compare.
These six extra cases are hypotheses. The experiment leaves the source
and requirements in the project unchanged.

To try the result against the fuller timer table, use the exact source
bytes from the certificate in a temporary project. A Git patch can
change line endings on checkout. The source hash covers those bytes too.

```powershell
$copy = "$out-copy"
if (Test-Path -LiteralPath $copy) { throw 'Choose a new directory' }
New-Item -ItemType Directory -Path "$copy/src" | Out-Null
Copy-Item -LiteralPath "$timer/Cargo.toml" -Destination $copy
Copy-Item -LiteralPath "$out-six/evidence/$($design.source)" -Destination "$copy/src/lib.rs"
if ((Get-FileHash "$copy/src/lib.rs" -Algorithm SHA256).Hash -ne $design.source_sha256) {
    throw 'The compiled source would differ from the certified file'
}
python scripts/challenge.py $copy --profile $links --laws "$timer/rules.json" --out "$out-full" --run
if ($LASTEXITCODE) { throw 'Expected all 81 cases in the fuller table to pass' }
```

This last run tests the 81 examples from the fuller table. The certificate
above still covers the sparse table plus the six proposed cases.

## What the minimum covers

- `--adequacy` includes `--prove` and synthesis. It raises the default
  build budget from two to eight per method. `--synthesis-limit` can set
  it to 1–8. Refuted candidates consume budget. The comparison rechecks
  each surviving certificate against the original inputs, source and patch.
- The search uses the events from all supplied library state machines
  for the method. `--adequacy-depth` counts **all** events in a question
  including the final observation. The default is four and the range is
  one to five. This is separate from the training depth and the proof
  over arbitrarily many legal transitions.
- For each event word, Grap tracks bounds on differences between event
  times. All nondecreasing integer times from zero through `u64::MAX` are
  possible, including simultaneous events. A timer comparison splits the
  feasible times at the exact cutoff. Earlier clocks can vary too.
  Concrete examples prefer delays from the laws when feasible. The
  reported final delay interval holds the chosen earlier times fixed.
- A question ends at the first event where the designs disagree. Earlier
  outputs must agree across the whole group. The answer concerns the
  final output. Each question starts fresh and is chosen before any
  answers are known. The search has a limit of 50,000 symbolic regions
  per method. Exhaustion yields `incomplete` and no minimum claim.
- Two questions that separate the same pairs have the same value to the
  optimizer. Grap keeps one representative per partition, preferring
  declared prefixes and missing delays. It solves exact set cover over
  distinguishable pairs. In `challenge.json`, `response_classes` lists
  every predicted partition as groups of ranks. Each selected probe
  references a one-based `partition` and lists the pairs it separates.
  Unresolved pairs remain explicit. A deeper search or a different
  population can reveal further distinctions.
- Only the selected examples run on Rust. Grap checks the prefix, observes
  the final output twice per design and requires every prediction to match.
  A mismatch withholds confirmation. The original runs separately. An
  unstable original or failed prefix withholds the original match. Each
  graph path from a law through `outside_model` to a `RequirementQuestion`
  can follow `observed_on` to a candidate and `certified_by` to its proof.
  The original has a separate `observed_original` edge.

The exit code continues to describe the original challenge. Automation
should inspect each `synthesis[].adequacy.state` as well. `confirmed`
means measured disagreements. `no_difference` means no disagreement
within the search. Neither result establishes that the requirements
are complete.
