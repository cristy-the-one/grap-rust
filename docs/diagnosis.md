# Trace a retained value across a restart

The [restart timer](../examples/restart-timer/src/lib.rs) should stay quiet
for the first 99 µs after arming. Its shortest failing history includes a
pulse from an earlier session. Which event should clear that pulse?

## Run the experiment

[Build the Python extension](instrumentation.md#build-the-python-extension)
from this checkout. Use PowerShell from the repository root and fresh output
directories. The preview locates inspectable fields and event arms. Only
`--run` invokes Cargo. Run trusted projects only. Temporary builds still
execute code with your permissions.

```powershell
$timer = 'examples/restart-timer'
$links = "$timer/links.json"
$rules = "$timer/rules.json"
$out = 'target/timer-diagnosis'
python scripts/challenge.py $timer --profile $links --laws $rules --out "$out-plan" --diagnose
python scripts/challenge.py $timer --profile $links --laws $rules --out $out --diagnose --run
Start-Process "$out/review.html"
```

The second command exits **1** because the original implementation failed.
A verified candidate leaves that verdict and the checkout unchanged. The
[usual exit codes](executable-laws.md#read-the-result) still apply.

## Read the evidence

At 104 µs the timer computes `104 - 2 = 102` using the old pulse. The current
session started at 5 µs, so only `104 - 5 = 99` µs have elapsed. The last
assignment to `pulse` is on line 13. Line 14 does nothing on disarm.
Line 15 uses the retained value in `unwrap_or`.

| Step | Event | Time (µs) | Original `pulse` after event | Reset on disarm | Original output | Corrected output |
| ---: | --- | ---: | --- | --- | --- | --- |
| 1 | arm | 1 | None | None | quiet | quiet |
| 2 | pulse | 2 | Some(2) | Some(2) | quiet | quiet |
| 3 | disarm | 4 | Some(2) | None | quiet | quiet |
| 4 | arm | 5 | Some(2) | None | quiet | quiet |
| 5 | sample | 104 | Some(2) | None | warning | quiet |

The first **observed difference** with the leading candidate is step 3.
The model specifies outputs. It does not prescribe a private field value
while disarmed. Two different changes satisfy all 81 histories.
With [`--distinguish`](distinguish.md), Grap tries an extra observation
while the candidates disagree internally. The result is a question for the
requirement owner, with a runnable suite for each observed answer.

| Rank | Single change | Result |
| ---: | --- | --- |
| 1 | Clear `pulse` on disarm, line 14 | Passes. The old value disappears at step 3. |
| 2 | Clear `pulse` on arm, line 12 | Passes. The old value disappears at step 4. |
| 3 | Clear `pulse` before sampling, line 15 | Fixes the replay but fails case 4. It discards a current pulse at 8 µs and warns at 107 µs. |
| 4 | Reset `armed` before sampling, line 15 | Repeats the original failure. The stored pulse still takes precedence. |

## Check a patch on an independent copy

The patches use paths relative to the analyzed Cargo package. Inspect one
in the review, then try it on a copy. The example below selects the first
ranked patch by its recorded path. Experiment directory numbers reflect
execution order and can differ from the final ranking.

```powershell
$fixed = 'target/timer-diagnosis-fixed'
if (Test-Path -LiteralPath $fixed) { throw 'Choose a new directory' }
$report = Get-Content -Raw -Encoding UTF8 "$out/challenge.json" | ConvertFrom-Json
$best = $report.laws.silence.diagnosis.candidates[0]
if ($best.state -ne 'verified') { throw 'No verified change' }
$patch = "$out/evidence/$($best.patch)"
if ((Get-FileHash $patch).Hash -ne $best.patch_sha256) { throw 'Patch changed' }
Copy-Item -LiteralPath $timer -Destination $fixed -Recurse
git apply --check --directory=$fixed $patch
if ($LASTEXITCODE) { throw 'Patch does not match this copy' }
git apply --directory=$fixed $patch
if ($LASTEXITCODE) { throw 'Patch failed' }
python scripts/challenge.py $fixed --profile $links --laws "$out/regression/laws.json" --out "$out-replay" --run
python scripts/challenge.py $fixed --profile $links --laws $rules --out "$out-measured" --run --mutate 'src/lib.rs::Timer::step'
```

The focused replay and full challenge should both exit 0. The full model
also detects five independent mutations in the corrected controller.
Source hashes cover the original bytes. Git can convert line endings on
application, so compare the code and rerun the tests on the actual copy
if its hash differs.

## What counts as a verified reset

1. Grap starts from the [confirmed failure](state-machines.md) or an explicit
   replay. When reduction found passing attempts, it picks one with the
   longest shared suffix of events and delays, then the closest length.
2. In a separate build, probes capture field values on entry to the selected
   event arm and on return from the method. Two executions must agree at
   every step and reproduce the original failure. The passing control must
   still pass. Lost observations, reordered events and changes between calls
   invalidate this comparison.
3. For each field referenced in the failing arm and still different from its
   initial value, Grap finds its last observed change. It tries restoring the
   initial value on later event arms without a direct assignment to that
   field. One edit affects every execution of that arm. The search favors
   empty arms, then earlier events and longer retention. `--diagnosis-limit`
   bounds the number of edits per failing law from 1 to 32, default 8.
4. Each edit gets a fresh **uninstrumented** build. The focused test,
   passing contrast if available, all generated laws and earlier tests
   linked to active requirements must pass twice. A saved replay expands
   back to the full model for this check. Only laws and requirements
   supplied to this invocation participate.
5. Grap traces the successful change twice in another build. The first
   state difference must occur at the proposed event and restore exactly
   the chosen field. Only then does Grap write `verified.patch`. A build
   failure, timeout, changed lockfile or inconsistent trace cannot earn
   a patch.

`challenge.json` stores diagnosis under each relevant law. `verified` means
the checks above passed within the supplied finite models. `replay_only`
records a repeatable conflicting assertion. `ineffective` repeats the same
failure. `incomplete` marks missing or inconsistent evidence. An unsupported
driver or method leaves the ordinary challenge available. The optional
diagnosis can be incomplete even when the original failure is confirmed.

Paths inside a diagnosis are relative to `evidence/`. Each build report
records input hashes, executable hashes and links to the two logs per test.
The graph connects a `RegressionTrace` (or the explicit replay's
`Counterexample`) through `tested_reset` to ranked `ResetCandidate` nodes.
Follow `last_change` and `referenced_at_failure` to `SourceStatement` nodes.

## Supported scope

Use the `library` driver with a plain `&mut self` method, a named struct
in the same module file and one top-level `match` on the event parameter.
Each modeled event needs a literal string arm. Guards and alternative
patterns are unsupported. Grap observes up to 16 directly referenced
Boolean, integer (up to 64 bits or pointer-sized) or `Option` fields.
The probes use `std`. Opt in only when saving these field values,
source excerpts and test logs is appropriate.

Source references are syntactic. The snapshots show what changed across
an event, without proving which nested expressions executed. Indirect
effects, custom adapters, hidden state and multiple interacting defects may
need a different experiment. Passing a finite model cannot establish a
unique correction or guarantee behavior on unmodeled histories.
