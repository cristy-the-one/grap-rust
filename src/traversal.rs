//! Best-first traversal shared by raw, indexed and routed queries.
//! The caller supplies live seeds and live outgoing edges. This module owns
//! dominance, path ordering and limits, independent of how edges are stored.

use crate::{EdgeId, KnowledgeGraph, NodeId, PropertyFilter, PropertyTag, PropertyValue};
use std::cmp::Ordering;
use std::collections::{BinaryHeap, HashMap};
use std::hash::Hash;

/// The stored threshold and effective path multiplier are separate checks.
/// Tags on local edges and names on ghost edges use identical value semantics.
pub(crate) fn edge_weight<K: PartialEq>(
    strength: f64,
    properties: &[(K, PropertyValue)],
    min_strength: f64,
    filters: &[(K, PropertyFilter)],
    weight: Option<&K>,
) -> Option<f64> {
    if !strength.is_finite() || strength < min_strength {
        return None;
    }
    let get = |key: &K| properties.iter().find(|(k, _)| k == key).map(|(_, v)| v);
    let numeric = |v: &PropertyValue| match v {
        PropertyValue::Float(f) => Some(*f),
        PropertyValue::Int(i) => Some(*i as f64),
        _ => None,
    };
    for (key, filter) in filters {
        let passes = match filter {
            PropertyFilter::Exists => get(key).is_some(),
            PropertyFilter::Equals(expected) => get(key) == Some(expected),
            PropertyFilter::Range { min, max } => get(key)
                .and_then(numeric)
                .is_some_and(|v| v >= *min && v <= *max),
            PropertyFilter::MinStrength(min) => strength >= *min,
        };
        if !passes {
            return None;
        }
    }
    let w = weight.and_then(get).and_then(numeric).unwrap_or(strength);
    (0.0..=1.0).contains(&w).then_some(w)
}

pub(crate) struct LocalEdges<'a> {
    pub incoming: bool,
    pub mask: u64,
    pub filters: &'a [(PropertyTag, PropertyFilter)],
    pub min_strength: f64,
    pub weight: Option<PropertyTag>,
}

impl LocalEdges<'_> {
    pub fn visit(
        &self,
        graph: &KnowledgeGraph,
        node: NodeId,
        mut push: impl FnMut(NodeId, f64, EdgeId),
    ) {
        let current = &graph.nodes[node.0 as usize];
        let adjacent = if self.incoming {
            &current.incoming
        } else if current.outgoing_property_mask & self.mask == self.mask {
            &current.outgoing
        } else {
            return;
        };
        for &id in adjacent {
            let edge = &graph.edges[id.0 as usize];
            let next = if self.incoming {
                edge.source
            } else {
                edge.target
            };
            if !edge.matches_mask(self.mask) || graph.is_node_deleted(next) {
                continue;
            }
            if let Some(w) = edge_weight(
                edge.strength,
                &edge.properties,
                self.min_strength,
                self.filters,
                self.weight.as_ref(),
            ) {
                push(next, w, id);
            }
        }
    }
}

struct Pending<N, H> {
    node: N,
    strength: f64,
    depth: u32,
    parent: Option<usize>,
    via: Option<H>,
}

impl<N: Ord, H> PartialEq for Pending<N, H> {
    fn eq(&self, other: &Self) -> bool {
        self.cmp(other) == Ordering::Equal
    }
}
impl<N: Ord, H> Eq for Pending<N, H> {}
impl<N: Ord, H> PartialOrd for Pending<N, H> {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}
impl<N: Ord, H> Ord for Pending<N, H> {
    fn cmp(&self, other: &Self) -> Ordering {
        self.strength
            .total_cmp(&other.strength)
            .then_with(|| other.depth.cmp(&self.depth))
            .then_with(|| other.node.cmp(&self.node))
            .then_with(|| other.parent.cmp(&self.parent))
    }
}

struct Visit {
    expanded: Option<u32>,
    queued_depth: u32,
    queued_strength: f64,
}

pub(crate) struct Route<N> {
    pub node: N,
    pub strength: f64,
    pub depth: u32,
    tail: Option<usize>,
}

pub(crate) struct Paths<H>(Vec<(Option<usize>, H)>);

impl<H: Copy> Paths<H> {
    pub fn collect<N, T>(&self, route: &Route<N>, map: impl Fn(H) -> T) -> Vec<T> {
        let mut path = Vec::with_capacity(route.depth as usize);
        let mut cursor = route.tail;
        while let Some(index) = cursor {
            let (parent, hop) = self.0[index];
            path.push(map(hop));
            cursor = parent;
        }
        path.reverse();
        path
    }
}

/// A candidate limit stops before expanding the last result. A score cutoff
/// must finish its tie group because fusion breaks ties by id, not by depth.
pub(crate) enum Stop {
    Count(usize),
    StrengthPrefix(usize),
}

pub(crate) fn walk<N: Copy + Ord + Hash, H>(
    seeds: impl IntoIterator<Item = N>,
    max_depth: u32,
    stop: Stop,
    telemetry: Option<&dyn crate::Telemetry>,
    mut expand: impl FnMut(N, &mut dyn FnMut(N, f64, H)),
) -> (Vec<Route<N>>, Paths<H>) {
    let count = match stop {
        Stop::Count(n) | Stop::StrengthPrefix(n) => n,
    };
    let capacity = count.min(64);
    let mut routes = Vec::with_capacity(capacity);
    let mut paths = Paths(Vec::with_capacity(capacity));
    if count == 0 {
        return (routes, paths);
    }
    let mut heap = BinaryHeap::new();
    let mut visits = HashMap::with_capacity(capacity);
    for seed in seeds {
        visits.entry(seed).or_insert_with(|| {
            heap.push(Pending {
                node: seed,
                strength: 1.0,
                depth: 0,
                parent: None,
                via: None,
            });
            Visit {
                expanded: None,
                queued_depth: 0,
                queued_strength: 1.0,
            }
        });
    }

    let mut cutoff = None;
    while let Some(entry) = heap.pop() {
        if cutoff.is_some_and(|score| entry.strength < score) {
            break;
        }
        let visit = visits
            .get_mut(&entry.node)
            .expect("queued node has a visit");
        // Popped scores never increase. A weaker route with fewer hops
        // can still reach a descendant that the strongest route cannot.
        if visit.expanded.is_some_and(|d| d <= entry.depth) {
            continue;
        }
        let first = visit.expanded.replace(entry.depth).is_none();
        if let Some(t) = telemetry {
            t.record_traversal_nodes_visited(1);
        }
        let tail = entry.via.map(|hop| {
            paths.0.push((entry.parent, hop));
            paths.0.len() - 1
        });
        if first {
            routes.push(Route {
                node: entry.node,
                strength: entry.strength,
                depth: entry.depth,
                tail,
            });
            if routes.len() == count {
                match stop {
                    Stop::Count(_) => break,
                    Stop::StrengthPrefix(_) => cutoff = Some(entry.strength),
                }
            }
        }
        if entry.depth >= max_depth {
            continue;
        }
        let depth = entry.depth + 1;
        expand(entry.node, &mut |node, weight, hop| {
            let strength = entry.strength * weight;
            if cutoff.is_some_and(|score| strength < score) {
                return;
            }
            match visits.entry(node) {
                std::collections::hash_map::Entry::Occupied(mut slot) => {
                    let v = slot.get_mut();
                    if v.expanded.is_some_and(|d| d <= depth)
                        || (v.queued_depth <= depth && v.queued_strength >= strength)
                    {
                        return;
                    }
                    // One remembered route cheaply prunes duplicates without
                    // dropping other incomparable routes already in the heap.
                    v.queued_depth = depth;
                    v.queued_strength = strength;
                }
                std::collections::hash_map::Entry::Vacant(slot) => {
                    slot.insert(Visit {
                        expanded: None,
                        queued_depth: depth,
                        queued_strength: strength,
                    });
                }
            }
            heap.push(Pending {
                node,
                strength,
                depth,
                parent: tail,
                via: Some(hop),
            });
        });
    }
    (routes, paths)
}
