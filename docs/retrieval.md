# Trace a search result back to its starting point

## Which tests verify the heartbeat requirement?

The [example](../examples/traceability.rs) builds a four-shard graph with one
requirement, two test cases and a review note. Only the requirement contains
the search term. The tests each have a `verifies=true` edge **to** the requirement.
The note has a stronger confidence value but carries `refers_to=true`.

Run from the repository root. The optional snapshot directory must be new.

```sh
cargo run --example traceability -- target/heartbeat
cargo run --bin grap-cli -- --graph-dir target/heartbeat query heartbeat --incoming --edge verifies=true --weight-by confidence --linked-only --max-depth 1 --explain
```

With the current router, the requirement lives on shard 3 and both tests live
on shard 0. The CLI shows the stored arrows from test to requirement, marked
`incoming` because the search followed them backwards.

| Test | Check | Stored strength | Effective weight | Graph rank |
| --- | --- | ---: | ---: | ---: |
| TC-18 | Warning at 300 ms | 1.0 | 0.95 | 1 |
| TC-17 | No warning at 299 ms | 1.0 | 0.90 | 2 |

These are synthetic trace links. Whether either test passed requires execution
evidence. The ranking is a retrieval score, not a probability of correctness.

Add `--json` for machine output. With `--explain`, the result is an object
containing `stats` and `hits`. The standard output without explanations keeps
the previous array shape. CLI text snippets are limited to 200 characters.
For labels, use `--edge role=checks`. For booleans, use `--edge verifies=true`.
Repeat `--edge` to require more than one condition on each edge.

## Use the same query in Rust and Python

Both `IndexedKnowledgeGraph` and `ShardedGraph` accept this Rust query.

```rust
use grap::{HybridWeights, PropertyValue, RetrievalQuery};

let request = RetrievalQuery {
    incoming: true,
    include_seeds: false,
    max_depth: 1,
    weights: HybridWeights {
        traversal_weight_property: Some("confidence".into()),
        ..Default::default()
    },
    ..RetrievalQuery::new("heartbeat")
}
.where_property("verifies", PropertyValue::Bool(true))
.where_in_range("confidence", 0.8, 1.0);

let report = graph.retrieve(&request);
for hit in report.hits {
    println!("{}  {}  {:?}", hit.node, hit.text, hit.path);
}
```

Rebuild [pygrap](../crates/pygrap/README.md) from this checkout before using
the Python interface. The example below opens the snapshot created above.

```python
import pygrap

graph = pygrap.ShardedGraph("target/heartbeat", 4)
request = pygrap.RetrievalQuery(
    "heartbeat", incoming=True, include_seeds=False, max_depth=1,
    edge_equals={"verifies": True}, edge_ranges={"confidence": (0.8, 1.0)},
    traversal_weight_property="confidence",
)
report = graph.retrieve(request)
for row in report["hits"]:
    print(row["text"], row["channel_ranks"], row["path"])
```

Python ids are integers for an indexed graph and `(shard, local)` tuples for
a cluster. An edge id is local to the source shard. Cross-shard edges have no
local edge id. A result always identifies its starting node in `seed`. Its
`path` lists hops in traversal order. On a hop with `reversed=true`, the
search walked from `to` toward `from`. Parallel edges retain their own values.

## Request evidence through MCP

On a loaded knowledge graph, call `get_context_bundle` with these arguments.

```json
{
  "query": "heartbeat",
  "incoming": true,
  "edge_equals": {"verifies": true},
  "include_seeds": false,
  "traversal_weight_property": "confidence",
  "max_depth": 1,
  "max_results": 10,
  "token_budget": 2000,
  "explain": true
}
```

The compact default omits paths. With explanations enabled, each selected
passage includes its evidence. The budget estimates text and evidence at
four characters per token. A passage whose full path will not fit is skipped.
Check `truncated` and `retrieval.neighbors_truncated` before drawing conclusions
from missing results. The session journal records node accesses for integer ids.

## Ranking and work limits

1. **Select seeds.** Each text index supplies BM25 or ordered phrase hits.
   An optional vector index supplies similarity hits. Select up to
   `max_seeds` globally per channel and deduplicate the union. A zero seed or
   output limit returns no results. A phrase gap measures bytes between token
   starts. When both channels are supplied, a vector seed need not match the phrase.
2. **Follow live edges.** Every predicate applies to every hop. Registry tags
   resolve per shard. The stored strength must clear `min_strength`. A named
   numeric property can override the multiplier. Effective weights outside
   the finite interval [0, 1] are skipped. The strongest product within the hop
   bound wins. A weaker, shorter route may still reach further descendants.
3. **Choose candidates.** Seeds are included by default. Set `include_seeds`
   to false to rank only linked nodes. Optional `max_neighbors` caps distinct
   non-seeds in strongest-path order before ranking. One extra candidate detects
   truncation. This cap bounds the candidate list, not the number of edges
   scanned or the size of the pending queue.
4. **Rank once.** Linear fusion uses weighted raw scores. Reciprocal rank fusion
   (RRF) sums `weight / (k + rank)` over positive scores with one-based ranks.
   Grap adds the contributions in numerical order. Nodes with identical sets
   of contributions, including repeated values, tie even if the channels put
   those terms in different orders. [The regression example](executable-laws.md)
   shows how this can change the first result.
   The default hybrid weights are 0.4 text, 0.4 vector, 0.2 graph and 0 centrality.
   Optional PageRank uses all live edges, including crossings, in their stored
   direction. A linked node never inherits a seed's BM25 score. An embedded
   neighbor can earn its own cosine score. Final ties use ascending node id.
5. **Return a page.** `limit` applies after fusion. For text and positive graph
   weights without vectors or centrality, the engine can stop after finishing
   the strength tie group that covers the page and all seeds. Otherwise it
   can score the entire reachable region unless a neighbor cap was supplied.
   Only returned hits materialize paths and read text blobs.

## Implementation and migration notes

- [Traversal](../src/traversal.rs) owns the best-first queue, route dominance
  and shared predecessor links. Raw graph queries use the same code.
- [Retrieval](../src/retrieval.rs) resolves ids, predicates, seed budgets and
  evidence. [Scoring](../src/retrieval/scoring.rs) ranks the full candidate
  set. The older positional Rust and Python search methods remain available.
- Sharded hybrid search now crosses shards. Sharded text and phrase queries
  honor fusion mode. The former vector seed minimum of 16 and implicit
  oversampling are gone. Increase `max_seeds` explicitly if needed. The CLI
  separates `--max-seeds` and `--max-results` and uses the hybrid defaults
  for traversal. Existing rankings and result counts can change.
- BM25 document frequencies and average lengths still come from each shard.
  Rebalancing can change seed scores and ids. HNSW candidate selection remains
  approximate. Use `retrieve` with depth zero for globally qualified text hits
  instead of relying on the local ids from legacy sharded `search`.
- Incoming local queries use existing adjacency. The first incoming cluster
  query indexes ghost-edge offsets. Mutating ghost lists invalidates that
  index. It is never persisted. Cluster PageRank currently rebuilds its
  topology per opted-in query. Existing snapshots need no migration.

## Regression checks

```sh
cargo test -p grap --all-features --test retrieval --test cli_retrieval
cargo test -p grap --test traversal_contract --test sharded_traversal_contract
python -m pytest mcp-server/tests/test_retrieval.py
```

Run the Python tests with the rebuilt extension and `mcp-server` on
`PYTHONPATH`. The tests cover page prefixes against full rankings, global
PageRank against a single-graph reference, competing paths, parallel edges,
typed filters, truncation, deletion, reload and rebalance.

The Python reference test builds 60 deterministic graphs with one to five
shards. It computes the best score at each exact hop count independently of
the Rust queue. For both directions, depths zero through five and page sizes
1, 3 and 12, it checks 2,160 pages, including every returned edge direction
and path product.
