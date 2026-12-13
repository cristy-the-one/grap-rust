# Causal replay across workers

A worker yields a rendering task. Another worker later logs a dispatch of
the same task. Was that dispatch a resume? Timestamps from different workers
can be misleading. Grap looks for a path through worker-local events and
recorded synchronization operations. A path can cross multiple workers.

## Run the three-thread experiment

Use the [local pygrap build](instrumentation.md#build-the-python-extension)
in PowerShell. Choose a new output directory. The [example](../examples/causal_controller.rs)
moves a batch through two synchronous channels. The [four checks](../examples/causal-profile.json)
share the same program and record different event projections.

```powershell
$src = 'examples/causal_controller.rs'
$rules = 'examples/causal-profile.json'
$out = 'target/display-demo'
python scripts/instrument.py $src --profile $rules --out $out
rustc --edition=2021 "$out/instrumented.rs" -o "$out/display.exe"
$env:GRAP_TRACE = "$out/migration.json"
& "$out/display.exe" --migrate
python scripts/trace_evidence.py $env:GRAP_TRACE --temporal --profile $rules --html "$out/migration.html" --fail-on-violation
Start-Process "$out/migration.html"
```

The injected migration gives replay exit code 1. Follow `paint` from its
yield on the display worker, through the `batch-ready` and `output-ready`
channel transfers, to its dispatch on the output worker. The engine check
also shows that worker's separate registration. The registering event and
the task binding each lead to the dispatch. Their relative order is immaterial.

For a control, use a fresh `GRAP_TRACE` file for every invocation.

| Program arguments | Expected result | Gate |
|---|---|---|
| None | Four observed checks | 0 |
| `--migrate` | Wrong thread on resume and wrong engine on dispatch | 1 |
| `--reverse` | First delivery is speed instead of clock | 1 |
| `--migrate --unlinked` | Four inconclusive checks | 2 |

The last run sends the same work through a direct channel call outside the
named release and acquire sites. The checker has no evidence connecting
the bridge to the output worker. Ask for the missing measurements with

```powershell
$env:GRAP_TRACE = "$out/gap.json"
& "$out/display.exe" --migrate --unlinked
python scripts/instrument.py $src --profile $rules --events $env:GRAP_TRACE --out "$out/gaps"
Start-Process "$out/gaps/review.html"
```

A `link` action identifies two events without a recorded path. Look for an
actual transfer between them. If none exists, the relative order remains
unknown. Assigning a token solely because the events have matching values
would assume the property being checked.

## Capture contract

Keep the [version 1 profile and event envelope](temporal.md#capture-contract).
Set `"ordering": "causal"` on both the check and its stream. The stream
contains `id`, `check`, `lost`, `ordering` and `events`. Archive captures also
require `run`, `attempt` and `case`. Use the same project and revision rules
as for timed checks. Omit `end_us` and `us`. A timed recording cannot
satisfy a causal check.

Every event needs a nonempty string `worker`, a positive integer `seq`, a
nonempty `task` instance ID and an `event` name. Count from one per worker
per stream. Every projection gets its own sequence numbers. The JSON array
may interleave the workers in any order. Additional fields are strings.

| Kind | Events and extra fields | What establishes a result |
|---|---|---|
| All four | `release(token)`, `acquire(token)` | Exactly one source and one recipient for each one-shot token. The task IDs may differ. |
| `after_yield` | `run`, `yield` | The task has a proven dispatch order. Compare the worker on yield with the worker of the next dispatch. |
| `ownership` | `bind(owner)`, `register(owner)`, `run` | Bind a unique task instance once. Each worker independently registers its engine once before dispatch. Compare the assigned and measured engine. |
| `progress` | `sleep`, `run`, `wake` | A different task runs on the sleeping worker after sleep and before wake. Absence of such a witness leaves runnable work unknown. |
| `fifo` | `put(item)`, `take(item)` | Begin empty. Record successful operations on one queue. Each side must have a proven sequence. Compare by occurrence, retaining duplicates. |

For FIFO, two ordered sequences that disagree at position *i* cannot describe
FIFO delivery under any interleaving. This can establish a violation even
without cross-worker edges. Equal values alone cannot establish success.
For an observed result Grap also needs insertion before its corresponding
removal, two distinct items proven pending together, and no pending tail.
A removal proven earlier than its insertion is a violation.

For example, the following two events establish a transfer. Insert the release
at the publishing boundary and the acquire after receipt of that exact message.

```json
[
  {"worker":"A","seq":1,"task":"refresh","event":"release","token":"batch-17"},
  {"worker":"B","seq":1,"task":"bridge","event":"acquire","token":"batch-17"}
]
```

Use a unique token for each successful exchange. Reusing the channel name,
payload, memory address or a clock reading is unsafe when it can repeat.
One-to-many delivery requires a separate token for each recipient. Declared
loss and unpaired transfers make a stream inconclusive. Duplicate sequence
numbers, undeclared gaps, token reuse and dependency cycles are invalid input.

The Rust generator binds the [typed boundaries](instrumentation.md#what-grap-can-bind-in-rust)
using `task: &str` and the fields above. Include both transfer methods for
each causal requirement. The recorder obtains the current thread ID itself.
The log mutex affects scheduling. Its acquisition order supplies no proof
about the target's synchronization. Join all workers before `main` returns.
A recorder cannot detect every omitted probe, reused task ID or incorrect
event meaning. Review each binding against the implementation.

## Read the evidence

[The ordering engine](../mcp-server/grap_mcp/evidence/happens_before.py)
builds a directed acyclic graph. Each worker contributes local sequence
edges. A matched token adds a release-to-acquire edge. A topological traversal
propagates sparse vector clocks. A tie in that traversal never resolves an
ordering question. A clock entry remembers the acquire that imported it,
so the report can retrace the transfers behind a comparison. The JSON
witness uses zero-based `from` and `to` indices into its own `events` list.
A `program` edge can span several local steps. A `handoff` crosses a matched
token. An `unlinked` pair has no path in either direction.

A verdict describes the captured execution. A successful run cannot rule
out problems under a different schedule. Use independent stream IDs for
repetitions and separate captures for unrelated tests.

## Collect Kyron observations

```powershell
$zip = 'target/kyron-verified/full.zip'
$profile = 'examples/kyron-causal.json'
python scripts/instrument.py $zip --revision c021 --run 48519364606 --profile $profile --out target/kyron-workers
```

The [pinned profile](../examples/kyron-causal.json) covers five checks on
this revision. The expanded archive supports a pytest collector for two
sleep/regular-task methods and two channel-transfer methods. Historical
test results establish where to measure. A fresh run supplies the events.

Use the [pytest setup](instrumentation.md#plan-a-fresh-kyron-capture)
with `-p grap_probe`. For the causal profile, set
`GRAP_WORKER_LOGS=complete-ordered` only after confirming complete logs,
stable `thread_id` values, correct operation boundaries and preserved order
on each worker. The timed sleep profile separately needs `GRAP_SLEEP_LOGS`.
The plugin reads only the existing fixtures. It never sorts global timestamps
or creates synchronization tokens from the payloads. Matching values across
unlinked workers can therefore remain inconclusive.

Local queue order, independent engine registration and explicit yield/resume
still need source instrumentation. To evaluate the new capture, include
the new execution in the [verified archive](temporal.md#add-event-captures-from-an-instrumented-run)
and use `--temporal --profile examples/kyron-causal.json --events PATH`
with that archive, its revision and the new run ID.
