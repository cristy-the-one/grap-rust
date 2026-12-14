# Infer multiple deadlines and independent clocks

A feed should reset the silence timer. It must leave the session age
alone. A mode change shortens the silence deadline from 8 to 4 µs, even
if it happens at the same instant as a feed.

The [two-clock example](../examples/dual-clock/rules.json) exercises
this distinction. Five events drive one method. A session can start at
1 or 2 µs. A feed can arrive 4 µs later. The table allows arbitrarily
many mode changes. Every row below starts with a fresh timer. Times
after `@` are absolute microseconds.

| History | Result | Reason |
| --- | ---: | --- |
| `start@1 → feed@5 → session@5` | -1 | The session is 4 µs old. |
| `start@1 → feed@5 → session@6` | 0 | The first phase ends at age 5 µs. |
| `start@1 → feed@5 → session@11` | 1 | The second phase ends at age 10 µs. |
| `start@1 → feed@5 → silence@9` | 0 | Silence has lasted 4 µs in normal mode. |
| `start@1 → feed@5 → toggle@5 → silence@9` | 1 | The same 4 µs reaches the fast deadline. |

## Run the two-clock example

[Build the Python extension](instrumentation.md#build-the-python-extension)
and use PowerShell in the repository root. Only run trusted Cargo projects.
The [original Rust](../examples/dual-clock/src/lib.rs) deliberately
resets session time on a feed and ignores the mode.

```powershell
$timer = 'examples/dual-clock'
$inputs = @($timer, '--profile', "$timer/links.json", '--laws', "$timer/rules.json")
$source = $inputs + @('--timed', '--session', 'target/dual-session')
python scripts/interview.py @source --run
python scripts/interview.py @source --joint target/dual-joint --round 1 --run
```

Open `target/dual-joint/round-001/index.html`. Two generated designs pass
170 histories. The checker closes five reachable states and checks
40 transitions per design, including the zero-delay toggle cycles.
Both agree on every modeled history. What if a feed arrives **before**
start? For `feed@4 → silence@8`, one design returns 0 and the other 1.
Either numeric answer also accepts the earlier feed. Choose `exclude`
if a feed cannot be the first event.

Use `--timed` consistently when reopening the source session. For an
independent search without an interview, use the same inputs with
[challenge](synthesis.md). Omit `--run` for inference alone.

```powershell
python scripts/challenge.py @inputs --timed --out target/dual-build --run
$proof = 'target/dual-build/evidence/synthesis/phases/candidate-1/certificate.json'
python scripts/check_certificate.py @inputs --certificate $proof
```

The challenge exits 1 because the original fails. Inspect the separate
candidate verdicts. The checker regenerates the proposed Rust and patch
and checks the saved invariant without running Cargo. Neither command
edits the example. For a certificate inside an interview, supply that
round's `laws.json`.

## Expand a saved model gap

In a [joint interview](joint.md), `--expand` includes [recovery](recovery.md).
A rejected population first triggers the ordinary search. If the tables
agree but the scalar families cannot fit the histories, Grap records that
`model_gap` and tries a richer grammar in a separate round. It never
repeats the rejected answer or drops an exclusion. A contradiction
stops the search. If timed recovery returns `no_design`, `--expand`
can continue with [guarded updates](guarded.md). Later recoveries keep
the latest grammar.

The following trial starts from the original sparse timer. Use fresh
directories. Enter `0` for `sample@100` and `-7` for `arm@1 → sample@56`.
Press Enter at the next question to pause.

```powershell
$timer = 'examples/restart-timer'
$base = @($timer, '--profile', "$timer/links.json", '--laws', "$timer/sparse.json",
          '--session', 'target/timer-interview')
python scripts/interview.py @base --run
$joint = $base + @('--joint', 'target/timer-expanded', '--round', '1')
python scripts/interview.py @joint --expand --interactive --run
```

If the joint directory already ends at the [three-history gap](recovery.md#explain-a-missing-controller-behavior),
use its original arguments with `--expand --run`. Keep the source settings
unchanged. In particular, leave `--timed` off an existing scalar session.

Round 5 certifies two structures. Six other candidates fail after
32, 47, 33, 33, 63 and 92 events. Each failure ran twice on Rust before
it could refine the search. In both survivors the output can change
from 0 to -7 at 11–55 µs and from -7 to 1 at 56–100 µs. This gives
45 × 45 assignments per structure.

| Next history | Result | Remaining programs |
| --- | ---: | ---: |
| `pulse@1 → sample@56` | -7 | 2,025 with a clock started by the pulse |
| `pulse@1 → sample@56` | 0 | 2,025 that require an arm to enable reporting |

Grap separates all 4,050 programs in 11–13 answers. Each moving boundary
needs six binary answers in the worst case. Every question about a
cutoff in the gated design can be answered identically by the ungated
design with matching cutoffs. One separate question must distinguish
them. Thirteen is therefore optimal for this set of first-disagreement
questions, assuming predicted numeric answers and sufficient suite space.

For a reproducible **simulated** requirement, let arming enable reporting
and let either arm or pulse restart the clock. Use cutoffs 37 and 90 µs.
From round 5, the answers in order are
`0, 0, -7, -7, -7, 1, 1, -7, 0, 0, 0, -7, 1`. Round 18 identifies
structure #10. Only answers 5, 12, 15, 16 and 17 are needed in addition
to the 83 histories already accepted at expansion. The full 96 cases
and the compact 88 cases certify the same generated source. Keep the
full transcript for future structures.

## What the search can establish

- A controller begins in mode 0 with two empty clocks. A response uses
  startup time or the age of one selected clock. Each mode can use a
  different clock, empty value and up to three increasing positive cutoffs.
  Equality selects the later region. A repeated value such as 0, 1, 0
  is allowed. An unobserved empty result defaults to the first live value.
- Each event reads before updating. It can keep, stamp, clear or refresh
  each clock independently. Refresh only writes to a live clock. The
  mode can stay unchanged, toggle, set or clear. In the `--timed`
  search the event determines the update instructions. Use
  [`--guarded`](guarded.md) to enable or skip updates based on age,
  mode or clock order.
- The [fitter](../mcp-server/grap_mcp/evidence/timed_fit.py) groups writers
  with identical observations, then combines complementary clock histories.
  It favors fewer fields, regions and writes. Counts include assignments
  that simplify to the same design. Limits are six events, 512 clock
  histories, 128 mode partitions, two million units of fitting work and
  eight builds by default. A truncated search is flagged. Even without
  truncation, the selected assignments cover a subset of possible designs.
  Failure to certify one leaves the question open.
- [Controller proofs](controller-proofs.md) use a separate age cap per
  clock and for startup. The checker reconstructs concrete timestamps,
  checks predecessors and tests closure under every legal transition.
  Timed certificates use `grap-controller-proof-v2`. Scalar v1 proofs
  remain valid. Coverage ends at unsigned 64-bit time overflow.
- Each cutoff moves only over the preceding gap in certified ages.
  The gaps stay disjoint, so at most one cutoff in the selected branch
  can change the answer at a fixed age. The [joint search](joint.md)
  counts combinations exactly within these intervals. In JSON, the key
  `silence.1.1` denotes the first cutoff of mode 1. A shared response
  uses branch 0. Use `--joint` for these models. The single-cutoff
  `--deadlines` and `--induce` workflows remain scalar.
- A normal interview verifies the endpoints and models the interior.
  The [population test](../mcp-server/tests/test_joint_timer.py) also
  checks all 4,050 invariants against each table, compiles every program
  and identifies it twice using its Rust outputs. Run it with
  `python -m pytest mcp-server/tests/test_joint_timer.py -k multi_region -q`.
