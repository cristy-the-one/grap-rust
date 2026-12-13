//! Regression cases found by the executable ranking laws.
use grap::ranking::{rrf_fuse, RankedChannel};
use grap::{FusionMode, HybridWeights, IndexedKnowledgeGraph, NodeId, RetrievalQuery};

#[test]
fn equal_contributions_tie_without_reordering_the_explanation() {
    let mut channels = ["text", "vector", "graph"].map(|name| RankedChannel {
        name,
        weight: 1.0,
        ranked: vec![NodeId(0), NodeId(1), NodeId(2)],
    });
    channels[1].ranked.rotate_left(1);
    channels[2].ranked.rotate_left(2);
    for _ in 0..3 {
        let rows = rrf_fuse(&channels, 2.0);
        assert_eq!(rows.len(), 3);
        for (i, row) in rows.iter().enumerate() {
            assert_eq!(row.node, NodeId(i as u32));
            assert_eq!(row.score, rows[0].score);
            assert!((row.score - 47.0 / 60.0).abs() <= f64::EPSILON);
            assert_eq!(row.ranks.len(), channels.len());
            for ((name, rank), channel) in row.ranks.iter().zip(&channels) {
                assert_eq!(*name, channel.name);
                assert_eq!(channel.ranked[*rank as usize - 1], row.node);
            }
        }
        channels.rotate_left(1);
    }
}

#[test]
fn balanced_channel_ranks_break_ties_by_id_before_page_selection() {
    let mut graph = IndexedKnowledgeGraph::new();
    let first = graph.add_node("signal spare spare", None, Some(&[0.8, 0.6]));
    let second = graph.add_node("signal signal signal", None, Some(&[0.6, 0.8]));
    let third = graph.add_node("signal signal spare", None, Some(&[1.0, 0.0]));
    let expected = [first, second, third];
    for limit in 1..=expected.len() {
        let result = graph.retrieve(&RetrievalQuery {
            vector: Some(&[1.0, 0.0]),
            max_seeds: 3,
            max_depth: 0,
            limit,
            weights: HybridWeights {
                text: 1.0,
                vector: 1.0,
                graph: 1.0,
                centrality: 0.0,
                mode: FusionMode::Rrf { k: 13.0 },
                ..Default::default()
            },
            ..RetrievalQuery::new("signal")
        });
        assert_eq!(result.hits.len(), limit);
        for (hit, id) in result.hits.iter().zip(expected) {
            assert_eq!(hit.node, id);
            assert_eq!(hit.fused_score, result.hits[0].fused_score);
            let mut ranks: Vec<_> = hit.channel_ranks.iter().map(|r| r.1).collect();
            ranks.sort_unstable();
            assert_eq!(ranks, [1, 2, 3]);
        }
    }
}
