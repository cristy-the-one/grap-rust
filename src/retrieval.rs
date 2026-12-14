//! A single retrieval pipeline for indexed and sharded graphs.
//!
//! Text and vector indexes propose seeds. Traversal supplies candidates and
//! paths. Only then does ranking select which paths and blobs to materialize.

use crate::shard::{GhostEdge, ShardedPathHop};
use crate::traversal::{edge_weight, walk, LocalEdges, Stop};
use crate::{
    CombinedResult, EdgeId, FusionMode, FusionWeights, GlobalNodeId, HybridWeights,
    IndexedKnowledgeGraph, NodeId, PropertyFilter, PropertyTag, PropertyValue, QueryResult,
    ShardId, ShardRouter, ShardedGraph, ShardedQueryResult,
};
use std::collections::HashMap;

mod scoring;
mod trace;
pub use trace::{PathReport, PathStep};

/// A reusable request. The seed budget is per retrieval channel across the
/// whole graph. The output limit never determines which seeds are scored.
///
/// ```
/// use grap::{IndexedKnowledgeGraph, PropertyValue, RetrievalQuery};
/// let mut g = IndexedKnowledgeGraph::new();
/// let verifies = g.graph.properties.register("verifies");
/// let req = g.add_node("bus timeout", None, None);
/// let test = g.add_node("TC-7", None, None);
/// g.add_edge(test, req, 0.9, vec![(verifies, PropertyValue::Bool(true))]);
/// let query = RetrievalQuery {
///     incoming: true,
///     include_seeds: false,
///     max_depth: 1,
///     ..RetrievalQuery::new("timeout")
/// }.where_property("verifies", PropertyValue::Bool(true));
/// let result = g.retrieve(&query);
/// assert_eq!(result.hits[0].seed, req);
/// assert_eq!(result.hits[0].node, test);
/// assert_eq!(result.hits[0].path[0].weight, 0.9);
/// ```
#[derive(Debug, Clone)]
pub struct RetrievalQuery<'q> {
    /// Text input. Use an empty string for vector-only retrieval.
    pub text: &'q str,
    /// Optional maximum gap between ordered token starts, in bytes.
    pub phrase_gap: Option<u32>,
    /// Optional vector input. May be combined with an ordered phrase.
    pub vector: Option<&'q [f32]>,
    /// Maximum seed count for each channel (text and vector). Zero disables both.
    pub max_seeds: usize,
    /// Conjunctive predicates on each traversed edge, resolved by name per shard.
    pub filters: Vec<(String, PropertyFilter)>,
    /// Threshold on stored edge strength, before optional weight overrides.
    pub min_strength: f64,
    /// Traverse edges toward their source. Evidence keeps the stored direction.
    pub incoming: bool,
    /// Maximum number of edges on a path.
    pub max_depth: u32,
    /// Optional cap on distinct non-seed candidates before fusion, strongest
    /// paths first. This trades recall for work and never removes a seed.
    pub max_neighbors: Option<usize>,
    /// Include direct hits in the ranking. Disable to find linked evidence only.
    pub include_seeds: bool,
    /// Maximum number of hits returned after fusion.
    pub limit: usize,
    /// Channel weights, fusion mode and optional traversal weight property.
    pub weights: HybridWeights,
}

impl<'q> RetrievalQuery<'q> {
    /// Start a BM25 query with default hybrid weights and no candidate cap.
    pub fn new(text: &'q str) -> Self {
        Self {
            text,
            phrase_gap: None,
            vector: None,
            max_seeds: 10,
            filters: Vec::new(),
            min_strength: 0.0,
            incoming: false,
            max_depth: 3,
            max_neighbors: None,
            include_seeds: true,
            limit: 20,
            weights: HybridWeights::default(),
        }
    }

    /// Require an exact typed property value on every traversed edge.
    pub fn where_property(mut self, name: &str, value: PropertyValue) -> Self {
        self.filters
            .push((name.into(), PropertyFilter::Equals(value)));
        self
    }

    /// Require an inclusive numeric property range on every traversed edge.
    pub fn where_in_range(mut self, name: &str, min: f64, max: f64) -> Self {
        self.filters
            .push((name.into(), PropertyFilter::Range { min, max }));
        self
    }

    /// Require every listed property to be present on each edge.
    pub fn require(mut self, names: &[&str]) -> Self {
        self.filters.extend(
            names
                .iter()
                .map(|name| ((*name).into(), PropertyFilter::Exists)),
        );
        self
    }
}

impl From<FusionWeights> for HybridWeights {
    fn from(w: FusionWeights) -> Self {
        Self {
            text: w.text,
            vector: 0.0,
            graph: w.graph,
            centrality: 0.0,
            traversal_weight_property: None,
            mode: w.mode,
        }
    }
}

/// One precise edge on a winning route. Names and values borrow the source graph.
#[derive(Debug)]
pub struct EvidenceHop<'g, N> {
    /// Source, including its shard when applicable.
    pub from: N,
    /// Destination.
    pub to: N,
    /// True if the query followed this edge from its destination to its source.
    pub reversed: bool,
    /// Local edge id in the source shard, absent for ghost edges.
    pub edge_id: Option<EdgeId>,
    /// Stored relationship strength.
    pub strength: f64,
    /// Actual multiplier used, including any numeric property override.
    pub weight: f64,
    /// Edge properties in storage order, with shard-independent names.
    pub properties: Vec<(&'g str, &'g PropertyValue)>,
}

/// A ranked result with enough information to inspect the route and score.
#[derive(Debug)]
pub struct RetrievalHit<'g, N> {
    /// Node selected by fusion.
    pub node: N,
    /// Starting point of this particular path.
    pub seed: N,
    /// Text borrowed from the selected node.
    pub text: &'g str,
    /// Optional label from the same graph read as the path and text.
    pub label: Option<&'g str>,
    /// Score from this node's own text seed match, zero otherwise.
    pub text_score: f64,
    /// Cosine similarity, including negative values.
    pub vector_score: f64,
    /// Product of effective weights along the path.
    pub graph_strength: f64,
    /// Global PageRank when requested, zero otherwise.
    pub centrality_score: f64,
    /// Final linear or reciprocal-rank score.
    pub fused_score: f64,
    /// One-based rank in each participating channel for RRF, empty for linear.
    pub channel_ranks: Vec<(&'static str, u32)>,
    /// Edges in seed-to-result order. Empty on a seed.
    pub path: Vec<EvidenceHop<'g, N>>,
}

/// Counts for the actual retrieval work, independent of the output page size.
#[derive(Default, Debug, serde::Serialize)]
pub struct RetrievalStats {
    /// Distinct direct text matches selected.
    pub text_seeds: usize,
    /// Distinct vector matches selected.
    pub vector_seeds: usize,
    /// Size of the union of both seed sets.
    pub seeds: usize,
    /// Distinct nodes actually scored, before applying the output limit.
    pub candidates: usize,
    /// At least one reachable neighbor was excluded by the explicit cap.
    pub neighbors_truncated: bool,
}

/// A page of hits and its candidate-selection diagnostics.
#[derive(Debug)]
pub struct RetrievalReport<'g, N> {
    /// Hits ordered by descending fused score, then ascending id.
    pub hits: Vec<RetrievalHit<'g, N>>,
    /// Seed, ranking and truncation counts.
    pub stats: RetrievalStats,
}

impl IndexedKnowledgeGraph {
    /// Retrieve evidence using local node ids and borrowed payloads.
    pub fn retrieve(&self, query: &RetrievalQuery<'_>) -> RetrievalReport<'_, NodeId> {
        let partition = Partition::new(self, None, &EdgeRule::from(query));
        execute(&[partition], None, query, |id| id.local)
    }
}

impl ShardRouter {
    /// Retrieve across the cluster with a shared seed budget and global ranking.
    pub fn retrieve(&self, query: &RetrievalQuery<'_>) -> RetrievalReport<'_, GlobalNodeId> {
        let parts: Vec<_> = self
            .shards
            .iter()
            .map(|s| Partition::new(&s.graph, Some(&s.ghost_edges), &EdgeRule::from(query)))
            .collect();
        execute(&parts, Some(self), query, |id| id)
    }
}

impl ShardedGraph {
    /// Retrieve across local and ghost edges using globally qualified ids.
    pub fn retrieve(&self, query: &RetrievalQuery<'_>) -> RetrievalReport<'_, GlobalNodeId> {
        self.router().retrieve(query)
    }
}

// Named predicates are shared by ranked search and fixed-length path matching.
// Each partition translates the same rule into its own local property tags.
struct EdgeRule<'a> {
    incoming: bool,
    min_strength: f64,
    filters: &'a [(String, PropertyFilter)],
    weight: Option<&'a String>,
}

impl<'a> From<&'a RetrievalQuery<'_>> for EdgeRule<'a> {
    fn from(q: &'a RetrievalQuery<'_>) -> Self {
        Self {
            incoming: q.incoming,
            min_strength: q.min_strength,
            filters: &q.filters,
            weight: q.weights.traversal_weight_property.as_ref(),
        }
    }
}

struct Partition<'g> {
    graph: &'g IndexedKnowledgeGraph,
    ghosts: Option<&'g HashMap<u32, Vec<GhostEdge>>>,
    filters: Option<Vec<(PropertyTag, PropertyFilter)>>,
    mask: u64,
    weight: Option<PropertyTag>,
}

impl<'g> Partition<'g> {
    fn new(
        graph: &'g IndexedKnowledgeGraph,
        ghosts: Option<&'g HashMap<u32, Vec<GhostEdge>>>,
        q: &EdgeRule<'_>,
    ) -> Self {
        let registry = &graph.graph.properties;
        let mut mask = 0;
        let filters = q
            .filters
            .iter()
            .map(|(name, filter)| {
                let tag = registry.get_tag(name)?;
                mask |= 1u64 << tag.0;
                Some((tag, filter.clone()))
            })
            .collect();
        let weight = q.weight.and_then(|name| registry.get_tag(name));
        Self {
            graph,
            ghosts,
            filters,
            mask,
            weight,
        }
    }

    fn ghosts_from(&self, id: NodeId) -> &'g [GhostEdge] {
        self.ghosts
            .and_then(|m| m.get(&id.0))
            .map_or(&[], Vec::as_slice)
    }
}

#[derive(Default)]
struct Seed {
    text: Option<f64>,
    vector: Option<f64>,
}

fn select_seeds(parts: &[Partition<'_>], q: &RetrievalQuery<'_>) -> HashMap<GlobalNodeId, Seed> {
    let mut text = Vec::new();
    let mut vectors = Vec::new();
    for (i, part) in parts.iter().enumerate() {
        let graph = part.graph;
        let qualify = |(local, score): (NodeId, f64)| {
            (!graph.is_node_deleted(local) && score.is_finite()).then_some((
                GlobalNodeId {
                    shard: ShardId(i as u16),
                    local,
                },
                score,
            ))
        };
        let matches = match q.phrase_gap {
            Some(gap) => graph.text_index.phrase_search(q.text, gap, q.max_seeds),
            None => graph.text_index.search(q.text, q.max_seeds),
        };
        text.extend(matches.into_iter().filter_map(qualify));
        if let Some(vector) = q.vector {
            vectors.extend(
                graph
                    .vector_search(vector, q.max_seeds)
                    .into_iter()
                    .filter_map(qualify),
            );
        }
    }
    let mut seeds = HashMap::<_, Seed>::new();
    for (channel, is_text) in [(&mut text, true), (&mut vectors, false)] {
        channel.sort_unstable_by(|a, b| b.1.total_cmp(&a.1).then_with(|| a.0.cmp(&b.0)));
        let mut count = 0;
        for &(id, score) in channel.iter() {
            let seed = seeds.entry(id).or_default();
            let slot = if is_text {
                &mut seed.text
            } else {
                &mut seed.vector
            };
            if slot.is_none() {
                *slot = Some(score);
                count += 1;
                if count == q.max_seeds {
                    break;
                }
            }
        }
    }
    seeds
}

// Keep only references to edges while exploring. A ghost's position uniquely
// identifies parallel edges with different properties but identical endpoints.
#[derive(Clone, Copy)]
enum Link {
    Local(EdgeId),
    Ghost(usize),
}

#[derive(Clone, Copy)]
struct Hop {
    from: GlobalNodeId,
    link: Link,
    weight: f64,
}

impl Hop {
    fn explain<'g, N>(
        self,
        parts: &[Partition<'g>],
        reversed: bool,
        id: impl Fn(GlobalNodeId) -> N,
    ) -> EvidenceHop<'g, N> {
        let part = &parts[self.from.shard.0 as usize];
        let graph = &part.graph.graph;
        let (to, edge_id, strength, properties) = match self.link {
            Link::Local(eid) => {
                let edge = &graph.edges[eid.0 as usize];
                let props = edge
                    .properties
                    .iter()
                    .map(|(tag, v)| (graph.properties.get_name(*tag), v))
                    .collect();
                (
                    GlobalNodeId {
                        local: edge.target,
                        ..self.from
                    },
                    Some(eid),
                    edge.strength,
                    props,
                )
            }
            Link::Ghost(index) => {
                let edge = &part.ghosts_from(self.from.local)[index];
                let props = edge
                    .properties
                    .iter()
                    .map(|(k, v)| (k.as_str(), v))
                    .collect();
                (edge.remote_target, None, edge.strength, props)
            }
        };
        EvidenceHop {
            from: id(self.from),
            to: id(to),
            reversed,
            edge_id,
            strength,
            weight: self.weight,
            properties,
        }
    }
}

fn expand(
    parts: &[Partition<'_>],
    router: Option<&ShardRouter>,
    q: &EdgeRule<'_>,
    node: GlobalNodeId,
    push: &mut dyn FnMut(GlobalNodeId, f64, Hop),
) {
    let part = &parts[node.shard.0 as usize];
    if let Some(filters) = &part.filters {
        let edges = LocalEdges {
            incoming: q.incoming,
            mask: part.mask,
            filters,
            min_strength: q.min_strength,
            weight: part.weight,
        };
        edges.visit(&part.graph.graph, node.local, |local, weight, edge| {
            let next = GlobalNodeId { local, ..node };
            let from = if q.incoming { next } else { node };
            push(
                next,
                weight,
                Hop {
                    from,
                    link: Link::Local(edge),
                    weight,
                },
            );
        });
    }
    let Some(router) = router else {
        return;
    };
    let mut visit = |from: GlobalNodeId, index: usize, ghost: &GhostEdge| {
        let next = if q.incoming {
            from
        } else {
            ghost.remote_target
        };
        let Some(remote) = parts.get(next.shard.0 as usize) else {
            return;
        };
        if remote.graph.is_node_deleted(next.local) {
            return;
        }
        if let Some(weight) = edge_weight(
            ghost.strength,
            &ghost.properties,
            q.min_strength,
            q.filters,
            q.weight,
        ) {
            router.telemetry.record_remote_fetch(false);
            push(
                next,
                weight,
                Hop {
                    from,
                    link: Link::Ghost(index),
                    weight,
                },
            );
        }
    };
    if q.incoming {
        for &(from, index) in router.incoming_ghosts(node) {
            let source = &parts[from.shard.0 as usize];
            visit(from, index, &source.ghosts_from(from.local)[index]);
        }
    } else {
        for (index, ghost) in part.ghosts_from(node.local).iter().enumerate() {
            visit(node, index, ghost);
        }
    }
}

fn execute<'g, N: Copy>(
    parts: &[Partition<'g>],
    router: Option<&ShardRouter>,
    q: &RetrievalQuery<'_>,
    id: impl Fn(GlobalNodeId) -> N + Copy,
) -> RetrievalReport<'g, N> {
    let mut report = RetrievalReport {
        hits: Vec::new(),
        stats: RetrievalStats::default(),
    };
    if q.limit == 0 || q.max_seeds == 0 || parts.iter().all(|p| p.filters.is_none()) {
        return report;
    }
    let seeds = select_seeds(parts, q);
    if seeds.is_empty() {
        return report;
    }
    report.stats.seeds = seeds.len();
    report.stats.text_seeds = seeds.values().filter(|s| s.text.is_some()).count();
    report.stats.vector_seeds = seeds.values().filter(|s| s.vector.is_some()).count();

    let stop = match q.max_neighbors {
        // One lookahead distinguishes a truncated search from an exact fit.
        Some(n) => Stop::Count(seeds.len().saturating_add(n).saturating_add(1)),
        // With only text and positive graph weights, non-seeds can only
        // compete on graph strength. Finish the tie group at the boundary.
        None if q.vector.is_none()
            && q.weights.centrality == 0.0
            && q.weights.graph > 0.0
            && !matches!(q.weights.mode, FusionMode::Rrf { k } if k < 0.0) =>
        {
            Stop::StrengthPrefix(seeds.len().saturating_add(q.limit))
        }
        None => Stop::Count(usize::MAX),
    };
    let rule = EdgeRule::from(q);
    let (mut routes, paths) = walk(
        seeds.keys().copied(),
        q.max_depth,
        stop,
        router.map(|r| r.telemetry.as_ref()),
        |node, push| expand(parts, router, &rule, node, push),
    );
    if let Some(n) = q.max_neighbors {
        let budget = seeds.len().saturating_add(n);
        report.stats.neighbors_truncated = routes.len() > budget;
        routes.truncate(budget);
    }
    if !q.include_seeds {
        routes.drain(..seeds.len());
    }
    report.stats.candidates = routes.len();
    let ranked = scoring::rank(parts, q, &seeds, routes);
    report.hits = ranked
        .into_iter()
        .map(|row| {
            let node = row.route.node;
            let graph = &parts[node.shard.0 as usize].graph;
            let path = paths.collect(&row.route, |hop| hop.explain(parts, q.incoming, id));
            RetrievalHit {
                node: id(node),
                seed: path
                    .first()
                    .map_or(id(node), |hop| if hop.reversed { hop.to } else { hop.from }),
                text: graph.read_blob(node.local),
                label: graph.graph.node_label(node.local),
                text_score: row.text,
                vector_score: row.vector,
                graph_strength: row.route.strength,
                centrality_score: row.centrality,
                fused_score: row.fused,
                channel_ranks: row.channel_ranks(),
                path,
            }
        })
        .collect();
    report
}

impl<'g> RetrievalReport<'g, NodeId> {
    pub(crate) fn combined(self) -> Vec<CombinedResult<'g>> {
        self.hits
            .into_iter()
            .map(|r| CombinedResult {
                text_score: r.text_score,
                vector_score: r.vector_score,
                graph_strength: r.graph_strength,
                fused_score: r.fused_score,
                graph_result: QueryResult {
                    node_id: r.node,
                    depth: r.path.len() as u32,
                    cumulative_strength: r.graph_strength,
                    path: r
                        .path
                        .into_iter()
                        .map(|hop| hop.edge_id.expect("local graph edge"))
                        .collect(),
                },
                text: r.text,
                channel_ranks: r.channel_ranks,
            })
            .collect()
    }
}

impl RetrievalReport<'_, GlobalNodeId> {
    pub(crate) fn sharded(self) -> Vec<ShardedQueryResult> {
        self.hits
            .into_iter()
            .map(|r| ShardedQueryResult {
                node: r.node,
                text_score: r.text_score,
                vector_score: r.vector_score,
                graph_strength: r.graph_strength,
                fused_score: r.fused_score,
                depth: r.path.len() as u32,
                text: r.text.to_owned(),
                path: r
                    .path
                    .into_iter()
                    .map(|hop| match hop.edge_id {
                        Some(eid) => ShardedPathHop::Local(eid),
                        None => ShardedPathHop::CrossShard {
                            from: hop.from,
                            to: hop.to,
                            strength: hop.strength,
                        },
                    })
                    .collect(),
            })
            .collect()
    }
}
