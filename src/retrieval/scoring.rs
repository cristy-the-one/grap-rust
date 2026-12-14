//! Rank distinct routes in one id space. Only winners need allocated explanations.
use super::{Partition, RetrievalQuery, Seed};
use crate::index::cosine_similarity;
use crate::ranking::{pagerank_from_edges, rrf_score, rrf_term};
use crate::traversal::Route;
use crate::{FusionMode, GlobalNodeId, NodeId};
use std::collections::HashMap;

const CHANNELS: [&str; 4] = ["text", "vector", "graph", "centrality"];

pub(super) struct Candidate {
    pub route: Route<GlobalNodeId>,
    pub text: f64,
    pub vector: f64,
    pub centrality: f64,
    pub fused: f64,
    ranks: [u32; 4],
}

impl Candidate {
    pub fn channel_ranks(&self) -> Vec<(&'static str, u32)> {
        CHANNELS
            .into_iter()
            .zip(self.ranks)
            .filter(|(_, rank)| *rank != 0)
            .collect()
    }
}

pub(super) fn rank(
    parts: &[Partition<'_>],
    q: &RetrievalQuery<'_>,
    seeds: &HashMap<GlobalNodeId, Seed>,
    routes: Vec<Route<GlobalNodeId>>,
) -> Vec<Candidate> {
    if routes.is_empty() {
        return Vec::new();
    }
    let w = &q.weights;
    let centrality = (w.centrality > 0.0).then(|| Centrality::compute(parts));
    let mut rows: Vec<_> = routes
        .into_iter()
        .map(|route| {
            let node = route.node;
            let seed = seeds.get(&node);
            let text = seed.and_then(|s| s.text).unwrap_or_default();
            let vector = seed
                .and_then(|s| s.vector)
                .or_else(|| {
                    let query = q.vector?;
                    let embedding = parts[node.shard.0 as usize]
                        .graph
                        .read_embedding(node.local)?;
                    let score = cosine_similarity(query, &embedding);
                    score.is_finite().then_some(score)
                })
                .unwrap_or_default();
            let centrality = centrality.as_ref().map_or(0.0, |pr| pr.score(node));
            Candidate {
                route,
                text,
                vector,
                centrality,
                fused: 0.0,
                ranks: [0; 4],
            }
        })
        .collect();
    match w.mode {
        FusionMode::Linear => {
            for r in &mut rows {
                r.fused = w.text * r.text
                    + w.vector * r.vector
                    + w.graph * r.route.strength
                    + w.centrality * r.centrality;
            }
        }
        FusionMode::Rrf { k } => {
            // Every row is already unique. Reuse an index buffer for all
            // channels and gather scores directly into the original rows.
            let mut order = Vec::with_capacity(rows.len());
            let mut channel = |index: usize, score: fn(&Candidate) -> f64| {
                order.clear();
                order.extend((0..rows.len()).filter(|&i| score(&rows[i]) > 0.0));
                order.sort_unstable_by(|&a, &b| {
                    score(&rows[b])
                        .total_cmp(&score(&rows[a]))
                        .then_with(|| rows[a].route.node.cmp(&rows[b].route.node))
                });
                for (i, &pos) in order.iter().enumerate() {
                    rows[pos].ranks[index] = (i + 1) as u32;
                }
            };
            channel(0, |r| r.text);
            channel(1, |r| r.vector);
            channel(2, |r| r.route.strength);
            if centrality.is_some() {
                channel(3, |r| r.centrality);
            }
            let weights = [w.text, w.vector, w.graph, w.centrality];
            for row in &mut rows {
                let mut terms = [0.0; CHANNELS.len()];
                for (i, rank) in row.ranks.into_iter().enumerate() {
                    if rank != 0 {
                        terms[i] = rrf_term(weights[i], k, rank);
                    }
                }
                row.fused = rrf_score(&mut terms);
            }
        }
    }
    let compare = |a: &Candidate, b: &Candidate| {
        b.fused
            .total_cmp(&a.fused)
            .then_with(|| a.route.node.cmp(&b.route.node))
    };
    if rows.len() > q.limit {
        rows.select_nth_unstable_by(q.limit, compare);
        rows.truncate(q.limit);
    }
    rows.sort_unstable_by(compare);
    rows
}

/// A dense scratch index for PageRank only. It never replaces a public id
/// and never copies blobs, embeddings or edge properties.
struct Centrality {
    offsets: Vec<usize>,
    scores: Vec<f64>,
}

impl Centrality {
    fn score(&self, id: GlobalNodeId) -> f64 {
        self.scores[self.offsets[id.shard.0 as usize] + id.local.0 as usize]
    }

    fn compute(parts: &[Partition<'_>]) -> Self {
        if parts.len() == 1 && parts[0].ghosts.is_none() {
            return Self {
                offsets: vec![0],
                scores: parts[0].graph.pagerank_cached(None),
            };
        }
        let mut offsets = Vec::with_capacity(parts.len());
        let mut live = Vec::new();
        for part in parts {
            offsets.push(live.len());
            live.extend(part.graph.graph.deleted.iter().map(|&deleted| !deleted));
        }
        let mut out = vec![Vec::new(); live.len()];
        for (i, part) in parts.iter().enumerate() {
            let g = &part.graph.graph;
            for (local, node) in g.nodes.iter().enumerate() {
                let src = offsets[i] + local;
                if !live[src] {
                    continue;
                }
                for edge in &node.outgoing {
                    let target = offsets[i] + g.edges[edge.0 as usize].target.0 as usize;
                    if live[target] {
                        out[src].push(target);
                    }
                }
                for ghost in part.ghosts_from(NodeId(local as u32)) {
                    let to = ghost.remote_target;
                    let sid = to.shard.0 as usize;
                    if parts
                        .get(sid)
                        .is_some_and(|p| !p.graph.is_node_deleted(to.local))
                    {
                        out[src].push(offsets[sid] + to.local.0 as usize);
                    }
                }
            }
        }
        Self {
            offsets,
            scores: pagerank_from_edges(&live, &out, 0.85, 30),
        }
    }
}
