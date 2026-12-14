# Recover when every controller fails an answer

The [joint interview](joint.md) starts with a finite set of controller
structures and cutoff ranges. An engineer can require a value outside
all the predictions. Grap records that answer as a new law. With
`--recover` it searches for controllers again using the complete suite.

The same trial value, `-7`, illustrates two different outcomes on the
[sparse timer](../examples/restart-timer/sparse.json). Times after `@`
are absolute microseconds. Each question starts with a fresh timer.

| Trial | Outcome |
| --- | --- |
| Require `-7` on `sample@100` before any arm | All 539 current programs drop out. Seven new certified structures support 630 timing combinations. |
| Require `0` on `sample@100`, then `-7` on `arm@1 → sample@56` | The tables agree. Three histories rule out the current controller grammar. |
| Load the [two cyclic tables](../examples/restart-timer/contradiction.json) | Two laws demand different results on the sixth event of the same history. |

## Run a recovery

[Build the Python extension](instrumentation.md#build-the-python-extension)
from this checkout. Only use `--run` on trusted projects. From the
repository root in PowerShell, create or reuse the source interview.
The example deliberately selects its first round.

```powershell
$timer = 'examples/restart-timer'
$base = @($timer, '--profile', "$timer/links.json", '--laws', "$timer/sparse.json",
          '--session', 'target/timer-interview')
python scripts/interview.py @base --run

$out = 'target/timer-recovery'
$inputs = $base + @('--round', '1', '--joint', $out)
python scripts/interview.py @inputs --interactive --run --recover
```

Enter `-7 | Trial only. Report idle before arming.` at the first
question. Enter a blank line at the next question to pause. Repeat
the interactive command to resume.

If the session already ends in `conflict`, request recovery directly.
The rejected answer stays in its own sealed round. No need to resubmit it.

```powershell
python scripts/interview.py @inputs --recover --run
$r = python scripts/interview.py @inputs --json | ConvertFrom-Json
Start-Process "$out/$($r.folder)/index.html"
$r.recovery
$r.question
```

`--recover` is optional. Without it, the joint interview keeps a fixed
population until it finishes or runs out of candidates. With it, each
unexpected numeric answer can start another search. An `exclude` answer
changes which questions are allowed and leaves the population intact.

## How a third response changes the controller

The first timing question permits quiet (0) or warning (1). When the
engineer requires `-7` before arming, the controller needs to distinguish
a missing timestamp from a live timestamp. Twelve update policies fit
the generated histories. The default limit allows eight candidate builds.

The first candidate ignores pulses. It passes the short cases. A longer
legal history exposes the error.

1. Arm at 1 µs, then send 90 pulses at 1 µs intervals.
2. Sample at 101 µs, just 10 µs after the last pulse.
3. The law requires quiet. The candidate warns because it still measures
   from the original arm.

Grap reproduces the failure twice on Rust and uses that 92-event
history to refine the search. Seven certified controllers remain.
Each admits 90 cutoffs. The new question is `arm@1 → disarm@1 → sample@56`.
The arm and disarm happen in order at the same timestamp.

| Response | Programs left |
| --- | ---: |
| Idle (`-7`) | 180 |
| Quiet (`0`) | 225 |
| Warning (`1`) | 225 |

A model replay identifies all 630 programs in six to nine additional
answers. An independent calculation checks the best achievable split
at all 622 questions. The nine-answer bound applies to this tree. A
different sequence might do better. To repeat the separate test on
compiled Rust, run
`python -m pytest mcp-server/tests/test_joint_timer.py -q`. Ordinary
joint rounds build the timing endpoints of each surviving structure.

For a concrete trial with a 37 µs warning cutoff, enter the following
answers **after** the initial `-7`. Check each timed question before
answering. These are simulated requirements.

| Question round | History | Trial answer |
| ---: | --- | ---: |
| 3 | `arm@1 → disarm@1 → sample@56` | -7 |
| 4 | `arm@1 → sample@56` | 1 |
| 5 | `pulse@1 → sample@1` | -7 |
| 6 | `arm@1 → sample@33` | 0 |
| 7 | `arm@1 → sample@44` | 1 |
| 8 | `arm@1 → sample@38` | 1 |
| 9 | `arm@1 → sample@35` | 0 |
| 10 | `arm@1 → sample@36` | 0 |
| 11 | `arm@1 → sample@37` | 0 |

Round 12 identifies #11. It returns `-7` while idle, refreshes the
timestamp only when active and clears it on disarm. The compact suite
retains the original law, the startup answer and answers 3, 5, 8 and
11. Its minimum claim applies to those four **additional** answers
among the recovered candidates. The full 91 cases and compact 86 cases
are checked separately on the same Rust source. To verify both proofs
without running Cargo, use the saved files.

```powershell
$final = "$out/round-012"
$compact = "$final/check/basis"
python scripts/check_certificate.py $timer --profile "$timer/links.json" --laws "$final/laws.json" --certificate "$final/check/evidence/design-1/certificate.json"
python scripts/check_certificate.py $timer --profile "$timer/links.json" --laws "$compact/laws.json" --certificate "$compact/evidence/design-1/certificate.json"
```

## Explain a missing controller behavior

Use a new `--joint` directory, answer `0` at the first question and
`-7` at the second. Grap isolates three of the 83 cases. Each begins
with `arm@1` returning zero.

| Source | Sample time | Elapsed since arm | Required output |
| --- | ---: | ---: | ---: |
| `silence` case 79 | 11 µs | 10 µs | 0 |
| `question_2` case 1 | 56 µs | 55 µs | -7 |
| `silence` case 80 | 101 µs | 100 µs | 1 |

A single threshold on a live clock gives at most two outputs for this
fixed prefix. The idle response is unavailable while armed. The
other scalar families also fail. Add
[`--expand --run`](timed.md#expand-a-saved-model-gap) to the same joint
interview to keep these three observations and search multiple timing
regions. The two certified structures separate on a pulse before arm.

Grap removes groups of cases and tries fitting again. If
`core.irreducible` is true, removing any one remaining history admits
a fit on the rest. A different subset may be smaller. The reducer
stops after 96 attempts and reports when it has reached that limit.

## Find a contradiction before running Cargo

Use the following preview with a fresh session directory.

```powershell
$timer = 'examples/restart-timer'
$cycle = @($timer, '--profile', "$timer/links.json", '--laws', "$timer/contradiction.json",
           '--law', 'every_two', '--session', 'target/timer-contradiction')
python scripts/interview.py @cycle
$preview = python scripts/interview.py @cycle --json | ConvertFrom-Json
$preview.agreement.witness
```

The tables generate tests to depths two and three. Their first
disagreement requires five arm events one microsecond apart followed
by a sample at 6 µs. `every_two` in state `q1` requires 1. `every_three`
in state `q2` requires 0. No deterministic controller receiving only
those inputs can satisfy both. Add `--run` to save a measured review.

Grap compares every pair of deterministic library tables for the
selected method. From their initial states, it follows matching events
with equal delays. Missing transitions impose no requirement. For
each pair of states it keeps the earliest arrival. Every continuation
that fits the unsigned 64-bit clock after a later visit also fits after
that earlier one. This handles cycles and tied timestamps without a
depth cutoff. A total budget of 65,536 state pairs bounds the check.
Agreement applies to these tables only. Linked tests can impose further
constraints.

## Read the evidence

- `conflict` means the answer rejected the current population. In a valid
  joint interview the actual question occurs outside the declared paths,
  so this alone gives no evidence that the tables disagree.
- A successful recovery has `recovery.state = recovered`. Use the ordinary
  round `state` to check whether there is another question. New structure
  numbers continue beyond the old ones. `recovery.sources` maps each one
  to a candidate, source hash and certificate.
- `contradiction` identifies two incompatible requirements with a shared
  timed history. `model_gap` identifies examples the supported grammar
  cannot fit. `no_design` means the bounded search certified no design.
  In an ordinary interview the round stays `no_design` and `cause` records
  the distinction. An incomplete comparison establishes no agreement.
- `check/search/review.html` contains the rebuilt candidates, failures,
  proofs and logs. `check/evidence` contains the joint checks. Follow
  `triggered` and `recovered` in the graph from the rejected decision
  through the search to the new controllers.
- A failed build, proof or measurement that leaves the evidence incomplete
  stops recovery. The last sealed answer is still available for a retry.
  The source interview, implementation and starting laws stay unchanged.
