# Find and reduce a stateful failure

Two controllers can both be armed and still behave differently on the next
sample. One may remember a pulse from an earlier session. The `state_machine`
law in [challenge.py](../scripts/challenge.py) keeps those histories separate.
It runs legal event sequences against a real Cargo library, checks the output
after each step and looks for a short replay of the first failure.

## Run the restart timer

[Build the Python extension](instrumentation.md#build-the-python-extension)
from this checkout. Use PowerShell from the repository root and new output
directories. The [example library](../examples/restart-timer/src/lib.rs) has
no dependencies or earlier tests. It deliberately keeps stale state.

```powershell
$timer = 'examples/restart-timer'
$links = "$timer/links.json"
$rules = "$timer/rules.json"
python scripts/challenge.py $timer --profile $links --laws $rules --out target/timer-plan
python scripts/challenge.py $timer --profile $links --laws $rules --out target/timer-found --run
Start-Process target/timer-found/review.html
```

The preview generates a test and a graph without invoking Cargo. Only use
`--run` with trusted code. The library, test drivers, build scripts and
procedural macros run in temporary directories with your permissions.
The [Cargo snapshot and offline build constraints](cargo-impact.md#supply-project-links)
apply. An executed test has a default timeout of 10 seconds per invocation.

The [timer model](../examples/restart-timer/rules.json) requires a warning
after 100 µs without a pulse while armed. It samples 99, 100 and 101 µs after
the last arm or pulse. Expect exit code 1. The first failing history has seven
events. The shortest confirmed history has five.

| Time (µs) | Event | Expected | Observed |
| ---: | --- | --- | --- |
| 1 | Arm | Quiet | Quiet |
| 2 | Pulse | Quiet | Quiet |
| 4 | Disarm | Quiet | Quiet |
| 5 | Arm | Quiet | Quiet |
| 104 | Sample | Quiet | Warning |

The active session is 99 µs old. The implementation uses the previous
session's pulse at 2 µs and computes 102 µs instead. The test identifies
an early warning at the sample. It cannot say exactly when the output changed.

Add `--diagnose` to the executed challenge to [trace the retained pulse](diagnosis.md).
Grap checks changes at disarm, arm and sample in separate builds, then
exports a patch for each reset that passes all the checks.

### Replay on a correction

Make a separate copy of the demo and clear the stored pulse on disarm.
The deliberately faulty example stays available for future demonstrations.

```powershell
$fixed = 'target/timer-fixed'
if (Test-Path -LiteralPath $fixed) { throw 'Choose a new directory' }
Copy-Item -LiteralPath $timer -Destination $fixed -Recurse
$file = (Resolve-Path "$fixed/src/lib.rs").Path
$text = [System.IO.File]::ReadAllText($file)
[System.IO.File]::WriteAllText($file, $text.Replace('"disarm" => ()', '"disarm" => self.pulse = None'))

python scripts/challenge.py $fixed --profile $links --laws target/timer-found/regression/laws.json --out target/timer-replay --run
python scripts/challenge.py $fixed --profile $links --laws $rules --out target/timer-measured --run --mutate 'src/lib.rs::Timer::step'
```

Both commands should exit 0. The first runs just the five events twice.
The second runs all 81 histories and then measures five independent edits to
the corrected controller. The generated test detects each edit, including
changing the threshold from `>=` to `>`.

## Model another library

Start with [the timer links](../examples/restart-timer/links.json) and
[the transitions](../examples/restart-timer/rules.json). A requirement can
start with `"tests": []`. The law and the linked package must agree.

| Field | Meaning |
| --- | --- |
| `initial` | State of a fresh instance. Every history starts here at logical time zero. |
| `terminal` | List every state with no outgoing transition. Use `[]` for a model with no terminal states. |
| `depth` | Maximum events in a history, from 1 to 16. |
| `transitions` | Each row has `from`, `event`, `to` and `expect`. Optional `after_us` defaults to zero. |
| `observations` | Optional display labels keyed by signed decimal `i32` values. The test still compares integers. |
| `driver` | Select a public library method or a project-owned test adapter as described below. |

Events, driver names and states use lowercase ASCII identifiers beginning
with a letter, up to 48 characters including digits and underscores.
`after_us` is the delay from the preceding event in microseconds. The
generator adds delays to produce an absolute `u64` clock. There are no sleeps.
One state can have multiple delays for an event. Each combination of state,
event and delay must have exactly one outcome. Omitted combinations are
outside the declared input space. Model an invalid operation explicitly if
its rejection is part of the requirement.

Two ways to connect a driver are supported.

- With `"driver": "library"`, link a single public method such as
  `src/lib.rs::Timer::step` on a `Default` type in a conventional Rust module.
  The generated call passes `event: &str` and `now_us: u64` and expects an `i32`.
- For an existing API, set `driver` to a name like `snapshot`. Provide
  [tests/grap_drivers/snapshot.rs](../tests/grap_drivers/snapshot.rs) with a
  public `Driver` implementing `Default` and a public `step` method of the
  same signature. Link the requirement to the library functions it exercises.
  The adapter receives only events and timestamps. Keep expected values in
  the model. The adapter is copied with the generated suite and its SHA-256
  is pinned in the replay rules.

The model accepts at most 128 transitions and 512 nonempty legal prefixes.
The [law suite limits](executable-laws.md#use-it-on-a-library-with-no-tests)
also apply. Ambiguous transitions, unreachable rows, insufficient depth to
exercise a transition, clock overflow and excessive branching are errors.
The generator enumerates every history ending at a terminal state or the
depth bound. All intermediate steps are checked. It tries longer histories
first and retains distinct paths that lead to the same state.

## What shortest means

1. The same generated assertion must fail twice in fresh processes. Grap
   matches its location, case, step, event and diagnostic. A driver panic
   or timeout cannot stand in for a failed assertion.
2. Grap enumerates shorter legal prefixes ending at the same transition.
   It considers paths through other states too. A replacement must have the
   same first failing transition, relative delay, expected result and actual
   result. Absolute time is recomputed from the candidate's own history.
3. Each candidate runs twice as a separate Rust test. The default
   `--shrink-limit 32` tries up to 32 shorter histories per failing law,
   ordered by event count. Set it between 1 and 512.
4. The reducer writes only event names and delays in the `replay` list.
   It derives the states, expectations and clock again from the saved model,
   builds a focused test and requires two matching failures in isolation.
   A failure that depends on a previous test case cannot pass this check.

**Shortest** means all shorter legal histories capable of the same first
failure have been ruled out in this model. It minimizes event count, with
no claim about the shortest elapsed time. **Bounded** means the reproduction
is confirmed but an untried or inconclusive shorter candidate remains.
**Unconfirmed** means the focused test failed to reproduce the observation.
Grap withholds the regression suite in that case.

The [challenge exit codes](executable-laws.md#read-the-result) apply. Use
`review.html` to compare the original sequence with the reduced timeline
and open both raw logs. `challenge.json` records the trials, hashes and
graph IDs. In `evidence/graph`, follow `violated_by` from a `VerificationLaw`
to its `Counterexample`, `reproduced_by` to the confirmed `RegressionTrace`
and then `first` and `next` to its ordered `EventStep` nodes.

## The snapshot failure in Grap

```powershell
python scripts/challenge.py . --profile examples/snapshot-impact.json --laws examples/snapshot-laws.json --out target/snapshot-check --run --timeout 45
```

The [snapshot model](../examples/snapshot-laws.json) checks 126 histories
with 218 distinct nonempty prefixes. The two linked backend tests passed on
revision `f069bea`. The generated test exposed a failure in six events and
reproduced it with four.

| Event | Observation |
| --- | --- |
| `save_disk` | Save an on-disk graph containing `alpha`. |
| `save_memory` | Save an in-memory graph containing `beta` in the same directory. |
| `open` | Node zero contains `beta`. |
| `search` | Before the fix, `alpha` matched and `beta` did not. |

The old text manifest still selected postings for the previous graph.
[The save path](../src/index.rs) now retires that manifest when replacing
the snapshot. The disk backend writes a new one. The memory backend leaves
the loaders to rebuild from live node text. Unreferenced segment files can
remain. This change does not make the entire multi-file save atomic or
repair existing inconsistent snapshots. [The regression test](../tests/snapshot_search.rs)
covers repeated backend changes, deleted nodes and both reload paths.
