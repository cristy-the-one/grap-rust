# Which schedule meets the deadline with the least change?

The display can take **185.599 ms** to react under load. The target is
**125 ms**, and the publisher still loses one in three messages. Which
periods, phases, priorities and CPU assignments will work?

Grap finds **15 feasible designs out of 288** in this synthetic example.
Three tie for first place. All three publish every 20 ms and render every
50 ms. The third edit resolves a conflict between rendering and graphics.

| Design | Third edit | Total CPU time | Worst response | Margin |
| --- | --- | ---: | ---: | ---: |
| D166 | Move graphics from 75.25 to 76 ms after reset | 207 ms/s | 105.599 ms | 19.401 ms |
| D167 | Raise render priority from 2 to 0 | 207 ms/s | 105.599 ms | 19.401 ms |
| D201 | Assign render to the spare panel CPU | 207 ms/s | 105.599 ms | 19.401 ms |

All three use 18.2 ms of bus time per second. D166 wins by grid order.
If graphics must stay fixed, D167 and D201 give concrete alternatives.
Check that moving a release, changing a priority or using another core
is acceptable for the rest of the system.

The tie breaks when rendering and graphics take longer. The
[workload comparison](uncertainty.md#compare-workloads) checks all 288
designs under three profiles, explains where D166 and D167 fail, and
exports D201 for replay under each profile.

## Run and replay

From the repository root, use Python 3.11 or newer with the project's
`cantools` dependency. Choose a fresh directory for each `--out`.

```powershell
$p = 'examples/task-chain'
$routes = @("$p/baseline.candump", '--dbc', "$p/cluster.dbc", '--signals', "$p/inbox-chain.json")
$routes += @('--holdout', "$p/with-relay.candump")
$probe = $routes + @('--holdout', "$p/inbox-chain-loss.candump")
$loaded = $probe + @('--resources', "$p/resources.json")
$search = $loaded + @('--synthesize', "$p/synthesize.json")
python scripts/learn_traces.py @search --out target/architecture
python scripts/learn_traces.py @search --check target/architecture
python scripts/learn_traces.py @loaded --synthesize target/architecture/chosen-design.json --out target/pinned
```

Open `target/architecture/review.html`. The [chain](../examples/task-chain/inbox-chain.json)
and captures establish the surviving timing hypotheses. The
[workload](../examples/task-chain/resources.json) supplies execution
costs and traffic. The [search file](../examples/task-chain/synthesize.json)
specifies the allowed changes. The single-design replay uses the same
inputs and reproduces the selected schedule and test. Design IDs start
at D1 in each new grid. Use `--check` with the full grid to reproduce
the ranking and the rejected designs.

## Understand the recommendation

Grap looks up three other combinations in the grid, each restoring one
original setting while keeping the other changes in D166.

| Restore only | Search row | Consequence |
| --- | --- | --- |
| Publish every 50 ms | D22 | Worst response increases to 135.599 ms |
| Render every 100 ms | D154 | Worst response increases to 145.599 ms |
| Graphics phase of 75.25 ms | D165 | Rendering misses its 2 ms deadline by 1.6 ms |

In D166, rendering finishes at 75.600 ms before graphics starts at
76 ms. The [preemption timeline](resource-scheduling.md#follow-two-deadline-misses)
explains D165. A restoration is shown only when the original setting
is unambiguous and the corresponding combination was tested.

To see when another setting changes the effect of an edit, run the
[decision review](decision-checks.md#find-interactions-in-an-existing-schedule)
on the generated report. Four designs show why the graphics phase matters
at render priority 2 and leaves feasibility unchanged at priority 0.

D166 uses 16.5% of the gateway CPU, 4.2% of the panel CPU and 1.82% of
the bus. Across input onsets it saves between 0 and 150 ms. Checking
only the longest response would miss **23 designs** that delay at least
one matched input after passing the preceding checks. D157, for example,
delays a step at reset by 30 ms.

**To favor latency**, move `worst_us` to the front of `minimize`.

```powershell
$spec = Get-Content -Raw -LiteralPath "$p/synthesize.json" | ConvertFrom-Json
$spec.minimize = @('worst_us', 'edits', 'cpu_us_per_s', 'bus_us_per_s')
$spec | ConvertTo-Json -Depth 7 | Set-Content -LiteralPath target/fastest.json -Encoding utf8
python scripts/learn_traces.py @loaded --synthesize target/fastest.json --out target/fastest
```

D169 publishes and renders every 20 ms, sets the render phase to
5 ms and leaves graphics alone. The bound falls to **65.599 ms**.
That saves 40 ms of worst-case latency at the cost of 18 ms/s more CPU
time. Panel utilization reaches its 6% cap. Bus demand stays the same.

## Check the result on the bench

Run the original and D166 separately from reset. Begin above 50 lx,
cross to 50 lx or less during **140.001–160 ms** and hold. Read
`Display.Night` during **225.600–325.599 ms**. Expect 0 on the original
and 1 on D166. Times are relative to reset, including both endpoints.
Allow for measurement precision when choosing a time inside each window.

To keep the delivery policy unresolved, omit the second holdout.

```powershell
$uncertain = $routes + @('--resources', "$p/resources.json", '--synthesize', "$p/synthesize.json")
python scripts/learn_traces.py @uncertain --out target/uncertain
```

Both C11 and C19 survive. The same choice passes for both, over four
cases. The common test now needs an earlier change at **0.001–40 ms**
and a reading at **75.600–125.599 ms**. A common test may be unavailable
even when all deadlines hold.

## Specify the design space

`--synthesize FILE` requires `--resources` and a DBC chain profile.
A minimal search can vary just one setting.

```json
{
  "deadline_us": 150000,
  "tasks": {"publish": {"period_us": [50000, 20000]}}
}
```

Each field is an ordered list of distinct choices. Integer fields can
also use an inclusive range such as `{"from": 5000, "through": 25000, "step": 10000}`.
Omitted fields keep their values in each original model. Include the
original value explicitly when keeping it should be an option.

| Section | Key in the workload | Searchable fields |
| --- | --- | --- |
| `tasks` | Stage name | `period_us`, `phase_us`, `cpu`, `priority` |
| `frames` | Sending stage with an existing frame | `bus`, `priority` |
| `background` | Background job or frame name | `phase_us`, `priority` |

- A new CPU name asserts that another core is available with the same
  execution costs. Include competing work on that core in the workload.
  Each bus must have a declared bit rate. Moving a frame recalculates
  transmission time from its occupied bits. The sender sets its period.
- A phase must be nonnegative and smaller than its period. Lower numbers
  have higher priority. Priorities must be distinct on each resource.
  Explicit relative deadlines stay fixed. Implicit ones track the period.
- `deadline_us` is the required positive end-to-end limit, including
  the final CPU job. `max_load_pct` optionally caps each named CPU or bus
  from 0 to 100. Unspecified devices have a 100% limit. Equality passes.
- `max_regression_us` defaults to 0. For every input onset, compare
  the selected and original completion times under load on the same
  chain. A positive integer allows that much extra delay. Use `null`
  to remove this constraint, for example to recover from an overloaded
  original with no bounded comparison.
- `minimize` orders objectives by importance. Each successive objective
  breaks ties on the preceding ones. The default order is `edits`,
  `worst_us`, `cpu_us_per_s`, `bus_us_per_s`. An explicit list may omit
  objectives. The example prefers lower CPU demand before shorter latency.
  Edits count changed fields. CPU and bus time each sum across devices,
  including background work. Grap takes the worst value of **each**
  objective across surviving cases and ranks demand with exact fractions.
- Grid order breaks remaining ties. The section order is tasks, frames,
  background, then names and fields alphabetically within their parents.
  The last field varies fastest. The Pareto frontier groups equal scores
  that no other feasible score improves without worsening another objective.

## Scope of the result

Grap requires a supported chain and checks every remaining possibility,
including unresolved ones. It partitions transfer ranges again at the
new receiver polls. Each accepted design covers startup and a repeating
tail under the [fixed scheduling assumptions](resource-scheduling.md#interpret-the-proof).
Rejected designs retain their first failing check. The original task
path, delivery policies, delay ranges and job costs stay fixed.
`--what-if` can run alongside the search to evaluate separate hand-written
proposals. Those proposals and their deadlines do not seed the search.

The search covers at most 4,096 combinations, 256 values per field,
256 route and delay cases per design and 65,536 paired cases overall.
A shared budget of 2,000,000 covers scheduling events, stored state and
paired intervals. A separate 200,000-unit budget covers the bench test.
Exhausting the latter affects only the test. A partial design search
withholds the recommendation. If a limit intervenes, narrow the grid or
collect another measurement to reduce ambiguity.

- `designs.csv` lists each evaluated combination, its settings and either
  the first failure or its metrics, frontier group and selection status.
  `report.json` includes the search file digest, each rejection witness
  and the selected schedules under `synthesis`. The optional
  `chosen-design.json` pins the selected fields.
- With [pygrap installed](instrumentation.md#build-the-python-extension),
  add `--graph` to a new run. From `graph-index.json` follow `search`
  through `selects`, `scheduled_as` and `uses_baseline` to the fitted
  chain. Follow `reverts_to` and `fails_for` to inspect a failed restoration.
- With `--synthesize`, exit status 0 means a design was selected. Status
  1 covers `infeasible`, `limited` and `unavailable`. Status 2 indicates
  invalid input, an output error or a failed reproduction check.

The result is conditional on the supplied grid and workload. Verify
execution times, release jitter, resource availability and communication
costs on the intended hardware before changing a deployed system.
