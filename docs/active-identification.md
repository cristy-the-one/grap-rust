# Learn what a system remembers

A queue accepts a submission after reset. It also accepts a submission
after a retry. Does it always accept? **Try two retries in a row.** The
same submission now produces a deferral.

Grap can discover that sequence without a supplied model. Give it a
menu of timed inputs, a cost budget and an upper bound on the number of
reachable states. It proposes one run from reset at a time. When it
finishes, you can independently check the learned transition table
against the measurements and the state bound.

This workflow assumes a repeatable reset, exact observations by default and a
deterministic response to every sequence of the listed inputs. Use only a
menu whose inputs can be combined in any order. If a sequence can be
invalid, include the actual rejection response when it is observable.
For irregular timestamps or missing context, see [trace learning](learn-traces.md)
and [hidden variables](hidden-variables.md).

To allow faulty measurements, add `"max_faults": 1` to the profile.
Choose 0 to 3 faulty runs across the study. Grap requires more than
that many independent sources agreeing through each prefix used in
the proof. With a [restart experiment](imperfect-resets.md), set the
allowance inside `resets` only. With an uncontrolled starting state,
Grap looks for direct evidence of retention and withholds the controller
certificate.

Once you have a certificate, [track changes](learning-under-change.md)
by comparing its predictions with later recordings in acquisition order.
If the observations require a change, [test competing edits](explaining-change.md)
to the original controller.

## Find the retry rule

Run these examples from the repository root with Python 3.11 or newer.
Each `--out` needs a fresh directory. Both datasets are synthetic.
The CLI reads files and never operates equipment.

```powershell
$p = 'examples/identification'
$queue = @('--identify', "$p/queue.json", '--budget', '84')
python scripts/investigate.py @queue --out target/queue-first
```

This first command exits 1 to request a measurement. The
[queue profile](../examples/identification/queue.json) has two inputs.
A retry comes 5 µs after the previous input or reset and costs 1 unit.
A submission takes 10 µs and costs 2. Each reset costs another 2.
The first trial asks for a retry at 5 µs, costing 3 units in total.

Give the operator a **copy** of `record.csv`. Start from reset and fill
only the `output` cells. The timestamps are absolute microseconds since
reset. Keep the run ID, events and times unchanged. Use
`--resume target/queue-first --reply filled.csv --out target/queue-next`
to return this measurement. A stale ID, missing response or different
timing invalidates the reply.

To finish with the [recorded trials](../examples/identification/queue.csv),
use the first snapshot directly.

```powershell
python scripts/investigate.py --resume target/queue-first --supply "$p/queue.csv" --out target/queue-identified
python scripts/investigate.py --check target/queue-identified
python scripts/investigate.py --verify-model target/queue-identified/certificate.json
```

Open `target/queue-identified/review.html`. The first seven runs return
zero everywhere. On run 8 Grap predicts three zeros. The final output
at 20 µs is **1**. Six more trials check where each transition leads.
After 14 runs, 16 distinct measured input histories and 84 units, the
table has three states.

| State | Example route from reset | Retry | Submit |
| --- | --- | --- | --- |
| S0 | No inputs | Return 0 and enter S1 | Return 0 and stay in S0 |
| S1 | Retry | Return 0 and enter S2 | Return 0 and enter S0 |
| S2 | Retry twice | Return 0 and stay in S2 | Return 1 and enter S0 |

A single submission separates S2 from either other state. How can we
tell S0 and S1 apart? Append **retry, submit** to both histories. Run
`queue-04` ends in 0 and `queue-08` ends in 1. The states describe
observable behavior. An internal counter is one possible implementation.

## Challenge the state limit

A smaller bound can hide a real effect. Try the same trials with a
maximum of two states.

```powershell
$small = Get-Content -Raw "$p/queue.json" | ConvertFrom-Json
$small.max_states = 2
$small | ConvertTo-Json -Depth 5 | Set-Content -Encoding utf8 target/queue-two.json
$trials = @('--supply', "$p/queue.csv")
python scripts/investigate.py --identify target/queue-two.json --budget 27 @trials --out target/queue-small
python scripts/investigate.py --resume target/queue-small --raise-bound 3 --add-budget 57 @trials --out target/queue-reopened
```

With a two-state bound, the six runs of length one and two support a
one-state machine that always returns zero. This statement depends on
the bound. Raising it to three exposes a previously untested possibility.
Grap retains all six receipts and asks for eight more runs. It finds
the same three-state behavior as the original example.

You may raise the bound after `identified` or `bound_exceeded`. Use
`--add-budget` at a budget stop. In the example the higher bound
immediately needs another trial and the original budget is exhausted.

## Separate delay from event identity

The [button profile](../examples/identification/button.json) has a single
event, `press`. The names `quick` and `late` select delays of 10,000 and
80,000 µs. A first press registers at either delay. Later presses
register only at the longer of those two delays.

```powershell
$button = @('--identify', "$p/button.json", '--budget', '60')
python scripts/investigate.py @button --supply "$p/button.csv" --out target/button-identified
python scripts/investigate.py --verify-model target/button-identified/certificate.json
```

Grap finds two distinguishable states. The assumption permits three,
so the checker also needs measurements that could expose an extra state.
The result covers the two specified delays. It says nothing about a
press at 40,000 µs.

## How to read the certificate

The [learner](../mcp-server/grap_mcp/evidence/identification_search.py)
keeps one input history from reset for each distinguishable state.
It adds a state only when measured continuations distinguish a history
from every current representative. For an ambiguous destination, it
reuses a continuation that separates a pair of possible states. It
prefers the lowest cost among known distinctions. A longer trial can
answer several shorter questions because each prefix has an output.

When each transition has one possible destination, Grap checks the
table against all recorded histories. On a mismatch it substitutes a
representative for part of the failing history and asks for a missing
comparison. Once the table fits, Grap challenges it with longer runs.
It chooses affordable trials within each stage. The total cost of the
whole investigation can depend on future responses.

The independent [checker](../mcp-server/grap_mcp/evidence/identification_proof.py)
uses only the certificate. For a table with *n* states and a declared
bound *m*, it checks the following facts.

1. Replaying the table identifies every disagreeing run. Their count
   must fit the fault allowance. The listed routes reach the stated
   table entries with enough supporting acquisitions.
2. Every pair of entries has a common measured continuation giving
   different outputs. At least *n* distinct states are necessary.
3. Starting from those *n* routes, every additional reachable state
   must lie within *m − n* steps. A shortest path from the set of known
   states can visit each of the remaining states at most once.
4. The checker requires every outgoing step from those histories and
   the distinguishing continuations at their destinations. If two
   histories reached the same physical state but carried different
   table labels, the shared continuation for those labels would have
   to give two different answers. Determinism rules that out.

Together these checks extend agreement to every finite sequence over
the menu **if the assumptions hold**. The certificate cannot establish
the physical state limit, authenticate readings or prove a reset worked.
`--check` separately reconstructs each planning decision from the
journal and compares the exported text files byte for byte.

## Use your own data

- Use `--observations` to supply all known reset runs up front at zero
  additional cost. Use `--supply` for a pool of prospective trials. The
  learner sees only the first matching complete run after choosing the
  inputs. A missing run pauses the study without charge. The examples
  store the trials in reverse order.
- Use [recording CSV or JSON Lines](learn-traces.md#recording-contract)
  with `run`, `us`, `event` and `output`. Give accepted runs distinct
  names across files. Each event and gap must match a declared input.
- With `mcp-server` on your Python path, create
  `grap_mcp.evidence.identification.Session(profile, budget=84)`.
  Pass a function to `session.run(measure)`. It receives a request
  containing `id`, input names, absolute steps and cost. Return
  `{"source": "bench-01", "outputs": [0]}` for a single zero reading or
  `None` to pause. For asynchronous use, retrieve `session.request`
  and call `session.submit(request_id, outputs, source=run_name)` later.
- With [pygrap installed](instrumentation.md#build-the-python-extension),
  add `--graph`. Follow `distinguishes → witnessed_at` from the study to
  the two measured runs. A `refuted_at` edge points to a failed forecast.
  The graph is a derivative outside the text replay check.
- `controller.rs` contains the exact transition table and a Rust test
  of all accepted runs. Start a new `Controller::default()` for each
  reset. Pass the event name and relative gap to `step`. Unsupported
  inputs return `None` and leave the state unchanged.

```powershell
rustc --edition 2021 --test target/queue-identified/controller.rs -o target/queue-replay.exe
& ./target/queue-replay.exe
```

## Stopping conditions

| Result | Meaning |
| --- | --- |
| `identified` | The certificate passed for the declared inputs and bound. |
| `waiting` | The next complete reset run is needed. |
| `budget` | The next run would exceed the available budget. |
| `bound_exceeded` | Measured distinctions require more states than allowed. |
| `conflict` | Identical timed histories gave different outputs. Inspect the sources, reset and hidden inputs. |
| `limited` | A resource limit prevented completion. |

Profiles allow 1–8 inputs and 1–8 states. Each input costs a positive
integer up to 10⁹. Reset may be free. A run contains 1–64 steps. A
session allows 8,192 measured steps, 256 new runs, 512 journal events
and a cumulative budget of 10¹². A planning round has a 250,000-unit
search limit. Testing higher bounds can grow exponentially. Only an
identified study produces a certificate and Rust controller.

Exit 0 means identified or independently verified. An unresolved
snapshot returns 1. Invalid inputs and failed checks return 2.
