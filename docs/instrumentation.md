# Record the missing observations

[The planner](../scripts/instrument.py) accepts a Rust binary source file or
a verified evidence ZIP and a [temporal profile](temporal.md#capture-contract).
Supply an existing recording with `--events` to replay it before generating
probes. Each run creates a new directory with `plan.json`, an offline
`review.html` and any applicable collector. The planner leaves the input
untouched. It never builds, imports or runs code from the input.

To generate new inputs for a trusted local Rust controller and reduce
reproducible violations to regression tests, see [guided search](guided-search.md).

## Build the Python extension

Use Python 3.11 or newer, Rust and maturin. From the repository root in
PowerShell, build into a local directory so the current shell uses the
extension from this checkout.

```powershell
maturin build --release -m crates/pygrap/Cargo.toml -o target/probe-wheel
$wheel = Get-ChildItem target/probe-wheel/*.whl | Sort-Object LastWriteTime -Descending | Select-Object -First 1
python -m pip install --no-deps --upgrade --target target/probe-current $wheel.FullName
$env:PYTHONPATH = "$PWD\target\probe-current"
python -c "import pygrap; print(pygrap.probe_sites)"
```

On Windows with a populated Cargo cache, add `--offline --target x86_64-pc-windows-msvc`
to the maturin command for an offline x64 build.

## Catch an off-by-one timeout

The [heartbeat controller](../examples/heartbeat_controller.rs) contains a
requirement ID and an event alias. Grap locates three input methods and samples
the returned warning flag. The example runs on a logical microsecond clock.

```powershell
$src = 'examples/heartbeat_controller.rs'
$rules = 'examples/heartbeat-rules.json'
$out = 'target/heartbeat-demo'
python scripts/instrument.py $src --profile $rules --out $out
Start-Process "$out/review.html"
rustc --edition=2021 "$out/instrumented.rs" -o "$out/controller.exe"
$env:GRAP_TRACE = "$out/nominal.json"
& "$out/controller.exe"
python scripts/trace_evidence.py $env:GRAP_TRACE --temporal --profile $rules --fail-on-violation
$env:GRAP_TRACE = "$out/fault.json"
& "$out/controller.exe" --fault
python scripts/trace_evidence.py $env:GRAP_TRACE --temporal --profile $rules --html "$out/fault.html" --fail-on-violation
python scripts/instrument.py $src --profile $rules --events $env:GRAP_TRACE --out "$out/follow-up"
```

The last heartbeat arrives at 200,000 µs. The nominal program turns the warning
on at 500,000 µs. The fault uses `>` instead of `>=`. It leaves the warning off
at 500,000 µs and turns it on at 500,001 µs. Replay exits 0 for the nominal
case and 1 for the injected fault. The follow-up plan says `investigate`.
It preserves the failing sample in the report and emits no redundant collector.

## Capture a queue directly

The [queue example](../examples/queue_controller.rs) has one requirement
annotation. The parser finds a new local queue, both ends used for removal,
and the insertion inside the loop. The generator observes the stored item
after a successful insertion and the actual value of each `Some` returned
by a removal. The final `None` adds no event.

```powershell
$out = 'target/queue-demo'
$rules = 'examples/temporal-profile.json'
python scripts/instrument.py examples/queue_controller.rs --profile $rules --requirement BUS-02 --out $out
rustc --edition=2021 "$out/instrumented.rs" -o "$out/queue.exe"
$env:GRAP_TRACE = "$out/reversed.json"
& "$out/queue.exe" --fault
python scripts/trace_evidence.py $env:GRAP_TRACE --temporal --profile $rules --requirement BUS-02 --fail-on-violation
```

For the input 11, 11, 13 the fault returns 13 first. The replay witness
pairs that removal with the first 11. Omit `--fault` and choose a fresh
`GRAP_TRACE` path to see the ordered delivery.

## What Grap can bind in Rust

Place `// req-Id: KEY` directly above an inherent `impl` or an individual
top-level function or method. A contiguous comment block can contain several
IDs. The parser works with UTF-8 source without a BOM and uses syntax spans
to insert code. Review the proposed bindings before compiling trusted code.

* **Typed boundaries** use the event names and field names in the
  [monitor schema](temporal.md#capture-contract). Use `// grap-event: warning`
  above a differently named method. Exactly one linked function per event
  must match. A unit-returning function records on entry. Only bind it when
  entry already establishes the event. An attempt that may fail needs a
  separate observation of success. A single missing field can come from the
  actual return value, evaluated once. Early returns, `?` and macros block
  result capture. Supported fields are `&str`, `bool`, `u8`, `u16`, `u32`,
  `u64` and `usize`. The reserved prefix is `__grap_`.
* **Local FIFO** can also use one explicitly typed
  `let mut q: std::collections::VecDeque<u32> = std::collections::VecDeque::new();`
  in the outer body of a linked function. Use integer items up to 64 bits,
  `String` or `&str`. Direct push and pop at either end, `len` and `is_empty`
  are supported. Aliases, macros after creation and untracked operations
  block this automatic rewrite. A second activation invalidates the stream.
* **Timed checks** use `now_us: u64` on every typed boundary, or
  `Instant` if that parameter is absent throughout. The logical clock ends
  at the final sample. Include a later observation to establish that a
  pending request missed a deadline. The host clock ends on return from
  `main`. Probe overhead can affect timing.
* **Causal checks** accept multiple workers. The recorder assigns each
  thread its own sequence. Bind the real synchronization calls and join
  the workers before returning. See the [concurrent example](causal.md).
* **Scope** is a single-file standard-library binary with one synchronous
  `fn main()` returning unit. Use one controller instance per
  check and ensure all relevant events go through the selected boundaries.
  The parser cannot resolve types or prove the meaning of an application
  method. Trait methods, nested modules and macro-generated items are outside
  the search. Check builds and behavior after instrumentation.
* **Integrity** is scoped to the original source SHA-256. A changed byte
  prevents an old recording from closing a new plan. The recorder writes
  to a new file on normal return. A panic escaping `main`, process abort
  or `process::exit` can leave no trace. Timed checks mark events from
  other threads and clock reversal as loss. Both modes mark loss for
  invalid values and a full buffer (4 MiB threshold per stream).
  Replay treats a stream with loss as inconclusive.

## Plan a fresh Kyron capture

```powershell
$zip = 'target/kyron-verified/full.zip'
$out = 'target/kyron-demo'
python scripts/instrument.py $zip --revision c021 --run 48519364606 --shards 4 --out $out
Start-Process "$out/review.html"
```

The default ZIP profile is [kyron-temporal.json](../examples/kyron-temporal.json).
The expanded revision has eight checks without capture. Three linked sleep
test methods contain the supported fixture pattern and have 17 historical
passing cases in that run. Their code locations and file hashes determine
where `grap_probe.py` can collect a **new** observation. Seven checks still
need bindings. For example, timestamps alone cannot establish that a
different task actually ran on the same worker.

To use the generated pytest plugin, add its directory to `PYTHONPATH` in a
trusted CI checkout at the pinned revision and add `-p grap_probe` to the
existing pytest invocation. Keep the same repository-relative pytest node IDs.
Use one process, a fresh `GRAP_TRACE` output path, and the job's actual
`GITHUB_SHA`, `GITHUB_RUN_ID` and `GITHUB_RUN_ATTEMPT`. The plugin refuses
attempts already in the input archive. Before setting
`GRAP_SLEEP_LOGS=complete-monotonic`, verify that the log is complete, the
timestamps share a monotonic clock and the begin/end markers measure the
intended sleep interval. The plugin cannot verify that contract independently.

For each selected call, including failed assertions, the plugin reads
`non_blocking_sleep_tasks` and `logs_info_level`. Each task needs a unique
ID, an integer `delay_ms` and exactly one ordered begin/end pair. Each pair
becomes a separate stream. Elapsed time uses integer microseconds. The
collector rejects changed test files, duplicate cases and broken pairs.
Concurrent task logs are never sorted to infer a global order.

Save the trace alongside CI artifacts. When the evidence archive contains
the new execution, supply the trace to [archive replay](temporal.md#add-event-captures-from-an-instrumented-run)
and use the **new** run ID. The same `--events` option works with the planner.
An archive case must be uniquely linked to a confirmed execution. Matching
identifiers and hashes alone cannot authenticate a capture.

## Read the plan

`state` is the existing replay result. `action` describes the next step.
The JSON lists event counts, event kinds absent from the accepted streams,
the expected fields, source locations and SHA-256 digests of generated files.
An absent event may simply mean a branch never ran.

| Action | Meaning |
|---|---|
| `instrument` | Review the generated collector and record a new run. |
| `review` | The planner cannot bind a complete collector. Inspect the listed source references and missing measurements. |
| `link` | Two observations are unordered. Trace the synchronization between the named endpoints if one exists. |
| `blocked` | The pinned requirement is absent or changed. Review the interpretation first. |
| `exercise` | A valid capture did not exercise the required path. Adjust the test stimulus. |
| `investigate` | Replay already has a counterexample. Inspect the witness. |
| `observed` | The supplied samples satisfied this check. This says nothing about unobserved executions. |

Planning exits 0 for a successfully produced plan even if bindings are
missing. Use `--json` to inspect the actions and `--fail-on-violation` on
the replay command for a CI verdict.
