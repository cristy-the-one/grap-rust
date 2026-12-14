# Infer guarded updates

A timer can acknowledge every feed with `0` and still ignore some feeds.
The next sample reveals whether the timer restarted. A **guard** is a
condition on the state immediately before an event. If the condition
fails, the event returns its response and skips all its writes.

The [example timer](../examples/guarded-timer/src/lib.rs) deliberately
resets on every feed. Select **one** policy file per experiment. The
policies describe different devices with the same four input events.

| Policy | When does a feed count? | Evidence |
| --- | --- | --- |
| [Age](../examples/guarded-timer/age.json) | Enough time has elapsed since arming or the last accepted feed. | 286 histories allow minimum intervals of 4, 5 or 6 µs. |
| [Mode](../examples/guarded-timer/mode.json) | The mode is enabled. A mark toggles it. | 140 histories include arbitrarily repeatable zero-delay mode changes. |
| [Order](../examples/guarded-timer/order.json) | A mark is strictly newer than the current timer stamp. | 70 histories distinguish a later mark from a simultaneous one. |

## Ask about a hidden reset

[Build the Python extension](instrumentation.md#build-the-python-extension).
Run these PowerShell commands in the repository root using fresh output
directories. Only use `--run` on trusted projects.

```powershell
$timer = 'examples/guarded-timer'
$age = @($timer, '--profile', "$timer/links.json", '--laws', "$timer/age.json",
         '--guarded', '--limit', '3', '--session', 'target/guarded-age')
python scripts/interview.py @age --run
$joint = $age + @('--joint', 'target/guarded-questions', '--round', '1')
python scripts/interview.py @joint --interactive --run
```

All three designs expire at 8 µs. The table requires a feed to be
ignored at 3 µs and accepted at 6 µs. Consider the first question,
`arm@1 → feed@5 → sample@9`, with absolute times in microseconds.

| Minimum interval | Feed at age 4 | Clock at the sample | Result |
| ---: | --- | ---: | --- |
| 4 µs | Accepted | 4 µs old | 0, quiet |
| 5 µs | Ignored | 8 µs old | 1, expired |
| 6 µs | Ignored | 8 µs old | 1, expired |

Answer `1` to retain 5 and 6 µs. One more question separates those
two. Each numeric answer accepts the earlier outputs in that question.
Press Enter without an answer to pause. Reuse the same source flags on
resume. In `round.json`, `question.guard_trace` records the predicted
decisions with the mode and both timestamps before and after each
guarded event. Empty clocks are `null`. The output logs are separate
measurements from compiled Rust. The predicted state is internal to
the model.

## Recover after rejecting all output cutoffs

This trial starts with an ordinary [timed search](timed.md). The
[intervals table](../examples/guarded-timer/intervals.json) distinguishes
initializing, quiet, warning and expired responses. It initially allows
four possible warning cutoffs.

```powershell
$timer = 'examples/guarded-timer'
$base = @($timer, '--profile', "$timer/links.json", '--laws', "$timer/intervals.json",
          '--timed', '--limit', '3', '--depth', '3', '--session', 'target/guarded-base')
python scripts/interview.py @base --run
$branch = $base + @('--joint', 'target/guarded-recovery', '--round', '1')
python scripts/interview.py @branch --interactive --expand --run
```

For a simulated device with a 5 µs minimum feed interval, check the
question before entering each answer.

| Round | Input history | Trial answer | Effect |
| ---: | --- | --- | --- |
| 1 | `feed@3 → sample@8` | `exclude` | Reject a feed before arming. |
| 2 | `arm@1 → feed@4 → sample@9` | `1` | The timer expires despite the early feed. All four programs fail. |
| 5 | `arm@1 → feed@5 → sample@5` | `0` | A feed at age 4 leaves the timer quiet. |
| 6 | `arm@1 → feed@6 → sample@6` | `-2` | A feed at age 5 starts a fresh interval. |

Round 3 records the rejection. Round 4 searches for new unconditional
updates and finds no design. Round 5 keeps the accepted history and
exclusion and tries conditional updates. Round 7 identifies a 5 µs
guard. The architecture changes while the evidence stays fixed across
the two searches. A contradiction between tables stops expansion.

Use the saved laws to check the selected implementation without Cargo.

```powershell
$final = 'target/guarded-recovery/round-007'
python scripts/check_certificate.py $timer --profile "$timer/links.json" --laws "$final/laws.json" --certificate "$final/check/evidence/design-1/certificate.json"
```

## Inspect a clock-order guard

```powershell
$timer = 'examples/guarded-timer'
python scripts/challenge.py $timer --profile "$timer/links.json" --laws "$timer/order.json" --guarded --synthesis-limit 2 --adequacy --out target/guarded-order --run
```

Open `target/guarded-order/review.html`. The original fails, so the
challenge exits 1. Both proposed designs pass. No permitted difference
was found within four events. This leaves their equivalence open.
Replace `order.json` with `mode.json` and use a new output directory to
see a case where an out-of-model question separates two designs.

## Scope of the checks

- The [fitter](../mcp-server/grap_mcp/evidence/guarded_fit.py) searches
  for one guarded event and at most four register writes across the
  event table. It tests a mode, a live clock age below or at least an
  integer threshold, or one stamp strictly later than or at least as
  recent as the other. Missing timestamps fail clock comparisons.
  The event reads its response before updating. An enabled guard
  applies the event's entire update, including any mode change.
- A threshold can change later clock ages. Grap replays prefixes when
  crossing an observed comparison boundary. The training range records
  which thresholds preserve this execution. Small finite ranges yield
  individual candidates. For a finite range wider than the build limit
  Grap samples its endpoints, and for a range with no observed upper
  bound it tries the lowest value. Only compiled, separately certified
  guard constants enter the joint population. Output cutoffs can still
  vary independently within their certified gaps.
- Search limits are six events, 40,000 policy trials and two million
  prefix visits per fit. The fitter prioritizes fewer writes and simpler
  responses. It keeps a bounded shortlist and requires both guard
  outcomes in the examples. Failure to find a candidate cannot establish
  a contradiction. Direct `--guarded` selects this search. The joint
  `--expand` flow tries it after a timed recovery returns `no_design`.
  If this stage also returns `no_design`, the next search tries
  [paired timed transitions](composed.md) with an observable mode.
- Guarded [certificates](controller-proofs.md) use
  `grap-controller-proof-v3`. Clock ages saturate at the largest read
  or guard threshold. For order comparisons, the proof also retains
  the order of the two stamps and distinguishes zero age from positive
  age. The checker reconstructs exact stamps from predecessor paths.
  Both earlier certificate formats remain readable.
- The [question search](joint.md) splits time intervals at hidden writes,
  even when all outputs agree. Equal timestamps remain possible for
  successive events. The Rust oracle test exercises all ten guard variants
  on every four-event sequence over four inputs and delays of 0, 1, 3
  or 4 µs, starting both at zero and near the unsigned clock limit.

```powershell
python -m pytest mcp-server/tests/test_guarded.py mcp-server/tests/test_guarded_rust.py -q
```
