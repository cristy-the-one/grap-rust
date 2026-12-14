# Which message did the ECU read?

A publisher writes a light level every 10 ms. The display checks its
inbox at 5, 45, 85, 125 ms and so on. Each write takes a fixed 1–4 ms
to arrive. At 125 ms the display uses the 110 ms sample even though the
120 ms write has arrived. **Is the display always one write behind, or
does it read from a queue?**

Both explanations fit every possible display reading from 45 ms onward.
The first poll after reset is the opportunity to tell them apart.

## Run the experiment

These synthetic captures use the [task-chain recording contract](signal-chain.md#supply-your-own-captures).
Use Python 3.11 or newer with the project's `cantools` dependency. Run
from the repository root with a fresh directory for each `--out`.
The analysis is offline.

```powershell
$p = 'examples/task-chain'
$base = @("$p/inbox-baseline.candump", '--dbc', "$p/cluster.dbc", '--signals', "$p/inboxes.json")
python scripts/learn_traces.py @base --out target/inbox-fit
```

Open `target/inbox-fit/review.html`. The [profile](../examples/task-chain/inboxes.json)
proposes five delivery policies. All five explain the two steady inputs
in the [baseline](../examples/task-chain/inbox-baseline.candump).
Grap chooses four readings before seeing any test data.

| Chain | What the receiver uses | Step response (ms) | P1 | P2 | P3 | P4 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| C1 | Latest arrival | 5–44.999 | 1 | 1 | 1 | 1 |
| C2 | One write before the latest arrival | 15–54.999 | 0 | 1 | 0 | 0 |
| C3 | Two-slot FIFO, evict oldest when full | 5–54.999 | 1 | 1 | 0 | 0 |
| C4 | Two-slot FIFO, reject newest when full | 5–114.999 | 1 | 0 | 0 | 0 |
| C5 | Latest arrival with writes 1, 4, 7, … lost | 5–54.999 | 1 | 1 | 0 | 1 |

Start a fresh run for each row below. Predicate 1 means **50 lx or
less**. For P1 hold that level from reset. For the other runs begin above
50 lx, cross the threshold once and hold through the reading. Both ends
of each window are included. All times are relative to reset.

| Run | Change input (ms) | Read Display.Night (ms) | Recorded |
| --- | --- | --- | --- |
| P2 | 10.001–30 | 45–84.999 | 1 at 46 ms |
| P3 | 30.001–40 | 45–84.999 | 0 at 46 ms |
| P4 | 70.001–80 | 85–124.999 | 0 at 86 ms |
| P1 | Start high | 5–44.999 | 1 at 6 ms |

```powershell
$steps = $base + @('--holdout', "$p/inbox-steps.candump")
python scripts/learn_traces.py @steps --out target/inbox-steps
```

The [three changes](../examples/task-chain/inbox-steps.candump) leave
C2 and C3. At 45 ms the queue contains writes from 30 and 40 ms.
C3 consumes the older one. C2 also selects 30 ms. Four new writes
arrive between polls, so both policies continue to select the second
newest write. A longer recording after startup cannot separate them.

```powershell
$startup = $steps + @('--holdout', "$p/inbox-startup.candump")
python scripts/learn_traces.py @startup --out target/inbox-startup
python scripts/learn_traces.py @startup --check target/inbox-startup
```

[Line 3](../examples/task-chain/inbox-startup.candump#L3) reads 1 at
6 ms. At the 5 ms poll the first write has arrived. C3 reads it. C2
still returns the reset value because there is no earlier write. **Only
C3 survives among these five policies.** A reset value can contradict a
measurement. It cannot count toward independent evidence for a low input.

## Account for the 50 ms reaction

In P4 the input changes at 75 ms. The FIFO explanation for
[line 20](../examples/task-chain/inbox-steps.candump#L20) gives the
following timeline.

| Time (ms) | Event |
| ---: | --- |
| 80 | First publication carrying the change |
| 85 | Display reads the 70 ms write and leaves the 80 ms write queued |
| 90 plus transfer | The 90 ms write fills the second slot |
| 100 plus transfer | The 100 ms write evicts the 80 ms write |
| 125 | Display consumes the 110 ms write and leaves the 120 ms write queued |
| 126 | Logger records 1 from a sample now 16 ms old |

The first response takes **5 ms to publish + 30 ms to reach the selected
write + 15 ms to reach the consumer**. That last interval includes 1–4 ms
in transit and a complementary 11–14 ms waiting for the poll. The logger
adds 1 ms. The queue accounts for 13 offered writes, four consumed, eight
evicted and one pending. These counts are consequences of C3. Only the
capture rows are measurements.

Try two independent alternatives against the same training data. Each
describes a different system, so use separate invocations.

```powershell
python scripts/learn_traces.py @base --holdout "$p/inbox-reject.candump" --out target/inbox-reject
python scripts/learn_traces.py @base --holdout "$p/inbox-loss.candump" --out target/inbox-loss
```

- [Rejecting new writes](../examples/task-chain/inbox-reject.candump)
  leaves C4. At 85 ms the display reads the 20 ms write, 60 ms behind
  the newest one due. The logger sees a 66 ms old sample at 86 ms.
- [Periodic loss](../examples/task-chain/inbox-loss.candump) leaves C5.
  In the second run, the 40 ms write is lost. At 45 ms the receiver uses
  the 30 ms write. At 85 ms it uses the fresh 80 ms write. A missed change
  can delay the reaction even when the eventual sample is fresh.

## Revisit the four-task chain

The [distributed execution example](signal-chain.md) identified a
10 ms sampler, 20 ms processor, 50 ms publisher and 100 ms display.
The [expanded profile](../examples/task-chain/inbox-chain.json) keeps
those clocks, the optional processor, the relay tap and the 1–40 ms
transfer range. It tries the five policies on the final link.

```powershell
$p = 'examples/task-chain'
$routes = @("$p/baseline.candump", '--dbc', "$p/cluster.dbc", '--signals', "$p/inbox-chain.json", '--holdout', "$p/with-relay.candump")
python scripts/learn_traces.py @routes --out target/inbox-routes
```

Training retains ten of twenty chains. The original relay recording
leaves two. Both require the processor and a 1–20 ms transfer. **Their
worst-case reaction times differ by 60 ms.**

| Chain | Final link | Step response (ms) | Write at 225 ms poll | Input behind that write | P4 |
| --- | --- | ---: | ---: | ---: | ---: |
| C11 | Latest | 25–124.999 | 205 ms | 200 ms | 1 |
| C19 | Lose writes 1, 4, 7, … | 25–184.999 | 155 ms | 140 ms | 0 |

Grap recommends P4. Change the input during 140.001–150 ms and read the
display during 225–324.999 ms. The [additional capture](../examples/task-chain/inbox-chain-loss.candump)
changes at 145 ms. It shows a high relay at 207 ms and a low display at
227 ms. Only C19 explains both.

```powershell
$probe = $routes + @('--holdout', "$p/inbox-chain-loss.candump")
python scripts/learn_traces.py @probe --out target/inbox-probe
python scripts/learn_traces.py @probe --check target/inbox-probe
```

The sampler first sees the change at 150 ms. The processor sees it at
162 ms. The relay publishes it at 205 ms, write number 4, which C19
loses. The display first sees the change at 325 ms using the 305 ms
write. That makes a **180 ms reaction**. The logger reads at 327 ms,
when the input sample from 300 ms is just **27 ms old**. To verify the
loss mechanism independently, match sequence numbers at the sending
and receiving ECUs.

The [counterfactual timing guide](what-if.md) reuses this step to compare
nine redesigns. One meets a 125 ms deadline while delaying some inputs
by 50 ms.

## Specify a delivery policy

Put `delivery` on the **sending stage** of a [task chain](signal-chain.md).
Give a single object or a list of alternatives. For example, the
following list compares the policies above.

```json
[
  {"kind": "latest"},
  {"kind": "lag", "writes": 1},
  {"kind": "fifo", "capacity": 2, "overflow": "drop_oldest"},
  {"kind": "fifo", "capacity": 2, "overflow": "drop_newest"},
  {"kind": "loss", "every": 3, "offset": 1}
]
```

- `latest` is the default. A poll uses the newest write that has arrived.
- `lag` selects `writes` publications before the newest one due. The
  count is a positive integer. Until that history exists the output is 0.
- `fifo` starts empty. A poll consumes at most one item in arrival order
  and holds the last value when empty. Capacity is a positive integer.
  On overflow `drop_oldest` evicts the head to admit the incoming write.
  `drop_newest` rejects the incoming write. An arrival at the exact poll
  time is processed first, even when the queue is full.
- `loss` numbers writes from zero on each link at reset. It drops a write
  when its number modulo `every` equals `offset` and otherwise uses
  `latest`. Choose integers with `every >= 2` and `0 <= offset < every`.

Every tick publishes, including repeated levels and initial zeros.
The model assumes synchronized periodic tasks, a known reset, fixed
transfer time per link and one policy per link. It cannot identify
random loss, varying network delays or arbitrary retransmissions. Loss
can even be invisible when it only affects writes that no poll would select.

## Audit the result

- Grap computes the publication number for each poll directly. Late
  observations do not require replaying all earlier messages. For an
  overloaded queue it checks the filling period before comparing a full
  repeating schedule, including any periodic loss. The
  [analysis limits](signal-chain.md#audit-the-result) still apply.
- Use `record.csv` for a blind run. `experiments.csv` includes the
  predictions and input sample times. A `reset` source means there was
  no live input yet. Source time `0` means a real sample taken at reset.
  A start-high run has equal before and after values and a change window
  of `[0, 0]`. Confirm the input from reset through the actual reading.
- In `report.json`, `inbox` records the selected write and the newest
  write due before losses. `dropped` counts overflow or periodic loss
  since reset. Replacing a latest value does not increment it.
  `pending` counts queued items after that poll. On a step path,
  `refresh_us` gives the time from the first qualifying publication to
  the one actually used, and `skipped` explains what happened to the first.
- With [pygrap built locally](instrumentation.md#build-the-python-extension),
  add `--graph` to an `--out` run. Inspect `delivers_to` for the policy,
  `same_after_startup` for the endpoint agreement time and `executes`
  for message counts on the path back to a recorded reading.
