# grap

**A Rust-native, read-optimized knowledge graph engine for interconnected text documents.**

Search for a passage, follow typed relationships in either direction and inspect
the evidence behind each hit. The same Rust engine handles local and sharded
graphs, including paths that cross shards.

## Start here for automotive

[Run the lamp example](docs/wiki-to-reqif.md) to turn a wiki page into ReqIF, link its
requirements to a DBC and check coverage against a CTest report. You can do all three
offline. The [first real run](docs/runbook-first-real-run.md) covers private inputs,
local model qualification and test generation.

In a Python 3.11+ virtual environment with Rust installed, run these from the checkout.

```powershell
python -m pip install maturin
maturin develop --manifest-path crates/pygrap/Cargo.toml --release
python -m pip install -r scripts/requirements.txt
python -m pip install --no-deps -e mcp-server
```

`pygrap` comes from this checkout. For parallel tests, install `pytest` and
`pytest-xdist`, then run `python -m pytest mcp-server/tests -q -n auto`.
Use `-n 4` on a machine with limited RAM.

## Choose a workflow

Start with the [Rust quick start](#quick-start) or [Python bindings](#python-bindings-pygrap)
to embed the graph. For an engineering question, choose the evidence you have.

| What you have | What you want to find out | Start here |
| --- | --- | --- |
| A graph or a failed case | Which paths explain a match? | [Trace search results](#trace-search-results) |
| A requirement and execution logs | Which behavior did the tests actually check? | [Check execution evidence](#check-execution-evidence) |
| A code change | Which tests would catch a regression? | [Assess test effectiveness](#assess-test-effectiveness) |
| A partial specification | What rule or state is missing? | [Infer controller behavior](#infer-controller-behavior) |
| Timed measurements | Which inputs, hidden conditions or tasks explain a response? | [Learn from recordings](#learn-from-recordings) |
| A candidate design | Which changes meet the deadline under load? | [Compare schedules](#compare-schedules) |
| Competing explanations | Which measurement would change the decision? | [Plan experiments](#plan-experiments) |
| A verified controller and new runs | Did behavior change, and when? | [Track changes](docs/learning-under-change.md) |

## Trace search results

**Try a traceability question** with `cargo run --example traceability`.
Which tests verify a 300 ms heartbeat requirement? The example finds the
299 ms and 300 ms cases and excludes a note that merely mentions the requirement.
It uses synthetic data and runs without a model or a service.

The [retrieval guide](docs/retrieval.md) covers Rust, Python, the CLI and MCP,
including ranking changes and the limits of sharded text scoring.

**Follow a failed case** through [Crab Cage runs](docs/crab-cage-memory.md).
Search by expected or actual output, find other attempts that failed the
same case and export recurring counterexamples from the journal.

## Check execution evidence

**Inspect test results** with the [evidence guide](docs/evidence.md).
Trace one requirement through test definitions to CI results, compare cached
and executed runs, or inspect a signal across separate AUTOSAR configurations.

**Draft checks from requirements** with
`python scripts/trace_evidence.py examples/requirements.txt --discover --requirement BUS-01`.
The [discovery guide](docs/evidence.md#discover-candidate-checks) shows how to
review guard combinations, probe numeric limits and compare inputs with test runs.
The plain text example needs only Python 3.11 or newer.

**Find disagreements** with the [contradiction review](docs/evidence.md#look-for-contradictions).
Compare a requirement's numeric rule with a Rust setter, a pytest assertion
and any recorded outcome at the same input. Inspect the specific values and
source lines behind each finding.

**Replay the heartbeat tests** with
`python scripts/trace_evidence.py examples/heartbeat-events.json --temporal --profile examples/heartbeat-rules.json`.
See the exact events that distinguish 299 ms from 300 ms. The
[temporal guide](docs/temporal.md) also shows how to record a Rust run, inject
five faults, and review FIFO, timing, task ownership and pool recovery.

**Generate probes for missing observations** with the
[instrumentation guide](docs/instrumentation.md). Build an instrumented copy
of a Rust controller, replay its warning or queue behavior, and use the result
to decide what to record next. A verified ZIP can also produce a source-linked
capture plan and a pytest collector for supported timing and concurrency tests.

**Follow a task across workers** with the [causal replay guide](docs/causal.md).
The three-thread example shows how two channel transfers establish a wrong-engine
dispatch. Leave out one transfer and Grap identifies the missing evidence.

## Assess test effectiveness

**Generate a failing test** with the [guided search walkthrough](docs/guided-search.md).
The watchdog passes its smoke test. Grap tries new heartbeat histories, finds
an early warning after rearming and reduces the failure to six calls. Replay
those calls against a corrected controller with `--regress`.

**Measure which defects your tests catch** with [mutation testing](docs/mutation-testing.md).
The link monitor's smoke test detects three of six source changes. Generated
histories catch two more. Compare the remaining warning change with an explicit
post-disarm rule, then save the two histories that detect all six changes.

**Trace a change across a Cargo project** with the [impact guide](docs/cargo-impact.md).
Start at a Git change or a Rust source line. Follow callers to requirements
and test definitions, check which paths execute, then measure which tests
detect altered behavior. The walkthrough uses Grap's own ranking code.

**Catch a weaker test on a green build** with the
[verification regression guide](docs/verification-regressions.md). Replace a
numerical assertion with a finiteness check. The tests pass, yet two edits
that used to fail now pass on the fusion path. Inspect the old assertion
alongside the two new runs, or compare saved runs without rebuilding.

**Recover a lost assertion** with the [verification repair guide](docs/verification-repair.md).
Grap builds a focused Rust test from the earlier fixture and checks it
against the current implementation and the escaped edits. A repeated failure
on the original build gets a separate report for investigation.

**Challenge a requirement with no earlier test** using [executable laws](docs/executable-laws.md).
Grap derives expected scores from fractions and checks how results change
when the inputs are rearranged. The first run exposed a real search error.
Three tied candidates could return the wrong winner on a one-result page.
The same workflow checks integer limits on a Rust library with an empty test list.

Try the [model that exposed a stale text index](docs/state-machines.md#the-snapshot-failure-in-grap)
in Grap. A four-event replay showed how a graph containing `beta` could
return a hit for `alpha` instead.

## Infer controller behavior

**Reduce a stateful failure to a replayable test** with the
[state machine guide](docs/state-machines.md). Start with a timer that warns
early after a restart. Use [state diagnosis](docs/diagnosis.md) to trace
the stale pulse to its last assignment and compare potential resets across
all 81 histories. [Ask what happens while disarmed](docs/distinguish.md)
to find the single sample time that separates two passing fixes in this experiment.
Then [test the proposed answer across histories and delays](docs/generalize.md).
The timer shows why a reset that passes one extra case can still warn while off.

**Infer a smaller controller** with [state synthesis](docs/synthesis.md).
Grap learns a timestamp rule from timed histories, compiles competing Rust
implementations and checks each twice. Two designs pass all 185 cases.
A pulse before the first arm reveals the next unanswered question.

**Check every modeled history** with [controller proofs](docs/controller-proofs.md).
In a sparser model, 81 passing cases hide failures at events 62 and 92.
Grap replays both on compiled Rust, refines its search, then emits a
certificate for the next design. Restoring one missing timing boundary
shows exactly where that guarantee ends.

**Find missing requirements** with [specification adequacy](docs/specification-adequacy.md).
Six certified timers disagree outside the sparse table. Grap rediscovers
the missing 99 µs boundary and finds four questions that separate all 15
pairs. Compare their answers with the original build and try a proposed
answer in a separate suite.

**Decide one requirement at a time** in a [requirements interview](docs/interview.md).
Answer a question, exclude an inadmissible sequence or pause. Grap checks
the updated laws and asks the next question using newly certified designs.
Saying the timer should stay quiet at startup leads to a question about
early pulses. Requiring a warning leads to a question about time zero.

**Turn answers into candidate rules** with [requirement induction](docs/induction.md).
Four quiet answers support a rule about sampling while disarmed. They
still allow two timers that warn after 11 µs and 100 µs respectively.
Grap builds both, finds where they disagree and tests the boundaries on Rust.

**Find the deadline** with a [deadline interview](docs/deadlines.md).
The same timer logic admits 90 integer cutoffs. A sample 55 µs after arming
splits them 45 to 45. Grap can identify any one of them in at most seven
binary answers and show when an excluded delay makes that impossible.

**Infer structure and timing together** with a [joint interview](docs/joint.md).
One sample after disarming can rule out a state update and narrow two
deadlines. Grap distinguishes all 539 programs in the sparse timer example
in nine or ten answers, then finds a smallest set of answers to keep.

**Recover from an unexpected answer** with [`--joint` and `--recover`](docs/recovery.md).
An answer outside every prediction can reveal a missing controller
structure. Grap searches again, checks for contradictory requirements and
can isolate the histories that its controller models cannot express.

**Learn independent clocks and mode-dependent deadlines** with
[`--timed` or `--expand`](docs/timed.md). A feed resets silence while
session time keeps running. On the restart timer, three histories that
defeat a single threshold lead to 4,050 programs that Grap can distinguish
in at most 13 questions.

**Discover when an event changes state** with [guarded updates](docs/guarded.md).
A timer acknowledges every feed identically. Grap asks when it expires
to tell which feeds actually restarted it. A reset can depend on elapsed
time, a mode bit or the order of two timestamps.

**Learn qualification and recovery together** with [paired timed transitions](docs/composed.md).
Grap finds six ways to satisfy the fault monitor's 139 histories. Three
questions distinguish a 5 µs qualification delay and a 7 µs recovery
delay. A second example learns a relay cycle in which each transition
starts the other timer.

**Discover states that a controller never reports** with
[hidden-state inference](docs/hidden.md). The first two missed frames
both return zero. One more miss reveals how much history matters.
Grap learns a five-state link watcher, checks ten pairs of histories
that force those states apart and asks two questions about recovery.

## Learn from recordings

**Learn from recordings without a specification** with the
[trace learning guide](docs/learn-traces.md). Eleven runs leave three
possible recovery thresholds. Grap proposes two experiments before it
sees the held-out CAN capture. Inspect the two frames that select
50,000 µs, export the Rust controllers, or trace a contradictory
observation back to the original rows. The core workflow needs only Python.

**Discover hidden variables** with the
[context search](docs/hidden-variables.md). A queue defers some jobs after
two retries. Economy mode and backlog predict the same outcomes until
Grap proposes changing one of them alone. See which measurement survives
the test, or find the fewest possible startup modes when identical input
histories produce different answers.

**Compare signals carried by different CAN messages** with
[asynchronous signal analysis](docs/signal-delays.md). Ambient light
and lamp status initially agree, leaving four possible rules for display
night mode. Grap proposes two experiments, checks the held-out frames
and shows which samples constrain the delay. A missing frame can leave
an explanation unresolved.

**Find out what a controller remembers** from
[asynchronous CAN recordings](docs/signal-memory.md). A display activates
after 500 ms in low light. Interrupt the darkness for one cycle and
observe whether the count restarts. Grap searches for a shortest input
sequence, highlights which readings matter and traces the remaining
release thresholds back to measured brightness values.

**Infer the task clock** when the period and phase are unknown. A
[CAN timing example](docs/signal-clock.md) shows why a 50 ms task and a
100 ms task can look identical. Grap proposes a pulse that separates
them, checks it against independent captures and shows the remaining
period and phase combinations at different jitter limits.

**Reconstruct a signal path across ECUs** with the
[distributed execution guide](docs/signal-chain.md). The same display
readings fit a direct path and a path with a 20 ms processing task.
Grap finds a relay measurement that separates them, traces the input
sample behind each result and shows where a 124.999 ms delay accumulates.

**Find out which message an ECU read** with the
[delivery policy guide](docs/signal-delivery.md). Compare latest values,
stale reads, FIFO overflow and periodic message loss. Two policies agree
forever after 45 ms. One reading at 6 ms after reset separates them.

## Compare schedules

**Test a redesign against the same input** with the
[counterfactual timing guide](docs/what-if.md). Halving a task period
saves 100 ms on one recorded step and only 10 ms in the worst case.
Grap checks each surviving chain and gives a test for any slowdown.

**Check CPU and bus contention** with the [resource scheduling guide](docs/resource-scheduling.md).
A display job misses its deadline at just 4.2% processor load. Moving
one competing job by 750 µs restores the deadline with the same load.
Grap traces the interruption and compares seven design changes.

**Find a schedule that meets a deadline** with the
[architecture synthesis guide](docs/architecture-synthesis.md). Grap checks
288 combinations of periods, phases, priorities and CPU assignments.
Fifteen meet the 125 ms target under load. The review shows what each
edit fixes and how much CPU time a faster response would cost.

## Plan experiments

**Run an [autonomous investigation](docs/autonomous-investigation.md).**
Give Grap a question, a budget and access to measurements. It chooses
one test at a time, saves each forecast and revises the explanation
when an observation rules out every candidate. Pause for a reading
or replay the whole investigation from its journal.

**Invent a [new experiment](docs/experiment-invention.md)** when the
listed cases cannot distinguish two explanations. Give Grap the inputs
it can change and the cost of each trial. Try separating temperature
from station in a parcel sorter or locating a cache hit turning into
a miss between 42 and 43 ms.

**Learn [what a system remembers](docs/active-identification.md).**
Start with the inputs you can send after reset. Grap chooses sequences
to try and finds histories that change the next response. The queue
example uncovers a two-retry rule and exports a Rust controller with
a certificate that states exactly which assumptions it needs.

**Test [what survives a restart](docs/imperfect-resets.md).** Grap can
compare the same follow-up after different histories, allow for faulty
recordings and find a low-cost way back to the initial state. If there
is no reliable way to initialize the system, it can look for a
counterexample inside continuous recordings.

**Find [when behavior changed](docs/learning-under-change.md).** Compare
new measurements with a verified controller. A missed prediction can
expose a gap in the original model. If the same timed inputs now require
different answers, Grap locates the possible changes and starts a new
study using the runs that every minimum-change explanation assigns to
the final interval.

**Test [why the behavior changed](docs/explaining-change.md).** Did the
queue advance farther on a retry, or did its response to a submission
change? Grap finds edits that fit the timeline, invents trials to
separate them and shows when an independent preparation is needed.

**Check whether an answer changes for the right reason** with the
[decision review](docs/decision-checks.md). Compare one input at a time,
find the conditions that reverse a result and choose the least costly
measurements that settle a disagreement. Try a release policy, a parcel
sorter or an existing schedule. The [paired experiment](docs/geometric-reasoner-review.md#what-the-method-caught-in-grap)
also exposes a missing retrieval filter even when all original queries pass.

**Find out how much evidence a conclusion needs** with the
[uncertainty guide](docs/uncertainty.md). Allow for imprecise measurements
and faulty sources, find the cheapest next test and see which readings
would have to be wrong to reverse a prediction. In the scheduling example,
8 of 288 designs meet the limits under all three workloads.

**Investigate a result that no model explains** with the
[missing conditions guide](docs/missing-conditions.md). Grap proposes
small rule changes and chooses a test to distinguish them. Follow a
parcel through two rounds of experiments, including one that rules
out every initial explanation.

## Architecture and project history

Its architecture starts with [`core_graph_design.md`](./core_graph_design.md).
The current [engine contracts and measured improvements](docs/engine-improvement-2026-09.md)
describe the implemented behavior and where it has evolved beyond that prototype.
The [architecture simplification report](docs/simplification-implementation-2026-09.md)
documents the shared application service, accurate gap-check contracts, and measured
checkpoint improvements. PageRank ranking is opt-in in Rust and Python.
The [Romanian legal statement path](docs/legal-rules-2026-09.md) preserves source
wording and context, uses LLMs for classification, resolves explicit definitions
within each source, and exports receipt-backed Rust graph snapshots. The report
includes complete-document trials and remaining semantic limitations.
The [corpus-scale legal-first workflow](docs/corpus-scale-workflow-2026-09.md)
adds bounded resumable labeling, explicit review queues, source-preserving TSV
tables and compact context storage, with measured throughput and quality limits.
[Large-act extraction now resumes from durable batch checkpoints](docs/legal-resume-2026-09.md),
with a complete-document publication gate and a tested local model context profile.
The [semantic evaluation](docs/legal-semantics-2026-09.md) measures complete subjects
and rule types separately from exact text preservation; extraction now uses literal
subject phrases instead of model-generated token positions.
The latest fixes distinguish applicability exclusions from prohibitions and correct
subjects after predicates, passing all 23 targeted real-source reference cases.
The [legal source review workbench](docs/legal-review-workbench.md) now lets a human
review a reproducible corpus sample, record corrections and missed rules, and export
source-backed review history. It reports reviewed evidence separately from extraction coverage.
The [automatic vocabulary discovery](docs/automatic-legal-vocabulary.md) classifies
KEE source mentions, proposes relation normalization and shows source-backed schema
candidates. Runs resume from cached model decisions; unresolved meanings stay visible.
[Qualified legal rules](docs/qualified-legal-rules.md) automatically preserve full
source statements, conditions and exceptions through KEE extraction and filtering.

[Statement-preserving KEE chunking](docs/statement-chunking.md) is available for new
extraction workspaces, with measured source coverage and explicit forced-cut counts.

## Why grap?

Most graph libraries are either:

- General-purpose property graphs (too slow for heavy text traversal), or
- Vector / embedding stores (lose the explicit relationship semantics).

grap is different:

- **O(1) property-mask checks** — every edge carries a 64-bit property mask. Traversal skips edges and outgoing expansions that cannot satisfy required properties before inspecting property values.
- **Hot topology + cold blobs** — adjacency and masks live in RAM; full text lives in a separate `BlobStore` (chunked or memory-mapped).
- **BM25 seed selection** — text search finds high-quality starting points; the graph traversal then expands from them using strength and property filters.
- **Ghost edges for sharding** — consistent hashing + transparent cross-shard "ghost" references let a logical graph span many shards with automatic distributed traversal and rebalancing.

## Quick Start

Add to your `Cargo.toml`:

```toml
[dependencies]
grap = { version = "0.1", features = ["fulltext"] }
```

```rust
use grap::{FusionWeights, IndexedKnowledgeGraph, PropertyValue};

fn main() {
    let mut g = IndexedKnowledgeGraph::new();

    let topic = g.graph.properties.register("topic");
    let confidence = g.graph.properties.register("confidence");

    let rust = g.add_node("Rust guarantees memory safety without garbage collection.", Some("Rust"), None);
    let ownership = g.add_node("Every value has exactly one owner.", Some("Ownership"), None);

    g.add_edge(rust, ownership, 0.95, vec![
        (topic, PropertyValue::Label("memory_safety".into())),
        (confidence, PropertyValue::Float(0.98)),
    ]);

    // Hybrid search: text relevance + graph strength
    let results = g.search_and_traverse(
        "memory safety",
        5,                                    // max seeds from BM25
        &["topic"],                           // required properties (bitmask filtered)
        0.6,                                  // min strength
        3,                                    // max depth
        20,                                   // max results
        FusionWeights { text: 0.6, graph: 0.4, ..Default::default() },
    );

    for r in results {
        println!("{} (fused={:.3})", r.text, r.fused_score);
    }
}
```

### Try the Holistic Demo

The most impressive way to see what `grap` can do is the Python-driven interactive demo:

```bash
# Build the CLI + install Python helpers (one time)
cargo build --release --bin grap-cli --features "fulltext,sharding"
pip install -r demo/python/requirements.txt

# Run the full story (ingestion → search → live vacuum → persistence)
python -m demo.python.interactive_demo --graph-dir demo-graph --reset --merge-policy 3
```

See [`DEMO.md`](./DEMO.md) for a complete guide, including visualization and how to run the demo in non-interactive mode.

You can also explore individual tools:

```bash
python -m demo.python.stats   --graph-dir demo-graph --segments
python -m demo.python.query   --graph-dir demo-graph "ownership" --traverse
python -m demo.python.ingest  --input ./my-docs --graph-dir demo-graph
python -m demo.python.visualize --graph-dir demo-graph --output graph.dot
```

To experience real background tiered merging during the demo, use `--merge-policy`:

```bash
python -m demo.python.interactive_demo --graph-dir demo-graph --reset --merge-policy 3
```

Smaller pure-Rust examples:

```bash
cargo run --example demo
cargo run --example hybrid_search
cargo run --example on_disk_persistence --features "fulltext,sharding"
```

## Python Bindings (`pygrap`)

For most real-world work, exploration, and production pipelines we recommend the Python bindings.

They give you the full power of the engine (hybrid text + vector + graph search, rich property-weighted traversal, on-disk persistence, sharding) with a pleasant Python surface.

### Quick Install (from source)

```bash
pip install maturin
maturin develop --manifest-path crates/pygrap/Cargo.toml --release
```

See the detailed instructions in [`crates/pygrap/README.md`](crates/pygrap/README.md).

### Drop-in Templates

Ready-to-use production-oriented templates for ingesting your own documents:

- [`templates/pygrap-arbitrary-data/`](templates/pygrap-arbitrary-data/) — Recursive ingestion, chunking, embeddings, hybrid search, Docker support
- [`templates/pygrap-arbitrary-data-extended/`](templates/pygrap-arbitrary-data-extended/) — Adds YAML frontmatter parsing + edge properties + `--require` filtering

### Real-World Example: Romanian Legal Citation Network

The [`real-data-law-ro/`](real-data-law-ro/) folder contains a complete Phase 1 demonstration:

- ~2,092 Romanian legal acts ingested as nodes with embeddings
- Two-pass citation extraction (regex over `text_complet`)
- Directed "cites" graph with properties on edges
- Interactive explorer using `search_and_traverse_hybrid` + `traverse_by_relation` / `predecessors_by_relation`

```bash
cd real-data-law-ro
python ingest.py
python query.py
```

This is currently the best end-to-end showcase of what the engine + Python surface can do.

## Feature Flags

| Feature     | Description                                                                 | Brings in                  |
|-------------|-----------------------------------------------------------------------------|----------------------------|
| `fulltext`  | Compatibility flag; text indexes and hybrid fusion are always available    | —                          |
| `mmap`      | Real memory-mapped blob store (zero-copy reads)                             | `memmap2`, `crc32fast`     |
| `sharding`  | Compatibility flag; sharding types are always available                    | —                          |

The segmented on-disk text index (WAL, tiered merging, incremental vacuum, background workers, `save_to_dir`/`load_from_dir` with automatic backend detection) is **always available** — no extra feature flag is required.

All features are additive. Core graph + property bitmasks + traversal work with no features.

```toml
grap = { version = "0.1", features = ["fulltext", "sharding"] }
```

## The Three Main APIs

For a concrete offline consumer, [Crab Cage search memory](docs/crab-cage-memory.md)
indexes recorded Rust candidates and links shared diagnostics, without joining
the compiler or scoring loop. Run `cargo run --example crab_memory -- RUN_DIRECTORY QUERY`.

The engine owns index consistency, traversal, and ranking. Python and MCP expose
those operations; extraction and lifecycle workflows build on them. For a focused
development loop, run `cargo test -p grap` and
`cargo bench --bench engine_workloads`; see [benchmark notes](benches/README.md).

For local LLM ontology extraction, see the [installed-model comparison and
measured configuration](docs/local-models-and-performance-2026-09.md), including
optional structured generation, source evidence, and incremental refresh behavior.
The [real Romanian-law evaluation](docs/real-law-evaluation-2026-09.md) records the
full-corpus citation graph, identity fixes, semantic limitations and legal-knowledge
product direction.

### 1. `KnowledgeGraph` (always available)

The low-level arena-based graph.

- `add_node(text, label) -> NodeId`
- `add_edge(from, to, strength, properties)`
- `QueryBuilder` + `search_and_traverse` with property masks and strength pruning
- `save_to_disk` / `load_from_disk`

### 2. `IndexedKnowledgeGraph` (always available)

Wraps `KnowledgeGraph` with an incremental BM25 index.

- `search("phrase")` → ranked text results
- `phrase_search("exact phrase", max_gap, k)`
- `search_and_traverse(...)` with `FusionWeights` blending text score and graph strength

`IndexedKnowledgeGraph` supports a persistent segmented on-disk backend out of the box:

```rust
let mut g = IndexedKnowledgeGraph::new_on_disk();
// ... add nodes ...
g.save_to_dir("my-index/")?;
let g2 = IndexedKnowledgeGraph::load_from_dir("my-index/")?;
```

The on-disk backend supports incremental vacuum, background merge workers, per-segment statistics (`SegmentInfo`), and automatic detection on load.

### 3. `ShardedGraph` (always available)

High-level facade over a multi-shard cluster.

```rust
use grap::ShardedGraph;

let mut g = ShardedGraph::new(4);           // 4 shards, consistent hashing
let id = g.add_node("Some long document...", Some("Title"));
g.add_edge(...);                            // automatically creates ghost edges when needed

let results = g.search_and_traverse("...", 8, &["topic"], 0.5, 4, 50);
```

`ShardedGraph` also exposes introspection:

```rust
let stats = g.stats();
println!("{} nodes across {} shards, {} ghost edges",
         stats.total_nodes, stats.shard_count, stats.total_ghost_edges);
```

Rebalancing is explicit and cheap to plan:

```rust
let plan = g.plan_rebalance(8);   // "what if we went to 8 shards?"
g.execute_rebalance(plan);        // actual migration + ghost edge repair
```

`ShardedGraph` supports full persistence (including on-disk text indexes per shard and persisted ghost edges):

```rust
g.save_to_dir("my-cluster/")?;
let g2 = ShardedGraph::load_from_dir("my-cluster/")?;
```

## On-Disk Segmented Text Index

grap includes a production segmented on-disk inverted index that is always available (no feature flag required).

Key capabilities:

- `IndexedKnowledgeGraph::new_on_disk()` and `new_on_disk_with_merge_policy(segments_per_tier)` for a persistent text backend
- `OnDiskTextIndex`, `OnDiskIndex`, `OnDiskSegment`, `SegmentInfo`, `MergeWorkerHandle`, and `TieredMergePolicy` are first-class public types
- `grap-cli start-workers` for long-running background maintenance
- Real incremental `vacuum()` (not just full compaction) + background merge workers
- Automatic backend detection on `load_from_dir` / `load_mmap` (manifest.json → on-disk engine)
- Full integration with `ShardedGraph` (per-shard on-disk indexes + ghost edge persistence)
- Segment-level observability and migration primitives for advanced rebalancing

```rust
let mut g = IndexedKnowledgeGraph::new_on_disk();
// or with automatic background merging enabled:
let mut g = IndexedKnowledgeGraph::new_on_disk_with_merge_policy(4);

g.start_background_workers(std::time::Duration::from_secs(5));
g.save_to_dir("my-persistent-graph/")?;
```

The CLI also ships a long-running worker mode:

```bash
grap-cli --graph-dir my-index/ start-workers --interval 1500
```

See the crate documentation and the design doc for details.

## Persistence

grap offers two persistence styles:

**Classic (KnowledgeGraph level)**

```rust
g.save_to_disk("my-graph/")?;

#[cfg(feature = "mmap")]
let g = IndexedKnowledgeGraph::load_mmap("my-graph/")?;
```

**Modern directory-based (recommended for on-disk + sharded use)**

```rust
// Works for both IndexedKnowledgeGraph and ShardedGraph
g.save_to_dir("my-index/")?;
let g2 = IndexedKnowledgeGraph::load_from_dir("my-index/")?;
```

`save_to_dir` / `load_from_dir` use a robust per-file atomic strategy (staging inside `.grap-new/`, rename with `manifest.json` last as the commit record). This works reliably for both single graphs and `ShardedGraph` (including per-shard on-disk indexes and ghost edges).

## Architecture at a Glance

```
User Query
     │
     ▼
┌────────────────────┐     ┌─────────────────────┐
│  InvertedIndex     │────▶│  KnowledgeGraph     │
│  (BM25 + phrase)   │ seeds │  (bitmask pruning,│
└────────────────────┘       │   priority queue)  │
                             └─────────────────────┘
                                      │
                                      ▼
                              ┌─────────────────────┐
                              │  BlobStore          │
                              │  (chunks or mmap)   │
                              └─────────────────────┘

Sharding layer (optional):
ShardedGraph → ShardRouter → N × (IndexedKnowledgeGraph + GhostEdge table)
```

The design is described in detail in [`core_graph_design.md`](./core_graph_design.md) (the original specification) and [`docs/implementation-plan.md`](./docs/implementation-plan.md).

## Status & Roadmap

- **Core engine + full-text + sharding** are stable.
- **Sharded + on-disk integration** has been significantly hardened:
  - Globally-unique document IDs in the on-disk index (correct across flushes, merges, and shards)
  - Proper persistence of sharded on-disk indexes (`node_map.json` + per-shard text indexes)
  - Atomic saves for `ShardRouter` (manifest + ghost edges)
  - Correct BM25 search, term frequency, and delete handling across shards
  - Many safety guards (blob offsets, overflow, corrupt data, etc.)

- **On-disk segmented text index** is fully integrated (no separate feature flag):
  - Segmented immutable on-disk text index with WAL, tiered merging, and incremental vacuum
  - `IndexedKnowledgeGraph::new_on_disk()` and `new_on_disk_with_merge_policy(n)`
  - `start_background_workers` + `grap-cli start-workers` for long-running merge/vacuum threads
  - Rich segment statistics (`SegmentInfo`) and segment-aware rebalancing
  - Full support for per-shard on-disk indexes + persisted ghost edges

The combination of full-text + on-disk persistence + sharding now supports realistic large-scale deployments.

Design details are in [`docs/design-0.2-on-disk-index-and-deletes.md`](./docs/design-0.2-on-disk-index-and-deletes.md).

## Benchmarks

grap ships a Criterion-based benchmark suite covering the main architectural claims:

```bash
cargo bench --features "fulltext,sharding"
# With mmap measurements:
cargo bench --features "fulltext,sharding,mmap"
```

See [`benches/README.md`](./benches/README.md) for methodology and how to interpret results.

Key scenarios exercised:

- **Bitmask pruning effectiveness** — O(1) property mask early-out during traversal.
- **Sharded vs monolithic overhead** — cost of ghost-edge distributed traversal.
- **Rebalance cost** — planning + execution when growing a cluster.
- **Text + graph fusion** — impact of different `FusionWeights`.
- **Mmap cold vs hot cache** — value of memory-mapped blobs for large corpora.

Representative numbers (from a development machine, 2026):

| Scenario                        | Relative Cost                  | Notes |
|---------------------------------|--------------------------------|-------|
| Bitmask pruning (strong filter) | 3–8× faster than unfiltered    | Highly dependent on property selectivity |
| 4-shard vs single               | 1.4–1.9× slower                | Acceptable given horizontal scaling |
| Rebalance (4→6 shards)        | Planning cheap, execution dominant | Practical for moderate clusters |
| Text-heavy vs graph-heavy fusion| < 20% difference               | BM25 seeding + pruning is effective |
| mmap hot vs `load_from_disk`    | Competitive / often faster     | Especially on repeated queries |

Full methodology and raw Criterion reports live in `benches/`.

## Minimum Supported Rust Version

MSRV = **1.81**.

## License

Licensed under either of

- Apache License, Version 2.0 ([LICENSE-APACHE](LICENSE-APACHE) or http://www.apache.org/licenses/LICENSE-2.0)
- MIT license ([LICENSE-MIT](LICENSE-MIT) or http://opensource.org/licenses/MIT)

at your option.

## Contributing

Contributions are welcome once Phase 5 stabilizes the API. Until then, feel free to open issues with performance measurements or interesting workloads.

The single source of truth for the intended design remains `core_graph_design.md`.

---

*grap — because sometimes you need the graph, the text, and the ability to prune both at the same time.*
