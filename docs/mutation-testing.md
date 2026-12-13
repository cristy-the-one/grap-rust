# Which wrong implementations would pass?

A green test can miss a change because the workload never reaches it, because
the change has no visible effect on those inputs, or because the rule ignores
an output that did change. [The mutation runner](../scripts/mutate.py) compares
fresh recordings of a controller with recordings from copies containing one
source edit each.

For multi-file libraries with existing Rust unit and integration tests,
see [Cargo change impact](cargo-impact.md). It uses the test assertions as
the oracle and keeps results separate for each affected requirement.

## Try the link monitor

[Rebuild pygrap from this checkout](instrumentation.md#build-the-python-extension)
for mutation support. Run PowerShell from the repository root. Each output
directory must be new.

```powershell
$src = 'examples/link_monitor.rs'
$rules = 'examples/heartbeat-rules.json'
$id = 'missing-heartbeat'
python scripts/mutate.py $src --profile $rules --drive $id --out target/link-plan
Start-Process target/link-plan/review.html
```

Preview writes `plan.json` and `review.html`. Inspect the inputs, source edits,
byte offsets and hashes before execution. The original source stays untouched.
Use `--run` only on trusted, local, standalone Rust binaries. The compiler
and programs inherit your permissions and environment. The temporary working
directories provide no security isolation.

```powershell
python scripts/mutate.py $src --profile $rules --drive $id --out target/link-audit --run
Start-Process target/link-audit/review.html
```

Expect exit code **1**. The first column is the original `main` with no
arguments. The other columns are the 12 [guided histories](guided-search.md).
Select a cell for the finding, the two runs and their raw recordings.

| Single edit to the [monitor](../examples/link_monitor.rs) | Main alone | With generated histories |
| --- | --- | --- |
| Skip enabling the monitor | Detected | Detected |
| Skip setting the start time | Detected | Detected |
| Keep the old heartbeat on rearm | Survives | Detected |
| Ignore a new heartbeat | Unreached | Detected |
| Skip disabling the monitor | Survives | Survives |
| Change the inclusive timeout to a strict comparison | Detected | Detected |

The last warning sample in `main` is at 400,001 µs, one microsecond after
disarm. The original output is off. Skipping `self.enabled = false` changes
it to on. Both runs satisfy the [original rule](../examples/heartbeat-rules.json)
because it applies only while armed. The report links both recordings and
flags the difference for review.

## Test an explicit requirement change

A latched warning may be intentional. The example below explores a separate
decision that the warning must clear after disarming. The original profile
is unchanged.

```powershell
$extended = 'examples/link-monitor-rules.json'
python scripts/mutate.py $src --profile $extended --drive $id --out target/link-extended --run
Start-Process target/link-extended/review.html
```

The [extended profile](../examples/link-monitor-rules.json) adds
`"after_disarm": "off"`. It requires a warning sample after every disarm and
checks all of them. The original workload now detects four edits, including
the missing disable. Generated histories add two more, giving **6 of 6**.
The driver also samples after every disarm under this profile.

## Keep the tests that earned their place

When a complete driven run detects changes, Grap writes a regression suite.
It repeatedly selects the generated input that detects the most remaining
changes, preferring shorter inputs on ties. The selection covers the edits
detected by generated inputs independently of `main`. It can miss other
behaviors. It has no guarantee of minimum size.

```powershell
$suite = 'target/link-extended/regressions.json'
python scripts/mutate.py $src --profile $extended --regress $suite --out target/link-selected --run
python scripts/explore.py $src --profile $extended --regress $suite --out target/link-replay --run
```

The first command measures the selected tests plus `main` against the edits.
The second reruns the two saved histories twice on the unmodified controller.
Both should exit **0**. Reuse the second command on a revised source with
a fresh output directory. Suites pin the profile bytes and the recorded
input conditions. Run a fresh campaign if the requirement changes.

## Check a queue

```powershell
python scripts/mutate.py examples/queue_controller.rs --profile examples/temporal-profile.json --check delivery --out target/queue-audit --run
python scripts/mutate.py examples/causal_controller.rs --profile examples/causal-profile.json --check delivery --out target/channel-audit --run
```

Both examples detect two changes. Their default workload never takes the
reverse-delivery branch, so the third change remains unreached. Each command
exits **1**. The concurrent example uses the same [causal replay](causal.md)
as the original program.

## What the results mean

- `--check ID` runs the original workload. `--drive ID` adds histories for a
  silence check. `--regress FILE` adds inputs from a single-check suite.
  Choose one mode. `--timeout` defaults to 5 seconds per process and
  `--limit` defaults to 16 edits in source order. The plan reports a maximum
  of two executions per input for the original and each selected edit.
- The Rust syntax visitor proposes edits inside requirement-linked functions.
  Silence operators skip a direct field assignment, exchange `is_some` and
  `is_none` guards, or change comparison inclusivity. FIFO operators switch
  push or pop ends at bound methods or operations on a tracked local deque.
  The visitor skips the entry point, nested items and macro bodies. It does
  not resolve types. A build failure makes the result incomplete.
- Each copy starts from the original bytes. Grap re-parses and instruments
  it, then compiles it once in a temporary directory. Each input runs twice
  in fresh processes. A marker records whether the changed expression ran.
  A failing or unobserved baseline blocks the campaign.
- A detection (`killed` in JSON) requires two matching violations, the same
  recorded inputs as the baseline and a reached expression in both runs.
  Two passing runs are `survived` if the expression ran or `unreached` if
  neither reached it. For reached survivors, Grap compares warning samples
  to identify an output change outside the checked window.
- Each matrix cell records its own evidence. A row is detected if at least
  one input reliably exposes it. Any incomplete cell makes the campaign
  incomplete. Crashes, timeouts, missing evidence, changing inputs and
  unstable verdicts never earn detection credit for that cell.
- `report.json` and `--json` include the original and edited source hashes,
  generated program hashes, trial IDs, findings and trace hashes. Even a
  perfect result covers only the edits, inputs and schedules tested.

| Exit | Meaning |
| ---: | --- |
| 0 | Preview created, or every proposed edit detected in a complete campaign. |
| 1 | At least one edit survived or was never reached. |
| 2 | Invalid request, blocked baseline, execution problem, incomplete evidence or truncated edit list. |
