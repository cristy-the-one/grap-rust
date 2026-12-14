//! Exact paths from a known identity. Two tests in the same run must both
//! survive even when they converge on the same node with the same strength.

use super::{expand, EdgeRule, Hop, Partition};
use crate::{
    EvidenceHop, GlobalNodeId, GraphError, IndexedKnowledgeGraph, NodeId, PropertyFilter, ShardId,
    ShardRouter, ShardedGraph,
};

/// One hop of a fixed path. All predicates apply to this hop only.
#[derive(Clone, Debug, Default)]
pub struct PathStep {
    /// Follow stored edges toward their source.
    pub incoming: bool,
    /// Optional exact label of the reached node, in traversal direction.
    pub label: Option<String>,
    /// Conjunctive predicates on this edge, by property name.
    pub filters: Vec<(String, PropertyFilter)>,
    /// Minimum stored strength.
    pub min_strength: f64,
}

/// All complete paths, preserving distinct edges, branches and repeated nodes.
#[derive(Debug)]
pub struct PathReport<'g, N> {
    /// Each path contains one stored, directed edge per requested step.
    pub paths: Vec<Vec<EvidenceHop<'g, N>>>,
    /// Number of matching prefixes after each step, including zeroes after a gap.
    pub widths: Vec<usize>,
}

impl IndexedKnowledgeGraph {
    /// Follow a sequence of typed edges from a live node. The empty sequence
    /// matches one empty path. Fails instead of returning partial evidence if
    /// either the number of matching prefixes or total output hops exceeds
    /// `max_hops`. A missing or deleted start is an error.
    pub fn trace_paths(
        &self,
        start: NodeId,
        steps: &[PathStep],
        max_hops: usize,
    ) -> Result<PathReport<'_, NodeId>, GraphError> {
        trace(
            self,
            None,
            GlobalNodeId {
                shard: ShardId(0),
                local: start,
            },
            steps,
            max_hops,
            |id| id.local,
        )
    }
}

impl ShardRouter {
    /// As [IndexedKnowledgeGraph::trace_paths], with global ids and cross-shard edges.
    pub fn trace_paths(
        &self,
        start: GlobalNodeId,
        steps: &[PathStep],
        max_hops: usize,
    ) -> Result<PathReport<'_, GlobalNodeId>, GraphError> {
        let start_graph = self
            .shards
            .get(start.shard.0 as usize)
            .ok_or_else(|| GraphError::NotFound(format!("shard {:?}", start.shard)))?;
        trace(
            &start_graph.graph,
            Some(self),
            start,
            steps,
            max_hops,
            |id| id,
        )
    }
}

impl ShardedGraph {
    /// As [ShardRouter::trace_paths].
    pub fn trace_paths(
        &self,
        start: GlobalNodeId,
        steps: &[PathStep],
        max_hops: usize,
    ) -> Result<PathReport<'_, GlobalNodeId>, GraphError> {
        self.router().trace_paths(start, steps, max_hops)
    }
}

fn trace<'g, N: Copy>(
    start_graph: &'g IndexedKnowledgeGraph,
    router: Option<&'g ShardRouter>,
    start: GlobalNodeId,
    steps: &[PathStep],
    max_hops: usize,
    id: impl Fn(GlobalNodeId) -> N + Copy,
) -> Result<PathReport<'g, N>, GraphError> {
    if start_graph.is_node_deleted(start.local) {
        return Err(GraphError::NotFound(format!("start node {start:?}")));
    }
    let overflow = || GraphError::Other(format!("trace exceeds max_hops={max_hops}"));
    // Prefixes share parents. Only complete paths pay for named properties.
    let mut prefixes: Vec<(Option<usize>, Hop)> = Vec::new();
    let mut frontier = vec![(start, None)];
    let mut widths = Vec::with_capacity(steps.len());
    let mut parts = Vec::new();
    for step in steps {
        if frontier.is_empty() {
            widths.resize(steps.len(), 0);
            break;
        }
        let rule = EdgeRule {
            incoming: step.incoming,
            filters: &step.filters,
            min_strength: step.min_strength,
            weight: None,
        };
        parts.clear();
        if let Some(cluster) = router {
            parts.extend(
                cluster
                    .shards
                    .iter()
                    .map(|s| Partition::new(&s.graph, Some(&s.ghost_edges), &rule)),
            );
        } else {
            parts.push(Partition::new(start_graph, None, &rule));
        }
        let mut next = Vec::new();
        for (node, parent) in frontier {
            let mut exceeded = false;
            expand(&parts, router, &rule, node, &mut |target, _, hop| {
                if let Some(label) = step.label.as_deref() {
                    let graph = &parts[target.shard.0 as usize].graph.graph;
                    if graph.node_label(target.local) != Some(label) {
                        return;
                    }
                }
                if prefixes.len() == max_hops {
                    exceeded = true;
                    return;
                }
                next.push((target, Some(prefixes.len())));
                prefixes.push((parent, hop));
            });
            if exceeded {
                return Err(overflow());
            }
        }
        widths.push(next.len());
        frontier = next;
    }
    if frontier
        .len()
        .checked_mul(steps.len())
        .ok_or_else(overflow)?
        > max_hops
    {
        return Err(overflow());
    }
    let paths = frontier
        .into_iter()
        .map(|(_, mut tail)| {
            let mut path = Vec::with_capacity(steps.len());
            while let Some(index) = tail {
                let (parent, hop) = prefixes[index];
                let step = &steps[steps.len() - 1 - path.len()];
                path.push(hop.explain(&parts, step.incoming, id));
                tail = parent;
            }
            path.reverse();
            path
        })
        .collect();
    Ok(PathReport { paths, widths })
}
