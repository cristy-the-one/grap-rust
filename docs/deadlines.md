# Find a deadline with a small number of questions

A [requirements interview](interview.md) can end with one certified
controller even when many timings fit the evidence. In the
[quiet timer experiment](interview.md#try-the-quiet-path), keeping the
last activity timestamp and clearing it on disarm works with **90**
different warning cutoffs, from 11 through 100 µs.

If the state updates are also undecided, start a [joint interview](joint.md)
from an earlier round. It can ask which events should start or clear
the clock while measuring the warning cutoff.

Grap asks what a sample should return **55 µs after arming**. This
means `arm@1 → sample@56` on the absolute clock.

| Required response | Compatible cutoffs | Count |
| --- | --- | ---: |
| Quiet (0) | 56–100 µs | 45 |
| Warning (1) | 11–55 µs | 45 |
| Exclude this timed input | 11–100 µs | 90 |
| Another integer | None for this controller | 0 |

Six binary answers can distinguish at most 64 choices. Seven suffice
here if the engineer chooses between the predicted outputs and the
checks succeed. In an exhaustive simulation, 38 cutoffs took six
answers and 52 took seven.

## Start a separate interview

[Build the Python extension](instrumentation.md#build-the-python-extension)
from this checkout. Complete the [quiet path](interview.md#try-the-quiet-path)
first. From the repository root in PowerShell, point `--session` at that
existing interview. Choose a separate directory for the deadline rounds.

```powershell
$timer = 'examples/restart-timer'
$source = 'target/timer-interview'
$out = 'target/timer-deadlines'
$inputs = @($timer, '--profile', "$timer/links.json", '--laws', "$timer/sparse.json",
            '--session', $source, '--round', '5', '--deadlines', $out)
python scripts/interview.py @inputs
python scripts/interview.py @inputs --interactive --run
```

The first command previews the ranges and the predicted question without
executing Cargo or creating the output directory. With a saved round, it
shows that round. The second command runs the checks and asks for answers.
Only use `--run` on trusted projects. The generated Rust invokes the
method on delays outside the supplied tables.

- Keep the original project, profile, laws and search settings. Repeat
  any original `--law`, `--limit`, `--depth` and `--proof-limit` arguments.
- Omit `--round` to use the latest source round. Pin it explicitly if the
  source interview may continue. With several certified designs, use
  `--design N` to select a rank from that source round.
- Enter a signed 32-bit result to accept the exact history, including
  earlier outputs. Enter `exclude` to avoid that timed input and every
  extension of it. Add a reason after `|`. Press Enter on a blank line
  to pause. Reuse the same arguments to resume.
- Keep the output outside the original session and Cargo source trees.
  The source interview, implementation and requirements stay unchanged.

For one answer at a time, read the current question before supplying
its key. In the following example the first answer is a **trial warning**.
Use this on a fresh output directory to follow the 37 µs example.

```powershell
$r = python scripts/interview.py @inputs --run --json | ConvertFrom-Json
$r.question
Start-Process "$out/$($r.folder)/index.html"
if ($r.number -ne 1 -or $r.question.age_us -ne 55) { throw 'Expected the first timer question' }
python scripts/interview.py @inputs --run --answer "$($r.key)=1" --why 'Simulated 37 us threshold'
```

## Recover a 37 µs cutoff

These trial responses exercise both outcomes. Each row uses a fresh
timer armed at 1 µs. The delay is measured from that arm.

| Question | Elapsed µs | Response | Cutoffs left in µs |
| ---: | ---: | --- | --- |
| 1 | 55 | warning (1) | 11–55 |
| 2 | 32 | quiet (0) | 33–55 |
| 3 | 43 | warning (1) | 33–43 |
| 4 | 37 | warning (1) | 33–37 |
| 5 | 34 | quiet (0) | 35–37 |
| 6 | 35 | quiet (0) | 36–37 |
| 7 | 36 | quiet (0) | 37 |

Round 8 has a full suite of 92 cases. A second suite keeps the 85
starting cases, the warning at 37 µs and the quiet sample at 36 µs.
Those two answers pin this cutoff. Grap checks both suites on the same
Rust source. With seven quiet answers the cutoff is 100 µs. The quiet
answer at 99 µs alone suffices because the starting laws already require
a warning at 100 µs.

Keep the full history when considering a different implementation.
Dropping the intermediate answers could change which other controllers
qualify. The compact suite is an optional input for review.

## How Grap selects the question

1. **Fix the design.** Grap rechecks the source proof and keeps the
   state representation, updates and output values. For each threshold,
   the [induction calculation](induction.md#how-grap-challenges-a-rule)
   gives the earliest compatible cutoff. The upper endpoint is the
   cutoff in the certified design. Every intermediate choice agrees on
   the declared histories. Updates are independent of outputs, so the
   number of joint assignments is the product of the interval widths.
2. **Find a usable clock.** Follow declared prefixes of the library
   tables on the selected method. Only vary the final delay of an event
   enabled there. Stay within the interview depth and the unsigned
   64-bit clock. Respect all earlier exclusions. Skip absent timestamps.
   The report distinguishes the absolute time, delay since the previous
   event and age of the stored timestamp. They can all differ.
3. **Minimize the larger group.** At age `a`, the high branch retains
   cutoffs at most `a`. The low branch retains cutoffs greater than
   `a`. These names refer to the two sides of the comparison regardless
   of the numeric outputs. Grap checks the best feasible split on each
   interval without enumerating all integer values. Ties favor a wider
   cutoff range, a shorter history and an earlier observation.
4. **Check whether resolution is possible.** Adjacent cutoffs `a` and
   `a+1` differ only at age `a`. Grap combines observable ages across
   histories. If every adjacent pair can be separated, each subrange
   admits a balanced split too. The worst-case answer count is the sum
   of the ceiling of log base two of each width. It applies while the
   questions stay permitted, the predicted responses hold, enough suite
   slots remain and all verification succeeds.
5. **Confirm on Rust.** Reprove the latest and earliest combinations
   against all applicable library tables, including cycles. Run the
   suite and linked checks twice on each endpoint. Then exercise the
   selected history twice and require both modeled responses. The
   original implementation is an independent observation. Intermediate
   assignments are counted symbolically. Linked tests can place
   additional constraints on implementations.

For example, with depth two an exclusion of `arm@1 → sample@56` leaves
90 possible cutoffs but only 89 distinguishable groups. Cutoffs 55 and
56 µs have the same answers to every remaining question. At depth three
or more, a refreshing pulse can supply another permitted history,
`arm@1 → pulse@2 → sample@57`. This asks about the same age on a
different history. An exclusion is specific to its timed prefix.

## Read and verify a round

Each round includes an offline `index.html`, a sealed `round.json`,
cumulative `laws.json` and evidence under `check`. The graph links the
selected controller via `next_question`, `answered_by` and
`checked_against` to the decisions and proofs. Follow the Rust run
links to inspect observations.

| State | Meaning |
| --- | --- |
| `asking` | Inspect the question, choices and counts. A preview has no new Rust observations. |
| `resolved` | One assignment remains for this structure. |
| `unresolved` | Several assignments remain and no permitted question separates them within this depth. |
| `conflict` | A supplied output rules out this structure. The answer remains in the laws. |
| `capacity` | Another exact history would exceed the 32-law or 512-case limit. |

Use `remaining` for the number of assignments and `response_classes`
for distinguishable groups. `indistinguishable` gives one adjacent pair
per affected event. `worst_case_questions` appears when Grap can
establish the bound with the current permissions and suite capacity.
A failed proof, missing observation or exhausted search budget cannot
publish a new decision round. The CLI reports an error and returns 2.
Check the recorded state separately from the exit code.

After the 37 µs demonstration, verify both certificates without Cargo.

```powershell
$final = "$out/round-008"
$compact = "$final/check/boundaries"
python scripts/check_certificate.py $timer --profile "$timer/links.json" --laws "$final/laws.json" --certificate "$final/check/evidence/design-1/certificate.json"
python scripts/check_certificate.py $timer --profile "$timer/links.json" --laws "$compact/laws.json" --certificate "$compact/evidence/design-1/certificate.json"
```
