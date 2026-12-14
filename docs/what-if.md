# Would a faster task help?

Changing the processor period from 20 ms to 10 ms saves **100 ms on
one input** and **10 ms in the worst case**. Doubling the publisher
rate also saves 100 ms on that input. On another input the faster
publisher costs a full display cycle.

Grap's `--what-if` option compares the original and proposed chains at
the **same input time**. It finds when each proposal helps, when it can
hurt and which measurements could check the prediction.

## Compare nine proposals

Use Python 3.11 or newer and the project's `cantools` dependency. These
commands run offline at the repository root. Choose a fresh directory
for each `--out`.

```powershell
$p = 'examples/task-chain'
$routes = @("$p/baseline.candump", '--dbc', "$p/cluster.dbc", '--signals', "$p/inbox-chain.json")
$routes += @('--holdout', "$p/with-relay.candump", '--what-if', "$p/what-if.json")
python scripts/learn_traces.py @routes --out target/what-if-routes

$probe = $routes + @('--holdout', "$p/inbox-chain-loss.candump")
python scripts/learn_traces.py @probe --out target/what-if-probe
python scripts/learn_traces.py @probe --check target/what-if-probe
```

The first report compares two [surviving delivery models](signal-delivery.md#revisit-the-four-task-chain).
C11 uses the latest value. C19 loses writes 1, 4, 7 and so on. Changing
the processor period has no effect on C11. On C19 the same edit can
save 100 ms.

The additional capture leaves C19. Open `target/what-if-probe/review.html`.
The original path samples every 10 ms, processes every 20 ms, publishes
every 50 ms and polls the display every 100 ms. Its slowest step takes
184.999 ms. The [example proposals](../examples/task-chain/what-if.json)
use an illustrative deadline of 125 ms.

| Change from original | Replay (ms) | Worst (ms) | Biggest saving (ms) | Biggest slowdown (ms) | Extra task ticks/s |
| --- | ---: | ---: | ---: | ---: | ---: |
| Original | 180 | 184.999 | 0 | 0 | 0 |
| Process every 10 ms | 80 | 174.999 | 100 | 0 | +50 |
| Publish every 25 ms | 80 | 164.999 | 100 | 100 | +20 |
| Render every 50 ms | 130 | 134.999 | 50 | 0 | +10 |
| Move the display phase from 25 to 15 ms | 170 | 214.999 | 10 | 90 | 0 |
| Fix the final transfer at 1 ms | 180 | 184.999 | 0 | 0 | 0 |
| Replace periodic loss with latest delivery | 80 | 124.999 | 100 | 0 | 0 |
| Bypass the processor | 80 | 174.999 | 100 | 0 | −50 |
| Publish every 25 ms and render every 50 ms | 80 | 114.999 | 100 | 50 | +30 |
| Latest delivery and render every 50 ms | 80 | 84.999 | 100 | 0 | +10 |

**The two shortlisted changes** both remove the modeled loss. Keeping
the clocks unchanged leaves just 1 µs of margin. Polling every 50 ms
as well gives 40.001 ms of margin for ten extra invocations per second.
This comparison counts task invocations. With measured service times and
traffic, [add a resource profile](resource-scheduling.md) to account for
CPU execution, frame transmission and contention. A 600 µs display job
alone can consume that 1 µs margin.

The combined publisher and display change meets the deadline too.
It misses the shortlist because some inputs now take 50 ms longer.

## Replay the 145 ms change

The [capture](../examples/task-chain/inbox-chain-loss.candump#L5) brackets
the change between 144.999 and 145 ms. For the fitted chain, processing
first sees it at 162 ms. The first publication at 205 ms is lost and the
display reacts at 325 ms. Line 13 records the result 2 ms later.

With the 10 ms processor, the first processing tick is 152 ms. The
155 ms publication survives and reaches the display before the 225 ms
poll. The model predicts an 80 ms reaction. A change at 150.001 ms misses
that opportunity and takes 174.999 ms with either processor period.
These predictions assume the other settings stay fixed.


## Test the faster publisher

Expand `publish_25ms` in the report. Repeat the same experiment with
both configurations, each time starting from reset above 50 lx. Change
to 50 lx or less once, then hold through the display reading.

| Change input (ms) | Read display (ms) | Original | Faster publisher |
| --- | --- | ---: | ---: |
| 60.001–100 | 125–224.999 | 1 | 0 |
| 140.001–200 | 225–324.999 | 0 | 1 |

For example, change the input at 75 ms and read the display at 127 ms.
Both publishers first send the new level at 105 ms. With a 50 ms
period that is write 2. With a 25 ms period it is write 4, which C19
loses. The new value reaches the 225 ms display poll instead of the
125 ms poll.

This prediction depends on losses following **write numbers**. If the
actual cause follows wall time or bus load, obtain a new capture before
relying on the proposed schedule. The tests describe a persistent step.
A pulse that ends before the read may produce another result.

## Specify your own changes

Pass a separate JSON file with `--what-if` alongside a
[chain profile](signal-chain.md#supply-your-own-captures). For example,

```json
{
  "deadline_us": 125000,
  "scenarios": {
    "process_10ms": {"process": {"period_us": 10000}},
    "new_link": {
      "publish": {"transfer_us": [1000, 4000], "delivery": {"kind": "latest"}},
      "render": {"period_us": 50000, "phase_us": 25000}
    }
  }
}
```

- Give up to 32 scenarios distinct lowercase names. Each maps existing
  task names to edits. Each proposal starts from every chain still
  possible after training and any held-out checks. An edit to a task
  absent from a route has no effect on that route.
- Supply a single integer `period_us` or `phase_us`, or both. Unspecified
  values stay fixed. If a shorter period would put the phase outside
  the new period, set the phase explicitly.
- On a sending task, supply one [delivery policy](signal-delivery.md#specify-a-delivery-policy)
  or an inclusive `transfer_us` interval, or both. An unchanged link
  retains its fitted delay range. For example, changing the display
  phase to 15 ms splits the previously indistinguishable 1–20 ms range
  at 10 ms. With C19 the two new worst cases are 174.999 and 214.999 ms.
  Grap keeps both. An explicit replacement interval permits every delay
  in that interval.
- Use `{"bypass": true}` as the sole edit to an optional task to remove
  it and its outgoing link. Verify independently that bypassing the
  computation preserves the required function.
- The optional deadline includes equality. Margin equals the deadline
  minus the largest predicted latency. The shortlist requires complete
  comparisons, some improvement on a supported chain, no slowdown for
  any remaining chain, delay or onset, and compliance with any deadline.
  A faster simulated task may still exceed a real ECU's resource budget.

## Check the reasoning

For each onset Grap computes the first output tick reacting to the
change, then traces that output back to its input sample. Any change
between the onset and that sample reaches the same tick. The two
schedules share a constant arrival difference until the earlier of
their two input samples. Grap checks both ends of each such interval
through startup and a joint repeating cycle, including periodic losses.
This avoids sampling a few convenient phases or scanning every microsecond.

- `what-if.csv` has a row per proposal, surviving chain and revised
  delay class. Signed differences are proposed minus original in
  microseconds. A negative value is earlier. The test windows are
  inclusive. A change at zero means start high. The original prediction
  is 0 for an earlier response test and 1 for a later response test.
- `report.json` retains the source digest, changed tasks, clock ticks,
  case bounds and examples under `what_if`. The fitted models, original
  worksheets and observations stay unchanged. Replays use the illustrated
  onset where a previous low is known. A proposed reaction is a prediction.
- With [pygrap built locally](instrumentation.md#build-the-python-extension),
  add `--graph` to an `--out` run. From `scenarios` in `graph-index.json`,
  follow `projects` to `ProjectedTiming`, then `uses_baseline` to a
  `TaskChain` or `replays_input` to the input frames.
- Each proposal can produce up to 256 cases. The study has a separate
  budget of 200,000 paired intervals. An incomplete comparison withholds
  the shortlist. The command's exit status still describes the original
  [evidence result](signal-chain.md#audit-the-result). Check `what_if.state`
  and the margins for the redesign decision.
