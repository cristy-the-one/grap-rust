# Find an observation that separates two fixes

Two corrections to the [restart timer](../examples/restart-timer/src/lib.rs)
pass all 81 histories. One forgets the previous pulse on disarm. The other
forgets it on the next arm. The [original model](../examples/restart-timer/rules.json)
allows only `arm` while the timer is off, so every modeled output agrees.

**May the caller sample a disarmed timer?** At one of the tested times the
two corrections disagree. If that call is forbidden, the difference can
remain an implementation detail. If it is allowed, the requirement owner
can specify the expected result.

## Run the comparison

[Build the Python extension](instrumentation.md#build-the-python-extension)
from this checkout. From the repository root in PowerShell, use fresh
output directories.

```powershell
$timer = 'examples/restart-timer'
$links = "$timer/links.json"
$out = 'target/timer-questions'
python scripts/challenge.py $timer --profile $links --laws "$timer/rules.json" --out "$out-plan" --distinguish
if ($LASTEXITCODE) { throw 'Preview failed' }
python scripts/challenge.py $timer --profile $links --laws "$timer/rules.json" --out $out --distinguish --run
if ($LASTEXITCODE -ne 1) { throw 'Expected the original timer failure' }
Start-Process "$out/review.html"
```

`--distinguish` includes [state diagnosis](diagnosis.md). The preview
does not invoke Cargo. Adding `--run` explicitly asks Grap to try inputs
outside the declared transitions. Use only trusted local code that can accept
exploratory calls. Temporary Cargo builds and tests run with your permissions.
Use `--diagnose` alone to stay inside the supplied models.

The timer command exits **1** because the original implementation still
fails. Additional experiments leave the original verdict, patches, ranking
and input files unchanged.

## The missing observation

The first three events are `arm` at 1 µs, `pulse` at 2 µs and `disarm` at
4 µs. Both controllers returned quiet each time. After step 3 the first
controller holds `pulse = None` and the second holds `pulse = Some(2)`.
Grap tried nine continuations. The following three bracket the disagreement.
Each row starts with a fresh replay of those same three events.

| Sample time | Delay after disarm | Reset on disarm | Reset on arm |
| ---: | ---: | --- | --- |
| 100 µs | 96 µs | quiet | quiet |
| **101 µs** | **97 µs** | **warning** | **quiet** |
| 102 µs | 98 µs | warning | warning |

At 101 µs the arm timestamp is 100 µs old and the pulse is 99 µs old.
Grap found this time by adding the model's sample delays to earlier
event times. Both `1 + 100` and `2 + 99` point to 101 µs. No threshold
or timer-specific event name is built into the search.

The report asks whether sampling is permitted 97 µs after this disarm
and what it should return. The two observed answers are hypotheses.
A third output, a rejected call or a requirement that permits either
behavior may be appropriate.

Use [`--generalize`](generalize.md) to check whether the same answer holds
on other visits to this state and at neighboring delays. The original model
and these one-history alternatives stay available independently.

## Try both answers

Each alternative is a separate laws file. It keeps the original 81 cases
and adds a single four-event history with the proposed final expectation.
Unique states along this history prevent it from adding a general transition
from every visit to `off`. Run both against the unchanged example.

```powershell
$report = Get-Content -Raw -Encoding UTF8 "$out/challenge.json" | ConvertFrom-Json
$question = $report.laws.silence.diagnosis.comparison.questions[0]
foreach ($option in $question.alternatives) {
    $laws = "$out/evidence/$($option.law)"
    if ((Get-FileHash $laws).Hash -ne $option.sha256) { throw 'Hypothesis changed' }
    $dest = "$out-if-$($option.value)"
    python scripts/challenge.py $timer --profile $links --laws $laws --out $dest --diagnose --run
    if ($LASTEXITCODE -ne 1) { throw 'Expected the original timer failure' }
    $run = Get-Content -Raw -Encoding UTF8 "$dest/challenge.json" | ConvertFrom-Json
    $survivors = $run.laws.silence.diagnosis.candidates | Where-Object state -eq 'verified'
    $option.label
    $survivors | Select-Object event, field, initial, line
}
```

With `quiet` at 101 µs, only clearing the pulse on arm passes all 82 cases.
With `warning`, only clearing it on disarm passes. Neither result assigns
a policy to other sample times. Review the intended behavior before adopting
any expectation. Re-running with `--diagnose` keeps the comparison inside
the respective hypothetical model.

## Search and evidence

- Grap compares the confirmed internal traces of verified candidates on
  the focused history. It looks for steps where at least one captured field
  differs and all public outputs agree.
- At each such step it tries one extra event. It uses the law's existing
  event and delay pairs, measuring each delay from an earlier event in the
  prefix. It skips terminal states, excess depth, clock overflow, times in
  the past, declared transitions and exact inputs covered by another supplied
  library law on the same method.
- Direct readers of differing fields go first. Shorter prefixes, more clock
  origins, earlier times and event names break ties. `--probe-limit` accepts
  1 through 128 inputs per failing law, default 32. `--diagnosis-limit`
  separately bounds the number of reset candidates.
- Each verified correction gets one extra uninstrumented build. Grap checks
  the implementation hash and Cargo lockfile, then runs each input twice
  in separate test processes. The legal prefix has assertions. The last
  call only records the returned integer. A panic, missing record or
  inconsistent result cannot distinguish candidates.
- Grap selects the question that separates the most remaining candidate
  pairs, breaking ties by shorter prefixes and earlier times. It repeats
  until no further pairs can be separated. This greedy selection can leave
  unresolved pairs. A bounded search cannot prove equivalence.
- Each proposed answer is independent. A saved replay expands back to
  the full model first. When the original suite already reaches 32 laws
  or 512 cases, each alternative contains only the extra history. The
  report labels that case and sets `includes_suite` to false.

In `challenge.json`, inspect `laws.<id>.diagnosis.comparison` for the
observed field differences, generated inputs, timing origins, outputs,
questions, unresolved pairs and evidence hashes. Paths are relative to
`evidence/`. The review links the generated Rust, run reports, paired
logs and alternative laws. In the graph, follow `asks` from a
`RegressionTrace` or replay `Counterexample` to a `RequirementQuestion`.
Each verified `ResetCandidate` links to the question through `predicts`,
with its observed output and the hash of the corresponding hypothesis.
