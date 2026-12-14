# Verify a synthesized controller beyond the test depth

The [restart timer](../examples/restart-timer/src/lib.rs) needs to
distinguish a recent arm or pulse from a long period of silence. In the
[sparse model](../examples/restart-timer/sparse.json), a sample 10 µs
after activity must be quiet. Samples after 100 or 101 µs must warn.
At depth seven even a design that checks only time since startup passes
all 81 cases. It fails after 30 restarts.

`--prove` includes [state synthesis](synthesis.md). With `--run`, it
requires each candidate to pass the compiled tests twice and satisfy
every modeled transition on every reachable history, including cycles.
The generated controller is checked against the exact table of events,
relative delays and outputs. The original build retains its own verdict.

The same checker accepts [multi-region timing certificates](timed.md)
with a mode bit and two independent optional clocks. Each clock age
saturates at its own largest cutoff. The mode and the presence of each
timestamp remain part of the proof state even when its age cap is zero.

[Guarded updates](guarded.md) introduce v3 certificates. A guard can
raise the age cap even when no response reads that clock. Comparisons
between clocks require their stamp order as well. If the two ages have
both saturated, the older timestamp still matters. The checker follows
the predecessor chain to verify the order using concrete timestamps.

[Hidden controllers](hidden.md) use v4 certificates. Each event resets
the reference time, so the invariant stores only the state number alongside
the law state and arrival time. A second check replays pairs of histories
against the laws to establish a lower bound on the number of states.
The checker reports whether that bound relies on the selected delay bands.

## Reproduce the long failures

[Build the Python extension](instrumentation.md#build-the-python-extension)
from this checkout. Use PowerShell from the repository root and fresh
output directories. Omit `--run` for a preview without Cargo. Only run
trusted code. Cargo builds and tests execute with your permissions.

```powershell
$timer = 'examples/restart-timer'
$links = "$timer/links.json"
$rules = "$timer/sparse.json"
$out = 'target/timer-proof-demo'
python scripts/challenge.py $timer --profile $links --laws $rules --out $out --prove --synthesis-limit 3 --run
if ($LASTEXITCODE) { throw 'Unexpected result on the original sparse suite' }
Start-Process "$out/review.html"
```

Open **State synthesis** and **Beyond the training depth**. Each failure
below was predicted by the model checker, validated against the original
transition table and reproduced twice on the generated Rust.

| Candidate | What the controller remembers | What happened |
| --- | --- | --- |
| 1 | Nothing | After 30 arm/disarm pairs and one arm at 91 µs, event 62 warns at 101 µs. Only 10 µs have elapsed. |
| 2 | The last disarm | After one arm and 90 pulses, event 92 warns at 101 µs. The last pulse was at 91 µs. |
| 3 | The last disarm or pulse | All legal histories satisfy this table. Three reachable regions suffice to check 11 transitions. |

The initial examples fit 40 update policies. Each confirmed counterexample
adds one legal history to the inference inputs and a standalone Rust test
to subsequent builds. The first reduces the count to 24 and the second to
12. Only the third candidate receives a patch in this run. The search
does not claim uniqueness. The ordinary depth and case limits on training
suites still apply. The generated counterexample test can exceed that depth.

## Check the certificate separately

```powershell
$run = Get-Content -Raw -Encoding UTF8 "$out/challenge.json" | ConvertFrom-Json
$winner = $run.synthesis[0].candidates | Where-Object { $_.proof.state -eq 'proved' } | Select-Object -First 1
if (-not $winner) { throw 'No certificate' }
$certificate = "$out/evidence/$($winner.proof.certificate)"
python scripts/check_certificate.py $timer --profile $links --laws $rules --certificate $certificate
if ($LASTEXITCODE) { throw 'Certificate check failed' }
```

The [checker](../scripts/check_certificate.py) needs the original project,
profile and laws. Keep `certificate.json`, `implementation.rs` and
`verified.patch` together. It reconstructs the candidate from its
instructions and matches the exact source and patch bytes, the original
Cargo snapshot and the two input hashes. It checks the invariant for
every supplied library state machine on this method, expanding saved
replays. It runs neither Cargo nor the search. Use `--json` for counts by
law. A rejected certificate exits 1.

The proof concerns the controller instructions and their generated Rust
template under ordinary Rust scalar, `Option` and derived `Default`
semantics. The emitter, parser, type resolution and compiler remain
trusted. A certificate gives no guarantee for arbitrary Rust, dependencies,
side effects, unrelated methods, unmodeled input events, unspecified
delays or liveness. Earlier linked tests and other kinds of law retain
their ordinary finite checks. A hash binds bytes and supplies no signature.

## The boundary that changes the answer

Candidate 3 ignores the arm itself. The sparse table always arms 1 µs
after startup or a disarm, so its early sample has age 11 µs at most.
The [original table](../examples/restart-timer/rules.json) asks for quiet
at **99** µs after arming. This is a different obligation.

To discover this boundary using the sparse model alone, compare certified
designs with [specification adequacy](specification-adequacy.md).

Try the sparse patch on a temporary copy and run the original table.

```powershell
$copy = "$out-copy"
if (Test-Path -LiteralPath $copy) { throw 'Choose a new directory' }
$patch = (Resolve-Path "$out/evidence/$($winner.patch)").Path
Copy-Item -LiteralPath $timer -Destination $copy -Recurse
git -C $copy apply --no-index --check $patch
if ($LASTEXITCODE) { throw 'Patch check failed' }
git -C $copy apply --no-index $patch
if ($LASTEXITCODE) { throw 'Patch application failed' }
python scripts/challenge.py $copy --profile $links --laws "$timer/rules.json" --out "$out-boundary" --run
if ($LASTEXITCODE -ne 1) { throw 'Expected a failure at the restored boundary' }
```

The shortest failure is `arm@1 → sample@100`. The timer warns one
microsecond early. Run synthesis against the original table to obtain
certificates scoped to that requirement. The deliberate fault in the
original library still causes the challenge to exit 1.

```powershell
python scripts/challenge.py $timer --profile $links --laws "$timer/rules.json" --out "$out-original" --prove --run
if ($LASTEXITCODE -ne 1) { throw 'Expected the original timer failure' }
```

## Why a finite check covers loops

The inputs are nonnegative integer delays on a nonwrapping `u64`
microsecond clock starting at zero. Every legal finite prefix whose
accumulated time fits is in scope. Even a zero-delay cycle may repeat
arbitrarily often.

1. Combine the current law state with the controller memory. Preserve a
   Boolean or an empty timestamp exactly. For a live timestamp, use its
   age capped at the largest comparison threshold K. All ages at least K
   answer every comparison identically. Adding a nonnegative delay before
   capping gives the same result as capping both before and after the add.
2. Keep absolute time capped at K when a stateless controller reads time
   or a plain timestamp may clear to zero. A cleared timestamp has age
   equal to time since startup. Stamping instead sets age to zero, and
   clearing an optional timestamp makes it empty.
3. [Explore](../mcp-server/grap_mcp/evidence/state_product.py) by earliest
   arrival. Within one region, every later visit has the same outputs and
   successor regions for the same delays, and no more remaining clock
   range. An edge that overflows at the earliest visit is impossible at
   every visit. Check terminal outputs before stopping.
4. Save the earliest arrival and a predecessor edge for every reachable
   nonterminal region. The [invariant checker](../mcp-server/grap_mcp/evidence/state_certificate.py)
   reconstructs concrete timestamp representatives. It requires the
   initial state, validates each predecessor, checks every possible output
   and verifies that every live successor is present with an arrival time
   no later than the new time. Induction then covers every legal prefix.

`--proof-limit` bounds the total live regions per candidate across its laws
(default 4,096, range 1–65,536). Exhaustion without a confirmed failure is
inconclusive. A failed build, unconfirmed replay or incomplete proof earns
no patch. `--synthesis-limit` independently bounds candidate builds. The
challenge exit code describes the original tests. For automation, require
a selected `proof.state` of `proved` and run the certificate checker.

Graph queries can follow `StateCandidate → certified_by →
VerificationCertificate → covers → VerificationLaw`. Refuted candidates
link to a `Counterexample` via `violated_by`. Later candidates link to that
same history via `refined_from`. The report retains the two replay logs
and the generated test for each confirmed failure.
