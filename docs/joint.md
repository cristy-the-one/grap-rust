# Infer controller structure and timing together

Arm at 1 µs, disarm at 3 µs, then sample at 45 µs. Should the timer warn?

Three possible controllers remain at this point in the example. All
three start the clock on arm. Only #8 clears it on disarm. The other
two still see 44 µs of elapsed time. One answer can decide both what
to remember and how long to wait.

| Source design | Possible cutoffs before | If quiet (0) | If warning (1) |
| --- | ---: | ---: | ---: |
| #4, refresh only while active | 11–55 µs | 45–55 µs | 11–44 µs |
| #6, every pulse starts the clock | 11–55 µs | 45–55 µs | 11–44 µs |
| #8, clear on disarm | 11–55 µs | 11–55 µs | Eliminated |
| **Programs** | **135** | **67** | **68** |

## Start from a saved round

[Build the Python extension](instrumentation.md#build-the-python-extension)
from this checkout. From the repository root in PowerShell, create or
reuse the [sparse timer interview](interview.md). Its first round is
enough. Only run checks on projects you trust. Questions can exercise
events and timings missing from the supplied requirements.

```powershell
$timer = 'examples/restart-timer'
$source = 'target/timer-interview'
$base = @($timer, '--profile', "$timer/links.json", '--laws', "$timer/sparse.json",
          '--session', $source)
python scripts/interview.py @base --run

$out = 'target/timer-joint'
$inputs = $base + @('--round', '1', '--joint', $out)
python scripts/interview.py @inputs
python scripts/interview.py @inputs --interactive --run
```

The preview on a fresh output directory computes the first question
without running Cargo or writing a round. The interactive command checks
the predictions on Rust. Enter an integer or `exclude`, optionally
followed by `|` and a reason. A blank line pauses the session. Repeat
the interactive command to resume.

Add [`--recover`](recovery.md) to the interactive command to search for
new controllers if an answer eliminates every current program. You can
also run `python scripts/interview.py @inputs --recover --run` after
a saved `conflict`. The new search keeps all previous laws and exclusions.
Use [`--expand`](timed.md#expand-a-saved-model-gap) to continue automatically
when the scalar search establishes a `model_gap`.
If the timed search also finds no certified design, this option tries
[conditional updates](guarded.md#recover-after-rejecting-all-output-cutoffs).

Keep the output separate from the source session and Cargo source trees.
Repeat the source settings, including any `--limit`, `--law`, `--depth`
and `--proof-limit`. Pin `--round` if the source might advance. Omitting
it selects the latest round. The source project and interview stay intact.

For one answer at a time, use the following **trial** on a fresh output
directory. The key binds the decision to the exact round you inspected.

```powershell
$r = python scripts/interview.py @inputs --run --json | ConvertFrom-Json
$r.question
Start-Process "$out/$($r.folder)/index.html"
if ($r.number -ne 1 -or $r.question.event -ne 'sample' -or $r.question.us -ne 100) {
    throw 'Expected the first joint timer question'
}
python scripts/interview.py @inputs --run --answer "$($r.key)=0" --why 'Trial only. Quiet before arming.'
```

Each signed 32-bit answer accepts the exact history, including earlier
outputs. `exclude` removes the first missing input and all extensions
of it. For a missing event, that covers every delay after the exact
timed prefix. For a missing delay, only that delay is excluded. Grap
preserves the candidates, inherits earlier exclusions and recomputes
the questions. Excluding startup samples in this example changes the
first question to `arm@0 → sample@55`.

## Try a timer that warns after 37 µs

The first source round contains six certified structures. Design #3
measures from startup on the first arm. The quiet sample at time 11
rules out a cutoff of 11 for that design. It has 89 possible cutoffs
and each other design has 90. The initial count is **539**.

Use these simulated answers from a fresh joint interview. Every question
starts with a new timer. Times are absolute microseconds. All events
before the last sample return zero.

| Question | History | Trial answer | Programs left | Structures left |
| ---: | --- | ---: | ---: | --- |
| 1 | `sample@100` | 0 | 270 | #4, #6, #8 |
| 2 | `arm@1 → sample@56` | 1 | 135 | #4, #6, #8 |
| 3 | `arm@1 → disarm@3 → sample@45` | 0 | 67 | #4, #6, #8 |
| 4 | `arm@1 → sample@44` | 1 | 33 | #8 |
| 5 | `arm@1 → sample@27` | 0 | 17 | #8 |
| 6 | `arm@1 → sample@35` | 0 | 9 | #8 |
| 7 | `arm@1 → sample@39` | 1 | 4 | #8 |
| 8 | `arm@1 → sample@37` | 0 | 2 | #8 |
| 9 | `arm@1 → sample@38` | 1 | 1 | #8 |

**Answers 3, 8 and 9 suffice** to isolate this program within the
starting set. Answers 8 and 9 alone leave six programs. Design #3 can
warn 38 µs after startup, while the other five can warn 37 µs after
arming. All six agree on every two-event history that arms at 1 µs
and then samples. Answer 3 breaks the tie. At time 45, #3 and #7 see
42 µs since disarm. Designs #4, #5 and #6 see 44 µs since arm. All
five warn. Only #8 stays quiet.

Grap checks the same Rust source twice with the full 90 cases and twice
with the compact 84. Keep the full record for future searches that admit
other structures.

Round 10 contains the result. Recheck both certificates without Cargo.

```powershell
$final = "$out/round-010"
$compact = "$final/check/basis"
python scripts/check_certificate.py $timer --profile "$timer/links.json" --laws "$final/laws.json" --certificate "$final/check/evidence/design-1/certificate.json"
python scripts/check_certificate.py $timer --profile "$timer/links.json" --laws "$compact/laws.json" --certificate "$compact/evidence/design-1/certificate.json"
```

## What the counts establish

- **Population.** Grap fixes the source structures and counts each
  distinct structure once. Each program combines a structure with one
  choice of every cutoff. Each range runs from the [earliest compatible
  cutoff](induction.md#how-grap-challenges-a-rule) to the certified
  value, inclusive. State updates are independent of these comparisons,
  so widths multiply within a structure. Wider ranges contribute more
  programs. Counts carry no probability assumptions.
  A [guard threshold](guarded.md) can change later state and therefore
  belongs to the structure. Only response cutoffs vary within a structure.
- **Next question.** Grap minimizes the largest group that can survive
  any predicted output. It considers event sequences up to `--depth`
  (default four), including new orderings, with nondecreasing unsigned
  64-bit timestamps. All programs must agree until the final event.
  For an age `a` inside a range `lo ≤ a < hi`, the comparison succeeds
  for `a - lo + 1` cutoffs and fails for `hi - a`. The search tracks
  different clock references together and combines counts by output
  value. It uses integer clock bounds, so it can also split very large
  intervals without enumerating every microsecond.
- **Whole interview.** The model follows every predicted numeric answer,
  then replays each concrete program through the tree. In this example
  485 programs take nine answers and 54 take ten. Nine binary answers
  can distinguish at most 512 programs, so ten is optimal in the worst
  case. Grap claims optimality only when the tree depth meets a
  lower bound. [Multiple timing regions](timed.md) can provide a stronger
  bound from independent cutoff intervals. This assumes no new exclusions,
  sufficient suite capacity and successful checks.
- **Rust evidence.** Each measured round rechecks the earliest and
  latest assignments of each surviving structure against all applicable
  library models, runs the suite and linked checks twice, and compares
  repeated measurements with the proposed split. Intermediate counts
  come from the model. Linked tests can constrain the implementation
  further. The original implementation has a separate observation and
  no vote in the decision.

To repeat the independent checks on the six timer structures, run
`python -m pytest mcp-server/tests/test_joint_timer.py -q`. One test
computes all reachable split sizes at all 538 questions. A second
compiles all 539 Rust timers together, checks the 81 starting cases
on each, and identifies each timer twice using its observed answers.

## Inspect a round

Open `index.html` for choices, remaining cutoffs, decisions and logs.
`round.json` records the source ranks separately from the local build
ranks. `check/evidence/graph` connects the source controllers to the
questions, answers and endpoint certificates. The transcript checks
its input and evidence hashes on resume and replays the calculations.

When available, `check/policy.json` is an array starting at node zero.
Follow `branches` by output string to a child index. Leaves contain the
remaining structures and ranges. `policy.state` is `complete` when every
leaf identifies one program. A `partial` tree leaves some indistinguishable
or runs out of answer slots. A `limited` result omits the tree. Only a
complete tree supplies a worst-case answer count.

| Round state | Meaning |
| --- | --- |
| `asking` | A question is ready. A preview has no new Rust observations. |
| `resolved` | One program remains in this population. |
| `unresolved` | No permitted first disagreement within the depth separates the remaining programs. |
| `conflict` | The supplied output eliminates this population. Use [recovery](recovery.md) to search beyond it. |
| `model_gap` | The tables agree, but the controller grammar cannot fit the observed histories. |
| `contradiction` | Two tables require different outputs for the same timed input. |
| `no_design` | The recovery search certified no implementation within its limits. |
| `capacity` | Another answer would exceed 32 laws or 512 cases. |

A question has a budget of 50,000 clock regions. Exhaustion, a failed
proof or an unconfirmed prediction prevents publication of a new round.
The CLI returns 2 on errors or incomplete searches. Check the recorded
state separately. Tree construction covers up to 2,048 scalar programs
or 4,096 timed programs and 200,000 regions. A smaller verified suite
under `check/basis` uses the same program limits and at most 16 numeric
answers. Grap computes a minimum set of recorded histories that rejects
every alternative.

Use [a deadline interview](deadlines.md) to hold a particular design
fixed and vary delays on declared prefixes. Use the [original
interview](interview.md) to synthesize new designs as the laws change.
