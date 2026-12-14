# Discover hidden controller states

If you have timestamped measurements and no state-machine specification,
[start with recordings](learn-traces.md). That workflow learns the same
kind of controller and checks its predictions on separate runs.

If the same timed inputs from reset produce different answers, try
[discovering hidden variables](hidden-variables.md). It checks what you
could measure before one response and how many distinct startup conditions
would be needed to replay conflicting runs.

The [link watcher](../examples/link-watcher/src/lib.rs) emits a notification
when a link is lost or restored. There is no status query. How much does it
have to remember when two successive calls both return zero?

| History from startup | Last output | Output on one more missed frame |
| --- | ---: | ---: |
| One miss | 0 | 0 |
| Two misses | 0 | 1 |

Every miss here follows the previous input or startup by 1 µs. A
deterministic controller in the same state on both rows would have to
give the same answer to the next miss. These histories must therefore
reach different states. Some distinctions take a longer continuation.
Startup and one miss both stay quiet on the next miss. Two further
misses distinguish them.

## Learn the watcher

[Build the Python extension](instrumentation.md#build-the-python-extension)
from this checkout. Run these PowerShell commands in the repository root
with fresh output directories. Use `--run` only on a trusted Rust project.

```powershell
$device = 'examples/link-watcher'
$source = @($device, '--profile', "$device/links.json", '--laws', "$device/rules.json",
            '--hidden', '--law', 'link', '--depth', '5', '--session', 'target/watcher-source')
python scripts/interview.py @source --run
```

The baseline deliberately reports every miss as a fresh loss. Grap
leaves it in place. Open `target/watcher-source/round-001/check/review.html`
and find **Inferred controllers**. Expand **Which histories require
different states?** to see all ten pairs with their continuations.

The [two laws](../examples/link-watcher/rules.json) generate 150 histories
with 292 distinct nonempty prefixes. The learner receives the events,
timestamps and required outputs. The original state names and transition
targets stay with the law generator and checker. The cyclic `link` law
supplies 146 histories. Four short `burst` histories exercise fast good
frames after zero, one, two or three misses. Together they remove the
four assumed cells left by `link` alone.

Three five-state programs pass the Rust suites and the independent
certificate check. Each cell below gives the **output → next state**.
Start in S0. State descriptions are interpretations of the behavior.

| State | `miss` | `good` after less than T | `good` after at least T |
| --- | --- | --- | --- |
| S0 · online | 0 → S1 | 0 → S0 | 0 → S0 |
| S1 · one miss | 0 → S2 | 0 → S0 | 0 → S0 |
| S2 · two misses | 1 → S3 | 0 → S0 | 0 → S0 |
| S3 · offline | 0 → S3 | 0 → S4 | 0 → S4 |
| S4 · checking recovery | 0 → S3 | 0 → S4 | −1 → S0 |

The gap is measured from the preceding input, or from time zero for
the first input. In S4, a good frame after 1 µs is quiet. After 4 µs it
reports recovery. The possible integer thresholds in these programs
are 2, 3 and 4 µs. A good frame below the threshold starts a new gap.

## Resolve the recovery threshold

```powershell
$joint = $source + @('--joint', 'target/watcher-decisions', '--round', '1')
python scripts/interview.py @joint --interactive --run
```

Both questions start from a fresh watcher. Send `miss` at 1, 2 and 3 µs
and `good` at 4 µs. The responses are 0, 0, 1, 0. Open
`target/watcher-decisions/round-001/index.html` to compare the inferred
path S0 → S1 → S2 → S3 → S4 with the measured Rust responses.

For a **simulated 3 µs threshold**, check the question and enter the
answer from the table. The original requirements leave this choice open.

| Last input, absolute time | Gap | Answer | Remaining thresholds |
| --- | ---: | ---: | --- |
| `good` at 6 µs | 2 µs | `0` | 3, 4 µs |
| `good` at 7 µs | 3 µs | `-1` | 3 µs |

Both answers are necessary to isolate the middle threshold among the
three candidates. The [joint interview](joint.md) considers each built
hidden controller separately. With an unexpected answer, `--recover --run`
can search for new hidden controllers using all accepted observations.

Open `target/watcher-decisions/round-003/index.html` to inspect the final
table and decisions. Recheck the selected controller against the saved
laws, including the two answers, without invoking Cargo.

```powershell
$final = 'target/watcher-decisions/round-003'
$design = "$final/check/evidence/design-1"
python scripts/check_certificate.py $device --profile "$device/links.json" --laws "$final/laws.json" --certificate "$design/certificate.json"
```

The same directory contains `implementation.rs` and `verified.patch`.
The check binds both artifacts to the supplied project snapshot.

## What the proof establishes

The [v4 checker](../mcp-server/grap_mcp/evidence/state_certificate.py)
checks two separate claims.

1. The controller satisfies every legal history in each supplied law,
   including cycles beyond the training depth. Each transition reads
   only the current state, event and gap. The next gap starts at that
   transition, so the [invariant](controller-proofs.md) needs no clock age.
   The watcher checks 11 transitions in each original law and five more
   in each answer.
2. Five states are necessary in the deterministic event-and-gap model.
   Each of the ten pairs has a common continuation with unequal required
   final outputs. Each complete history must be legal from startup in
   a single law. The checker rejects missing pairs, duplicates and paths
   assembled from fragments of different laws.

Here the same raw prefixes and exact relative delays witness all ten
distinctions. A five-state implementation meets that lower bound. If a
certificate instead relies on different delays that fall in the same
bands, `exact_delays` is false and the bound applies only to controllers
using that partition. In general the proven bound can be below the
number of states found. The proof makes no claim about how the original
program encodes memory or how a device responds outside the laws.

In the evidence graph, follow `has_state`, `accepts` and `enters` from
a `VerificationCertificate` to trace a transition. Follow
`distinguished_by` and `compares` to find both states in a pair.
The pair index selects the full paths in `certificate.json`.

## Search limits and assumptions

The [learner](../mcp-server/grap_mcp/evidence/hidden_fit.py) first groups
histories by event sequence. Conflicting outputs trigger splits between
observed delays. It propagates distinguishing continuations backwards,
then tests assignments of prefixes to states with deterministic
successors. It prefers fewer timing boundaries, then fewer states among
the explored partitions. It can refine a candidate using a longer
counterexample confirmed on the generated Rust.

- The search supports up to six events, eight states and two boundaries
  in total. It considers at most 128 partitions, 512 prefixes with
  continuations per partition and two million units of search work.
- `hidden.truncated` reports a search budget stop. `hidden.sampled`
  reports a partial shortlist. At most eight candidates are built.
  A resolved interview identifies a program within that population.
- The synthesis review marks assumed cells. A missing band copies the
  nearest observed band for that state and event. With none, the learner
  uses a common response for the input and keeps the state. An observed
  response without a known successor defaults to a self-loop.
- Choose `--hidden` separately from `--timed`, `--guarded` and `--composed`.
  For independent timestamps or clocks that survive intervening inputs,
  see [paired timed transitions](composed.md).

```powershell
python -m pytest mcp-server/tests/test_hidden.py mcp-server/tests/test_hidden_rust.py -q
```
