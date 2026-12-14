# Learn qualification and recovery together

When a failure persists, a monitor may set a fault. Clearing that fault
can take a different amount of time. A passing sample can also cancel a
pending failure. Grap can now infer both transitions and their timer
updates from [observed histories](../examples/fault-monitor/rules.json).

For a controller that only emits notifications, try the
[link watcher](hidden.md). It learns how many states must be remembered
between inputs and uses the gap since the last input for timing.

The example distinguishes **when a transition was requested** from
**when the state was read**. Consider three runs starting with
`fail` at 1 µs. Times below are absolute.

| Request | Read status | Required status |
| --- | --- | --- |
| `qualify` at 4 µs | 4 µs | Clear |
| `qualify` at 4 µs | 7 µs | Clear |
| `qualify` at 7 µs | 7 µs | Active |

Waiting to read the status cannot turn a rejected request into an
accepted one. The second and third runs end at the same time and
disagree. The first and third read immediately after a request and
also disagree. Similar histories exercise recovery. Delaying the first
passing sample and waiting after an interruption rule out designs
that time recovery from the initial failure.

## Run the fault monitor interview

[Build the Python extension](instrumentation.md#build-the-python-extension)
and run these PowerShell commands in the repository root. Choose fresh
output directories. Use `--run` only with trusted Rust projects.

```powershell
$device = 'examples/fault-monitor'
$source = @($device, '--profile', "$device/links.json", '--laws', "$device/rules.json",
            '--composed', '--limit', '6', '--depth', '5', '--session', 'target/monitor-source')
python scripts/interview.py @source --run
$joint = $source + @('--joint', 'target/monitor-decisions', '--round', '1')
python scripts/interview.py @joint --interactive --run
```

The [baseline](../examples/fault-monitor/src/lib.rs) uses one timestamp
for both directions and ignores inhibition. Its failures are intentional.
From 139 histories Grap infers the following behavior.

| Event | Change |
| --- | --- |
| `fail` | Start qualification and cancel recovery. |
| `pass` | Start recovery and cancel qualification. |
| `inhibit` | Cancel both timers and preserve the mode. |
| `qualify` | Set the mode if the qualification timer is old enough. The threshold is 4, 5 or 6 µs. |
| `recover` | Clear the mode if the recovery timer is old enough. The threshold is 7 or 8 µs. |
| `status` | Report the mode as 0 or 1. |

All six pairs have separate generated Rust implementations and checked
invariants. Each invariant covers 15 reachable states and 34 transition
checks for the monitor law, including repeated cycles beyond the input
depth. The proof applies to legal transitions in the supplied tables.
The interview explores choices the tables leave open.

To simulate a monitor with a **5 µs qualification delay and a 7 µs
recovery delay**, check each question before entering these answers.
Earlier events in each question return 0.

| From startup, absolute times in µs | Answer | Designs left |
| --- | ---: | ---: |
| `fail@1 qualify@7 pass@8 recover@15 status@15` | 0 | 3 |
| `fail@1 qualify@5 status@5` | 0 | 2 |
| `fail@1 qualify@6 status@6` | 1 | 1 |

The first question separates the two recovery thresholds. All six
accept qualification at age 6. Only three accept recovery at age 7.
Open `target/monitor-decisions/round-001/index.html` to see these
predictions grouped by mode change. The raw `question.guard_trace`
retains every individual decision and timestamp. Grap also compiles
and measures the endpoint programs. Their outputs are observable,
while the register values in the trace are model predictions.

All three answers are needed to isolate this particular pair in the
six-design population. Check the final proof against the saved laws,
including the answers, without invoking Cargo.

```powershell
$final = 'target/monitor-decisions/round-004'
python scripts/check_certificate.py $device --profile "$device/links.json" --laws "$final/laws.json" --certificate "$final/check/evidence/design-1/certificate.json"
```

## Check a cycle with feedback

The [relay table](../examples/relay-cycle/rules.json) requires each
successful transition to start the other timer. Early and repeated
requests must leave the next deadline intact.

| Event | Condition | Atomic update |
| --- | --- | --- |
| `arm` | Off | Start the off timer. |
| `energize` | Off timer live for at least 3 µs | Switch on, clear the off timer and start the on timer. |
| `release` | On timer live for at least 5 µs | Switch off, clear the on timer and start the off timer. |

```powershell
$device = 'examples/relay-cycle'
python scripts/challenge.py $device --profile "$device/links.json" --laws "$device/rules.json" --composed --out target/relay-review --run
```

The command exits 1 because the [original](../examples/relay-cycle/src/lib.rs)
can energize before arming. Its shortest counterexample is
`energize@3 status@3`. Open `target/relay-review/review.html` to inspect
the inferred design, its patch and proof. It passes 259 generated
histories. The invariant closes with 12 states and 26 checks.
Removing any one of the three guards gives a counterexample.

## What the search can infer

The [fitter](../mcp-server/grap_mcp/evidence/composed_fit.py) uses
only labelled event prefixes. Neither Rust field names nor model state
names identify the timers or modes.

1. Choose a response with two distinct values to report the mode.
   Try both assignments of values to off and on. Propagate possible
   modes backward and forward through the prefixes. A probe reads the
   pre-event mode even if it also changes state.
2. Choose two distinct events, one setting the mode and one clearing
   it. Each tests a different optional clock, either below a positive
   integer threshold or at least that threshold. An empty clock fails
   both tests. Up to one additional event may guard its clock writes
   on the current mode.
3. For each clock separately, retain possible stamps when a write is
   uncertain. Reject incompatible writers and bound each threshold
   using transitions that must fire or must be skipped.
4. Execute both clocks together. If a comparison can go either way,
   split the interval at that exact age. Resume each branch with the
   earlier state intact. This accounts for a timer started, cleared or
   restarted by the other transition. An accepted event applies every
   write together. Each guard must both fire and skip in the examples.
5. Fit any additional responses with the existing [timed rules](timed.md).
   Each pair in `guard_intervals_us` describes one training execution.
   A different guard constant changes the program and needs a separate
   [proof](controller-proofs.md). Conditional writes use the existing
   `grap-controller-proof-v3` format.

The search supports up to six events, two clocks, one mode bit and
eight register writes across the event table. Clock writes stamp or
clear. It prefers fewer writes, charges one extra unit for a mode gate
and stops after the first cost level with fits. Budgets are 40,000
joint execution attempts and three million units of prefix work.
`composed.truncated` flags a budget stop. `composed.sampled` flags
a shortlist that omits fits. For wide threshold ranges Grap tries
opposite corners first and uses the lowest value on an unbounded
axis. The build limit is eight. A resolved interview identifies one
program within the certified population. Other controllers may exist.

Use `--composed` to start at this stage. In a [joint interview](joint.md),
`--expand --run` can progress from an exhausted [single-guard](guarded.md)
recovery to paired transitions with the same accepted answers and
exclusions. A contradiction or incomplete verification stops expansion.
A failed search alone cannot establish contradictory requirements.

```powershell
python -m pytest mcp-server/tests/test_composed.py mcp-server/tests/test_composed_rust.py -q
```
