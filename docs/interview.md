# Interview an engineer about timed requirements

At startup the timer has never been armed. After 100 µs, a caller asks
for a sample. Should the timer stay quiet, warn, or reject that sequence
as outside the intended use?

The [sparse model](../examples/restart-timer/sparse.json) leaves this
open. Six implementations satisfy the model. Three return zero and three
return one. The next question depends on the engineer's answer.

| First decision | What Grap asks next | Certified designs after rebuilding |
| --- | --- | ---: |
| Require quiet (0) | After a pulse at 1 µs before any arm, what should a sample at 101 µs return? | 6 |
| Require warning (1) | What should a sample at time zero return? | 4 |
| Exclude sampling as the first event | Arm at 1 µs, disarm at 3 µs, then sample at 101 µs. What should the sample return? | 6 |
| Require a different output (−7) | After that same arm and disarm, what should the sample return? | 7 |

The counts come from separate searches with the default limits. In the
first row, three designs were eliminated, three were certified again and
three new designs appeared. In the last row, all six initial designs
were eliminated. The answers in this guide are experiments.

To compare the six starting designs **and** all their compatible cutoff
values, take a [joint interview](joint.md) from round one. It holds the
set of structures fixed as you answer. Continue here if you want Grap
to search for new structures after each answer.

## Start, pause and resume

[Build the Python extension](instrumentation.md#build-the-python-extension)
from this checkout. From the repository root in PowerShell, choose a
session directory outside the Cargo source and test directories.

```powershell
$timer = 'examples/restart-timer'
$session = 'target/timer-interview'
$inputs = @($timer, '--profile', "$timer/links.json", '--laws', "$timer/sparse.json", '--session', $session)
python scripts/interview.py @inputs
python scripts/interview.py @inputs --interactive --run
```

The first command validates the inputs without running Cargo. On a
fresh session, the second builds the first round and asks a question.

The preview also [checks the library tables for disagreements](recovery.md#find-a-contradiction-before-running-cargo).
It follows cycles beyond the test depths. In a saved `no_design` round,
inspect `cause` and `agreement` for the difference between a contradictory
history, a limitation of the controller grammar and a bounded search
that found no passing implementation.
Only use `--run` on trusted projects. Cargo and the compiled tests run
with your permissions, including calls outside the declared sequences.

- Enter a signed 32-bit integer to require that output. Entering a value
  accepts the **exact sequence and all earlier outputs shown**. Use
  `0 | The indicator must stay dark until the first arm` to include a
  reason. Any integer in range is accepted, even one no design returned.
- Enter `exclude` to omit the displayed input and its extensions from
  future questions. Read the scope shown alongside this choice.
- Press Enter on a blank line to pause. Run the same command to resume.
  A completed question is never silently answered again.

Use the same original project, profile, laws and search settings throughout.
If the input has several library state machines, select the starting law
with `--law ID`. The interview targets its method and adds decisions under
that law's requirement. All supplied laws and earlier linked tests still
take part in verification. Saved replay laws are expanded at the start.

## Answer one question at a time

In a fresh session the following command builds the first round. In an
existing session it shows the latest round. Read `question` before
choosing an answer. The key binds the choice to the displayed round.

```powershell
$round = python scripts/interview.py @inputs --run --json | ConvertFrom-Json
$round.question
Start-Process "$session/$($round.folder)/index.html"
```

For example, to require quiet on the first sample in this demonstration,
use the current key. Reusing the same key on a later round fails before
Cargo starts.

```powershell
python scripts/interview.py @inputs --run --answer "$($round.key)=0" --why 'Trial only. Stay quiet before arming.'
$next = python scripts/interview.py @inputs --json | ConvertFrom-Json
$next.changes
$next.question
```

To explore two alternatives, copy the session to a **new** directory
before answering. Pass the copy as `--session` for the other branch. The
session contains everything needed from earlier runs. Keep supplying
the original project, profile and laws.

## What changes after an answer

1. Grap uses the [controller proof](controller-proofs.md) workflow. Only
   implementations that passed the Rust checks twice and have a checked
   certificate for the current model enter the comparison.
2. The [symbolic search](specification-adequacy.md#what-the-minimum-covers)
   considers all first disagreements within the depth bound. The
   interview chooses **one** question across all reachable partitions,
   minimizing the largest group that could give the same answer. Ties
   favor fewer pairs left together, then the usual witness order.
   This optimizes the immediate split. Future designs can change.
3. Grap replays the chosen input on the certified implementations twice.
   The original build runs separately and carries no weight in the
   selection. The review keeps its response in a collapsed section.
4. A numeric answer adds a single-history law to the next round's suite.
   A later sample one microsecond away remains a separate decision.
   Grap reruns inference, counterexample refinement, Rust tests and
   certification. Source SHA-256 values track designs between rounds,
   even when their ranks change. A compatible design missing from the
   next certified set is reported as unconfirmed.
5. An exclusion leaves the laws unchanged. It removes the **first
   missing input** from the interview. If an event has no declared
   delay after that exact timed prefix, all delays of the event there
   are excluded. If just the delay is missing, only that delay is
   excluded. The search also removes extensions of that input. Other
   prefix timings remain eligible. The exclusion records an assumption
   about allowed inputs and creates no proof that Rust enforces it.

### Try the quiet path

With the default limits, answering `0` four times exercises the questions
below. The earlier outputs in these examples are all zero.

| Round | Events at absolute times in µs | Certified designs before answering |
| --- | --- | ---: |
| 1 | `sample@100` | 6 |
| 2 | `pulse@1 → sample@101` | 6 |
| 3 | `arm@1 → disarm@3 → sample@101` | 4 |
| 4 | `arm@1 → disarm@3 → sample@103` | 3 |

Round five has one certified design. It stores a timestamp when armed,
refreshes it on a pulse only while active and clears it on disarm.
The original timer fails the four new cases. Check the surviving
certificate against the exact interview suite.

```powershell
$last = python scripts/interview.py @inputs --json | ConvertFrom-Json
if ($last.state -ne 'single') { throw 'Expected the quiet demonstration path' }
$dir = "$session/$($last.folder)"
$proof = "$dir/check/evidence/$($last.designs[0].certificate)"
python scripts/check_certificate.py $timer --profile "$timer/links.json" --laws "$dir/laws.json" --certificate $proof
```

To see which answers generalize, [challenge the proposed rules](induction.md)
with `python scripts/interview.py @inputs --induce target/timer-rules --run`.
The surviving design warns after 100 µs. A second design can warn 89 µs
earlier and still satisfy every answer.

To determine the cutoff while keeping this design's state updates fixed,
start a [deadline interview](deadlines.md). Use a separate output directory
so the original questions, answers and evidence stay intact.

## Check which decisions still matter

The interview also asks what would happen if you removed each numeric
answer while retaining all the others. It replays every distinct
controller model certified in any round against the added histories.
This includes designs rejected before the later questions existed.
The audit checks the resulting invariants and counterexamples without
claiming a new Rust run. Exclusions have no output oracle and stay
outside this calculation.

On the quiet path, Grap encountered ten distinct implementations.
Dropping answer 2 admits one earlier implementation. Dropping answer 4
admits two. Each of these alternatives satisfies every other answer,
so both decisions are necessary to preserve the distinction. Together
they also rule out all nine alternatives. The smallest set in this
pool is therefore **answers 2 and 4**.

The report makes this minimum claim only when the independently
necessary answers together exclude every rejected design. If several
answers rule out the same alternative, removing them individually can
look harmless while removing them together loses the distinction.
Keep the full decision record. A larger search or a different controller
grammar can reveal further alternatives.

## Read the result

Every round has an offline `index.html`, a cumulative `laws.json`, a
`round.json` decision record and a `check` directory with the full
challenge, proof artifacts, logs and graph. The graph links the starting
law to each `RequirementDecision` via `reviewed_in`. Follow `specified_by`
to a new law, `next_decision` through the history, or `next_question` to
the current observation.

Rounds are published in new numbered directories. On resume, Grap checks
the project and input hashes, verifies the chain of evidence hashes and
reconstructs the cumulative suite from the decisions. These checks detect
accidental changes. Anyone able to rewrite the whole session can also
recompute hashes. The derived graph and the outer HTML page are outside
the evidence hash.

| State | Meaning |
| --- | --- |
| `preview` | Inputs validated. No session built yet. |
| `asking` | A measured disagreement is ready for review. |
| `single` | One certified design in this search. Other implementations may exist. |
| `unresolved` | No permitted disagreement found within the current event depth. |
| `no_design` | The bounded search found no certified design. Check the answers and controller grammar. |
| `capacity` | Adding the decision would exceed the 32-law or 512-case suite limit. |
| `incomplete` | Verification or search evidence is incomplete. Inspect the build review. |

The default `--limit 8` allows eight candidate builds per round.
`--depth 4` bounds question length, and `--proof-limit 4096` bounds
proof states per design. Set the limits on a new session. A `single`
result establishes neither uniqueness nor completeness. No decision
changes the original project, applies a patch or grants approval.

Use `--json` for automation. The interview returns 2 on invalid input or
incomplete evidence and 0 for a recorded outcome, including `no_design`.
Check `state` and `original` separately. The original challenge verdict
remains in `check/challenge.json`.
