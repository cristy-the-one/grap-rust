# Temporal checks

Use `--temporal` to replay an ordered stream against a separate JSON profile.
The profile records the engineering interpretation of a requirement. The
checker reports the events behind each decision and keeps test assertions,
CI status and observations separate.

If you have source code but no recording, [generate a probe plan](instrumentation.md).
The planner uses the same profile and can replay a previous capture before
choosing which observations to collect.

For concurrent execution, [causal replay](causal.md) uses worker-local order
and explicit synchronization. A profile can include both kinds of check.

## Start with the 300 ms heartbeat

From the repository root in PowerShell, use Python 3.11 or newer. Standalone
replay needs only the standard library. Choose a new path for each HTML file.

```powershell
python scripts/trace_evidence.py examples/heartbeat-events.json --temporal --profile examples/heartbeat-rules.json --html heartbeat.html
Start-Process .\heartbeat.html
```

[REQ-42](../examples/traceability.rs) calls for a warning after 300 ms of silence.
The [profile](../examples/heartbeat-rules.json) interprets this as a sampled
warning that turns on at the inclusive threshold. Arming starts a new timer,
each heartbeat restarts it, and disarming ends the observation window. These
are explicit example assumptions. A latched warning needs a different rule.

The [link monitor profile](../examples/link-monitor-rules.json) adds an optional
`"after_disarm": "off"` condition to `silence`. It checks every warning sample
from disarm until the next arm, including the final disarmed period. At least
one disarm is required, with a warning sample in each such period. Missing
samples yield `not_exercised` unless a violation takes precedence. The condition
does not apply before the first arm. The [mutation walkthrough](mutation-testing.md)
shows which defect this extra condition exposes.

The [synthetic capture](../examples/heartbeat-events.json) contains three
independent trials. In the first, the last heartbeat arrives at 200 ms. The
warning is off at 499 ms and on at 500 ms. The next trial reports a warning
1 ms early after rearming. In the third, the warning is still off exactly at
300 ms. A later correct sample cannot erase that violation. These checks reason
only about the supplied samples. They cannot rule out a glitch between samples.

## Record a live Rust exercise

The [recorder](../examples/temporal_capture.rs) uses a monotonic clock and
writes JSON to stdout. The second command changes behavior in the example.
Both runs use measured timestamps. Host scheduling can affect the measurements.

```powershell
cargo run --quiet --example temporal_capture | Out-File -Encoding utf8 baseline.json
cargo run --quiet --example temporal_capture -- --inject-faults | Out-File -Encoding utf8 injected.json
$rules = 'examples/temporal-profile.json'
python scripts/trace_evidence.py baseline.json --temporal --profile $rules --fail-on-violation
python scripts/trace_evidence.py injected.json --temporal --profile $rules --html injected.html --fail-on-violation
```

The example delays one reply while another completes first, reverses a queue,
skips a delay, resumes on a different thread and loses a released pool slot.
The expected injected-run exit code is 1. This is a local controller exercise,
independent of Kyron. The [rules](../examples/temporal-profile.json) and
event documents can be edited separately.

## Capture contract

A profile has `version` 1, a `project` string and a non-empty `checks` list.
Each check supplies a unique `id`, a `requirement` ID, a `kind` and a human-readable
`claim`. Only `deadline` and `silence` take `limit_us`. The latter must be positive.
For archive use also pin `text_sha256` to the normalized requirement body returned
by [discovery](evidence.md#discover-candidate-checks).

An event file has `version` 1, matching `project`, a `revision` string and a
non-empty `streams` list. The following contract covers **timed** checks.
For `"ordering": "causal"`, use the [worker event fields](causal.md#capture-contract).
Give every timed stream a unique `id`, the target `check`
ID, an integer `lost` count, an inclusive `end_us` and an `events` list.
Keep one clock, queue, pool or scheduler context per stream. Streams never
share pending requests, queue entries, task bindings or capacity. To evaluate
several properties of one recording, project its relevant events into one
stream per check and renumber each projection.

Every event needs a contiguous, one-based integer `seq`, a nondecreasing
integer timestamp `us` and the `event` name. Times and counts are non-negative
integers below 2^63. Use string identifiers and JSON booleans. Sequence order
breaks clock ties. Record the moment observation actually stopped as `end_us`,
even if the last event was much earlier. The collector must mark any lost
events. A declared loss blocks replay, and undeclared gaps, reversed clocks,
duplicate JSON keys and unknown fields are rejected. The checker never sorts
events to make them fit. It assumes the supplied stream is faithful and complete
over its stated interval.

| Kind | Events and extra fields | What is checked |
|---|---|---|
| `deadline` | `request(id)`, `response(id)` | Match by ID with at most one outstanding request per ID. Equality meets the deadline. Silence is a violation only once the capture covers the deadline. |
| `silence` | `arm`, `heartbeat`, `warning(active)`, `disarm` | While armed, compare the sampled boolean with elapsed time ≥ limit. Require samples on both sides for an observed check. |
| `sleep` | `sleep(task, duration_us)`, `wake(task)` | Elapsed time must reach the requested duration. Missing wakeups alone cannot prove early completion. |
| `progress` | `sleep(task, worker)`, `run(task, worker)`, `wake(task)` | Witness another task on the same worker strictly between the two events in sequence order. Lack of a witness leaves runnable work unknown. |
| `fifo` | `put(item)`, `take(item)` | Start empty. Record only successful operations. Preserve duplicates and compare each occurrence with the queue head. Exercise at least two distinct pending values. A pending tail is inconclusive. |
| `ownership` | `bind(task, owner)`, `run(task, owner)`, `yield(task)`, `finish(task)` | Every dispatch must match the initial owner. A completed task ID may be rebound. Use independently identified engine IDs for engine isolation. |
| `after_yield` | Same as ownership | Also require a dispatch after a yield. Use thread IDs for dedicated thread affinity. |
| `pool` | `open(capacity)`, `acquire(task, ok)`, `release(task)` | Start empty. Verify each acquisition against occupied slots. Exercise refusal when full followed by release and successful reacquisition. Assumes capacity is the only possible cause of refusal. |
| `overflow` | `spawn(local_full, global_full, result)` | At local saturation expect `global` when the global queue has room and `fatal` when both are full. Exercise both branches. An unsaturated `local` result supplies no overflow evidence. |

## Audit a Kyron archive

Follow the [evidence guide](evidence.md#reproduce-the-kyron-example) to build
pygrap and set `$full` to the expanded ZIP. The default [Kyron profile](../examples/kyron-temporal.json)
contains eight checks across seven requirements. Use `--profile` for another
project. Select a requirement with `--requirement` and a run with `--run`.

```powershell
python scripts/trace_evidence.py $full --revision c021cdcc --run 48519364606 --temporal --html kyron.html
python scripts/trace_evidence.py $full --revision c021cdcc --run 48519364606 --temporal --json
```

The supplied archive contains test statuses and source code. It lacks
the event streams needed to replay these checks. All eight stay at
`no_capture`. A separate syntax inspection uses source-linked Python test
definitions without importing them. On the expanded revision it finds three
elapsed-time comparisons in tests with 17 passing results. The test at
`test_spsc.py` line 207 compares send and receive pairs after checking both
counts. At line 262 the other test checks the send count and then compares
only paired values. If the sender emits A, B and the receiver records just A,
the paired comparison still succeeds. Review any independent count checks
before declaring a test defect. These patterns are local to the function,
without interprocedural reasoning or proof that a particular assertion ran.

### Add event captures from an instrumented run

Pass `--events capture.json` alongside the ZIP and `--temporal`. Use the exact
project and full source revision. Each stream also requires `run` and `attempt`
as positive integers, plus `case` copied exactly from the graph trace, including
the parameter and repetition suffix. Use an actual capture from that case.
The matcher accepts only a unique, source-linked passed or failed case with
confirmed execution at that revision. Cached, ambiguous, skipped or mismatched
evidence cannot support a verdict. A failed test can contain a valid observation
of one property, and a passing test can miss a violation.

The additional capture is outside the ZIP manifest. Matching IDs do not
authenticate it. Store capture and profile hashes with the run. The JSON
report includes both SHA-256 digests, sample counts, selected witnesses,
source locators and the worst timing margin where applicable. A negative
margin means the bound was missed.

## Interpret results

A check reports the strongest finding across its streams. A concrete
`violated` witness takes precedence over incomplete evidence. Otherwise
`inconclusive` or `not_exercised` takes precedence over `observed`. No selected
stream gives `no_capture`. An observed result is limited to the recorded trials.

Without a gate, successful analysis exits 0 even if it finds problems.
With `--fail-on-violation`, exit 1 means at least one violation, exit 2
means insufficient evidence or invalid input, and exit 0 means every
selected check was observed. Use `--json` to distinguish individual verdicts.
