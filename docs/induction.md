# Which answers can become requirements?

One answer about an unarmed timer says what to expect at startup. Can we
require quiet after **every** disarm? The answer changes as the
[interview](interview.md) progresses.

| Quiet answers so far | What the tested designs support | What breaks a broader rule |
| --- | --- | --- |
| 1 | At startup, a sample at any delay returns quiet. | A timer can warn after disarming. |
| 3 | Whenever the table reaches `off`, sampling after 0–98 µs returns quiet. | Arm at 1 µs, disarm at 3 µs and sample at 102 µs. One design warns. |
| 4 | In `off`, a sample at any delay returns quiet. A pulse after 1 µs followed by a sample at any delay also stays quiet. | A sample 100 µs after arming must warn. The state guard matters. |

These are candidate requirements. The engineer still decides which
histories are permitted and which outputs are required. No run adds a
decision, changes a law in the session or applies a patch.

## Reproduce the experiment

[Build the Python extension](instrumentation.md#build-the-python-extension)
from this checkout. From the repository root in PowerShell, follow the
[quiet path](interview.md#try-the-quiet-path) using the default limits.
For a fresh demonstration, enter `0` four times. These trial answers
also accept the earlier outputs displayed with each question.

```powershell
$timer = 'examples/restart-timer'
$session = 'target/timer-interview'
$inputs = @($timer, '--profile', "$timer/links.json", '--laws', "$timer/sparse.json", '--session', $session)
python scripts/interview.py @inputs --interactive --run
```

Use the same inputs and settings when reopening an existing session.
Choose a **new output directory outside the interview** for each experiment.
Keep both directories outside Cargo's `src`, `tests`, `examples` and
`benches` trees. Grap checks this because the evidence includes Rust files.
Use `--run` only with trusted projects. It runs Cargo and compiled tests
with your permissions on inputs that can extend beyond the supplied laws.

```powershell
python scripts/interview.py @inputs --round 4 --induce target/three-answers --run
python scripts/interview.py @inputs --induce target/four-answers --run
Start-Process target/four-answers/index.html
```

Round 4 contains the answers to questions 1–3. Round 5 contains all four.
Omitting `--round` selects the latest round. Grap checks the session
history, then uses only the laws, exclusions and certified designs from
the selected point in time. Induction needs at least one numeric answer
and a usable set of certified designs.

Omit `--run` for model analysis without building or executing Rust. For
example, inspect the first answer from the same session.

```powershell
python scripts/interview.py @inputs --round 2 --induce target/first-answer --json
```

## Why one surviving timer can still leave the deadline open

The [sparse model](../examples/restart-timer/sparse.json) requires quiet
10 µs after activity and a warning after 100 µs. The four new answers
address other histories. The interview returns a single design with a
100 µs cutoff. Grap tries the earliest compatible cutoff too. The 11 µs
variant passes all 85 cases and the proof checks for all five laws.

| Elapsed time after `arm@1` | 100 µs cutoff | 11 µs cutoff |
| ---: | --- | --- |
| 10 µs | quiet | quiet |
| 11 µs | quiet | warning |
| 99 µs | quiet | warning |
| 100 µs | warning | warning |

The models disagree throughout **11–99 µs**. Grap runs both ends twice.
The review prints absolute event times, so `arm@1 → sample@100` means a
delay of 99 µs. Each **Try this answer** file specifies one exact
history. Which answer would constrain the deadline most?

| Constraints on this timer | Compatible integer cutoffs | Count |
| --- | --- | ---: |
| Four quiet answers | 11–100 µs | 90 |
| Also require quiet at 11 µs after arming | 12–100 µs | 89 |
| Instead require quiet at 99 µs after arming | 100 µs | 1 |

This count holds with the same register, updates and output values.
Only the cutoff varies. The updates never depend on the result, so every
intermediate cutoff agrees wherever the two endpoints agree. The
independent [fuller table](../examples/restart-timer/rules.json) contains
the 99 µs check. It rejects the early timer.

If the deadline is unknown, start a [deadline interview](deadlines.md)
from round five. The first question divides the 90 possible cutoffs
evenly. Either predicted answer leaves 45 possibilities.

## How Grap challenges a rule

1. **Find the last known state.** Follow the chosen table from startup
   to the first missing event or delay. Keep any intervening inputs and
   their required outputs exactly as answered. Leave the state after
   the missing input unspecified. Skip answers that cross a terminal
   state or are already covered.
2. **Challenge the timing.** Recheck each [controller certificate](controller-proofs.md).
   For a threshold with two different outputs, the latest required low
   reading sets a lower bound one microsecond later. Examine every
   reachable clock region of every library law on the method, including
   loops. Ignore absent timestamps. The updates in this grammar are
   independent of the output, so lowering a cutoff preserves required
   high readings. For each design with room to move, lower its adjustable
   cutoffs together and check a fresh certificate.
3. **Try to falsify the response.** Start with every nonterminal state
   of the selected table. Then try the observed state and, if needed,
   startup or the specific incoming transition. For each reachable
   region, compute the delays that would produce a wrong result. The
   complement of their union gives the supported intervals. Keep only
   intervals containing an answer. For a failed hypothesis, reconstruct
   a path to the first wrong output. Grap withholds a scope that would
   overlap an excluded input, even if a narrower interval might be safe.
4. **Try new histories.** Select up to four fresh probes per rule from
   the expanded cases, using boundary delays, neighbors of answers and
   short or long prefixes. Skip histories already specified by any
   applicable table, even beyond its test depth. Independently search
   each design and its earlier variant for a timing disagreement within
   the interview depth. Keep the prefix fixed and try both ends of a
   disagreement interval, stopping before an excluded delay.
5. **Compare Rust.** With `--run`, every design must pass the round suite
   and linked tests twice. The probe tests assert the earlier outputs and
   record the final output twice. Every design must agree on each fresh
   rule probe. The design refuting a hypothesis must reproduce the
   counterexample. Compare the original implementation separately.

The symbolic check covers all legal table prefixes followed by the
specified continuation, with integer delays that fit the remaining
unsigned 64-bit clock. It applies to the exact controller models tested.
Rust observations cover only the executed histories. An alternative
update strategy, extra state or a different grammar could change the
conclusions. A finite suite of examples cannot enforce a universal rule.

## Inspect the evidence

Open `index.html` or read `induction.json`. A `modeled` report has no
new Rust observations. A `measured` report records the requested checks.
Only rules with confirmed fresh examples advance to `review`. A
`no_fresh_case` rule stays a hypothesis. A failed required check produces
`incomplete` and exit code 2. Check individual timing comparisons for
search limits and the original build for inconclusive observations.

- `laws.json` is the round snapshot. The examples under
  `evidence/experiments/cases-N.json` add only the measured histories
  for rule N. The separate `probe-N/if-V.json` files offer individual
  answers for a timing decision. The review flags suite capacity limits.
- Each `evidence/design-N` contains the exact source, patch and proof.
  The proof covers the **round snapshot**. To verify the earlier
  variant from the four-answer example independently, run the command below.
- In `evidence/graph`, follow `derived_from` from an `InducedRule` to
  the hypothesis and `based_on` to the answers. Follow `checked_against`
  to the certificates, or `challenged_by` and `observed_on` to paired
  logs. A refuted hypothesis links to its probe via `counterexample`.

```powershell
$report = 'target/four-answers'
python scripts/check_certificate.py $timer --profile "$timer/links.json" --laws "$report/laws.json" --certificate "$report/evidence/design-9/certificate.json"
```
