# Which mechanism changed?

A queue used to defer work after two retries. Now one retry appears
to suffice. Did the retry advance the counter by two, or did the rule
for submission change?

Both edits predict the same outputs for **every sequence from the usual
starting state**. A longer recording from that state cannot settle the
question. If a fixture can independently establish exactly one pending
retry, a single submission distinguishes the edits.

Grap can discover that ambiguity, price the experiments and check the
answers. The diagnosis concerns edits to a behavioral model. A physical
cause still needs independent evidence.

## Reproduce the change

Run the following PowerShell blocks from the repository root with
Python 3.11 or newer. Use fresh output directories. All examples are
synthetic. The commands read files and never operate equipment.

```powershell
$q = 'examples/identification'
$c = 'examples/learning-under-change'
$p = 'examples/explaining-change'
python scripts/investigate.py --identify "$q/queue.json" --budget 84 --supply "$q/queue.csv" --out target/why-original
python scripts/track_changes.py --baseline target/why-original/certificate.json "$c/early.csv" "$c/later.csv" --max-faults 1 --out target/why-timeline
```

The [original table](active-identification.md#find-the-retry-rule)
starts at S0. One retry reaches S1, two reach S2. A submission returns
1 in S2 and 0 elsewhere. Every submission clears the counter.
The [timeline](learning-under-change.md#watch-a-rule-stop-working)
requires a change after run 2 or run 4. Both explanations require one
faulty reading. That spends the entire monitoring allowance, leaving
no spare fault for the new experiments.

## Ask the first question

```powershell
python scripts/investigate.py --explain target/why-timeline --budget 15 --out target/why-first
python scripts/investigate.py --resume target/why-first --supply "$p/probe.csv" --out target/why-tied
python scripts/investigate.py --check target/why-tied
```

These three commands exit 1. The first needs a reading. The next two
produce and verify a valid result with two surviving explanations.
Open `target/why-tied/review.html`.

Grap invents **submit → retry → submit** at 10, 15 and 25 µs from
preparation. Cost is 7 units including preparation. It records each
prediction before reading the [trial](../examples/explaining-change/probe.csv).

| Candidate | Single edit to the original table | Predicted outputs | Fits 0 → 0 → 1? |
| --- | --- | --- | --- |
| H1 | Start in S1 | 0 → 0 → 0 | No |
| H2 | Start in S2 | 1 → 0 → 0 | No |
| H3 | In S1, submit returns 1 | 0 → 0 → 1 | Yes |
| H4 | In S0, retry goes to S2 | 0 → 0 → 1 | Yes |

H3 makes S1 respond like S2. H4 bypasses S1. Both give a 1 on the
first submission after any positive number of retries and a 0 on a
submission with no preceding retries since the last submission or reset.

## Intervene on the state

Only declare a [fixture](../examples/explaining-change/fixtures.json)
when you have a separate, validated way to establish the stated
condition. Issuing a normal retry to reach S1 would assume H4 is false.
The original table's state numbers name observable histories. They do
not establish which internal variables a real implementation uses.

```powershell
python scripts/investigate.py --resume target/why-tied --fixtures "$p/fixtures.json" --out target/why-prepared
python scripts/investigate.py --resume target/why-prepared --supply-as load_one --supply "$p/submit.csv" --out target/why-output
python scripts/investigate.py --check target/why-output
```

The first command waits for a new run. Preparing S1 costs 6 units.
Submitting at 10 µs costs 2. A [reading of 1](../examples/explaining-change/submit.csv)
isolates H3. To try the opposite answer, start from the same pending
request with a [reading of 0](../examples/explaining-change/redirect.csv).

```powershell
python scripts/investigate.py --resume target/why-prepared --supply-as load_one --supply "$p/redirect.csv" --out target/why-destination
python scripts/investigate.py --check target/why-destination
```

This branch isolates H4. Keep these two synthetic outcomes in separate
studies. Each branch costs 15 units.

## Collect your own measurements

- Begin with a saved [change analysis](learning-under-change.md).
  `--explain` verifies it, including any initial learning study. The
  explanation uses the frozen certificate and monitoring runs. A
  separately relearned model supplies no answers.
- Give the operator `instructions.txt` and a copy of `record.csv`.
  Preserve the trial ID, timing and inputs. Fill the output column
  and return the file with `--resume DIR --reply FILE --out NEW_DIR`.
  Trial IDs bind the request to its preparation and frozen predictions.
- For existing independent recordings use `--supply FILE` with
  [CSV or JSON Lines](learn-traces.md#recording-contract). Declare their
  preparation with `--supply-as NAME`. The default is the original
  preparation. The learner consumes matching sequences only and pauses
  before changing preparation. Reusing an old source is invalid.
- `--fixtures FILE` can be supplied at the start or when resuming an
  `equivalent` result. Map each fixture name to a distinct zero-based
  `state` in the original table, a nonnegative integer `cost` for the
  whole preparation and a short `instruction`. Times start at preparation
  completion. Use `--add-budget N` to extend a study stopped for cost.
- `--check DIR` replays the journal and compares text artifacts, including
  any pending worksheet and instructions. With [pygrap installed](instrumentation.md#build-the-python-extension),
  add `--graph` to an export. Follow `survives → predicts` from the study
  to compare each surviving rule with the observed trials. The derived
  graph is outside the byte comparison.

## What the result means

| State | Interpretation |
| --- | --- |
| `stationary_possible` | One deterministic rule can still explain the timeline. Check the state bound and measurement quality. |
| `original_possible` | The original table could already explain the final interval, for example after a temporary change. |
| `waiting` or `budget` | A new trial or additional funds are needed. |
| `isolated` | One edit remains and fresh evidence confirms a difference from the original table. |
| `equivalent` | Multiple edits agree on all future sequences from every available preparation. |
| `no_match` | None of the single edits fit. Consider omitted inputs, multiple changes, a new state or excess faults. |
| `limited` | A work, recording or journal limit prevented completion. |

Only `isolated` exits 0. Other findings exit 1. Invalid inputs and
failed replay exit 2. No diagnosis produces a replacement controller
certificate. Use [active identification](active-identification.md)
to verify a replacement independently.

## How Grap tests explanations

1. **Generate edits.** Consider any other starting state, one changed
   output or one redirected transition in the original table. A changed
   output must explain a first mismatch. A redirected transition must
   occur earlier on at least one failing route. This restricts the search
   without guessing a range for integer outputs.
2. **Fit the timeline.** Compare the final behavior to the original
   table, even when several changes occurred. For each possible last
   change, combine the fewest faults required before it with the
   candidate's mismatching runs afterward. Every new disagreement costs
   one whole acquisition across the same shared allowance. Each
   candidate retains all positions it can still explain.
3. **Prove equivalence.** Repeatedly split states by immediate responses
   and the groups their transitions reach. After this stabilizes, two
   states in the same group agree for every finite continuation. Compare
   the starts for every available preparation.
4. **Design a trial.** Search the surviving controllers together, keeping
   track of which output sequences still agree. Keep the cheapest run
   for each possible split up to 64 inputs. Choose an adaptive strategy
   minimizing worst-case cost to separate the observable behaviors under
   the remaining fault allowances. A smaller budget can still buy a
   partial distinction. Search limits may leave the plan unresolved.
5. **Challenge the result.** At least one fresh correct forecast that
   differs from the original must remain after accounting for possible
   faulty runs. If necessary, request the cheapest contrasting sequence
   again. This confirmation can cost extra. The conclusion assumes the
   final rule remains stable throughout the investigation.
