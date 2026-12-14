# Which deadline fails when the processor and bus are busy?

A display task takes 600 µs and has a 2 ms deadline. A 3 ms graphics
job can interrupt it. **At 4.2% total CPU load the display still misses
its deadline by 1.6 ms.** Moving the graphics release by 750 µs fixes
the conflict without changing the load.

This example extends the [four-task chain](signal-delivery.md#revisit-the-four-task-chain).
The captures are synthetic. Execution costs, frame lengths, priorities
and deadlines are explicit assumptions. Grap keeps the original evidence
and [timing-only predictions](what-if.md) separate from the schedule.
To have Grap choose the changes, try the [architecture search](architecture-synthesis.md)
on this same workload.

## Reproduce the comparison

Use Python 3.11 or newer with the project's `cantools` dependency. Run
from the repository root with a fresh directory for each `--out`.
The analysis works offline.

```powershell
$p = 'examples/task-chain'
$routes = @("$p/baseline.candump", '--dbc', "$p/cluster.dbc", '--signals', "$p/inbox-chain.json")
$routes += @('--holdout', "$p/with-relay.candump")
$probe = $routes + @('--holdout', "$p/inbox-chain-loss.candump")
$changes = @('--what-if', "$p/resource-changes.json")
$loadProfile = @('--resources', "$p/resources.json")
$loaded = $probe + $changes + $loadProfile
python scripts/learn_traces.py @loaded --out target/schedule
python scripts/learn_traces.py @loaded --check target/schedule
```

Open `target/schedule/review.html`. The [workload](../examples/task-chain/resources.json)
assigns the first three tasks to the gateway CPU and the last to the
panel CPU. The publisher requests a frame on `can0` when its job finishes.
The [proposals](../examples/task-chain/resource-changes.json) specify an
illustrative **125 ms end-to-end deadline**.

| Design | Worst response under load | What determines the outcome |
| --- | ---: | --- |
| Original | 185.599 ms | Exceeds the end-to-end target |
| Sample every 350 µs | — | Gateway demand reaches 112.1% |
| Process every 10 ms | 175.599 ms | Exceeds the end-to-end target |
| Publish every 25 ms | 165.599 ms | Publisher frame misses by 50 µs |
| Remove periodic loss | 125.599 ms | Display execution consumes the original 1 µs margin |
| Publish every 25 ms and render every 50 ms | 118.599 ms | Both the frame and the display job miss deadlines |
| Remove loss and render every 50 ms | 85.599 ms | Display job misses by 1.6 ms |
| Remove loss and render every 20 ms at phase 5 ms | 85.599 ms | All deadlines hold, with 39.401 ms of end-to-end margin |

These bounds include the final CPU job. They exclude the delay between
finishing that job and the logger observing it. A new delivery policy
assumes the change is achievable with the specified costs. Include any
additional traffic or processing needed to actually achieve it.

## Follow two deadline misses

**Bus contention.** The 25 ms publisher releases a job at 30 ms. Sampling
runs first, then publishing completes at 30.650 ms. A lower-priority
status frame has already started at 30.580 ms. Each 130-bit transmission
occupies 260 µs at 500,000 bit/s.

| Frame | Ready | Starts | Finishes | Response |
| --- | ---: | ---: | ---: | ---: |
| Status | 30.580 ms | 30.580 ms | 30.840 ms | 260 µs |
| Publish | 30.650 ms | 30.840 ms | 31.100 ms | 450 µs |

The publisher waits 190 µs and transmits for 260 µs. Its 400 µs frame
deadline expires at 31.050 ms. Average bus load is only 1.56%.

**CPU preemption.** With a 50 ms display period, the second release is
at 75 ms. The display runs for 250 µs before graphics takes the CPU at
75.250 ms. Graphics finishes at 78.250 ms. The remaining 350 µs of display
work finishes at 78.600 ms, past its 77 ms deadline.

If the graphics phase is adjustable, try one change to the workload.
Keep the original file for comparison.

```powershell
$workload = Get-Content -Raw -LiteralPath "$p/resources.json" | ConvertFrom-Json
$workload.background.graphics.phase_us = 76000
$workload | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath target/graphics-shift.json -Encoding utf8
$shifted = $probe + $changes + @('--resources', 'target/graphics-shift.json')
python scripts/learn_traces.py @shifted --out target/schedule-shifted
```

Now the 50 ms display finishes at 75.600 ms before graphics starts.
With periodic loss removed, both display periods meet all deadlines.
The 50 ms design uses 4.2% of the panel CPU, compared with 6% for the
20 ms design, with the same worst-case reaction time. Check that the
graphics function itself tolerates the new phase.


## Check a proposal on the bench

Grap looks for a single step and reading that separate the original and
proposed schedules **across all surviving architectures and delay classes**.
For the 20 ms design in the original workload, run both versions from
reset in a controlled test environment.

1. Begin above 50 lx. Cross to 50 lx or less during 140.001–200 ms
   and hold. Both ends of the window are included.
2. Read `Display.Night` during 225.600–325.599 ms. Expect 0 on the
   original and 1 on the proposed design.
3. For the [145 ms change](../examples/task-chain/inbox-chain-loss.candump#L6),
   the two predicted reactions under load take 180.600 and 80.600 ms.
   These are modeled completion times. Validate with fresh captures.

To retain the two delivery hypotheses, use `$routes` in place of
`$probe`. The common windows then move to 0.001–40 ms for the change
and 85.600–125.599 ms for the reading. With more hypotheses, a common
test may be impossible even if some individual cases improve.

## Describe your resources

Use [resources.json](../examples/task-chain/resources.json) as a template.
You can also run `--resources` without `--what-if` to check the original
tasks and frames alone. In that case there is no end-to-end target.

- `tasks` specifies one CPU job per named stage, including optional
  stages. Each requires `cpu`, `cost_us` and `priority`. Its period and
  phase come from the chain. Bypassing a task also removes its frame.
- `buses` maps each bus name to its positive bit rate in bits per second.
  `frames` optionally assigns a sending stage one frame with `bus`,
  `bits` and `priority`. Supply the full occupied bit count, including
  any overhead you want modeled. Service time is rounded up to whole
  microseconds. The DBC supplies signal definitions. It does not supply
  the workload.
- `background` lists other jobs. Each uses the CPU or frame fields
  above plus a positive `period_us` and a `phase_us` in
  `[0, period_us)`. Use distinct lowercase names for jobs and separate
  names for CPUs and buses. Up to 32 background jobs and 32 buses are
  supported.
- All times and priorities are integers. Costs and lengths are positive.
  Lower nonnegative priorities run first. Priorities must be unique
  within each resource. Jobs of one stream run in release order.
- Every job can specify a positive relative `deadline_us`. Omit it
  to use that job's period, including a revised period. The frame
  deadline starts when the CPU requests transmission. A background
  deadline starts at its periodic release. Completing exactly on the
  deadline passes. Late jobs continue executing.

## Interpret the proof

Each CPU is one preemptive core. An active frame runs to completion.
When a resource becomes free, all simultaneous releases compete before
the next dispatch. Each task latches its input at periodic release, even
if it has to wait to execute. The last job's completion makes the output
visible. The schedule starts empty at reset.

For each intermediate write the receiver waits until **both** the
nominal delivery time (task release plus `transfer_us`) and physical
completion (CPU plus any queued frame) have passed. This assumes a
planned earliest handoff. If service is already complete at that time,
there is no extra charge. A coincident completion is visible to a poll.
The original delay classes still apply because every nominal arrival
within a class first qualifies at the same poll. FIFO, fixed lag and
[periodic loss](signal-delivery.md#specify-a-delivery-policy) apply to
the resulting writes. Lost frames still consume bus time.

Grap rejects demand above 100% using exact fractions. Below or at
capacity it advances between releases, completions and cycle boundaries.
It compares time-relative state at the same clock phase, including
remaining work, queues, pending deliveries, signal ancestry and the
loss pattern. Only a repeated state establishes the periodic tail.
Startup is included. Each proposal is compared with the scheduled
original at identical input onsets.

- `resources.csv` lists the original and each explicit proposal by case, job, deadline and worst
  response. The interference column accounts for other work while
  that job was pending. A case number matches its row within the
  corresponding proposal in `what-if.csv`.
- `report.json` keeps assumptions, digest, schedules, comparisons and
  tests under `resources`. The HTML shows up to eight distinct misses
  with the last 24 service intervals of each. With [pygrap built locally](instrumentation.md#build-the-python-extension),
  add `--graph` and follow `scheduled_as`, `schedules` and `delayed_by`
  from a chain or change.
- A proposal must pass every local deadline and any end-to-end target,
  improve a supported chain and never delay a matched onset. The
  200,000-unit scheduling budget covers event advances, saved state
  and paired intervals. Exhaustion withholds the shortlist. A separate
  200,000-window budget limits common test search. Check `resources.state`
  and individual outcomes. The command's exit code still describes the
  fitted evidence unless you also request `--synthesize`, which reports
  whether the search found a design.
- Results are conditional on fixed service times and the stated
  priorities and phases. They do not bound arbitrary jitter, execution
  time variation, context switching, retransmissions, locks or unmodeled
  work. Measure those effects before applying a prediction to hardware.
