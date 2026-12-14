use grap::{
    FusionMode, FusionWeights, HybridWeights, IndexedKnowledgeGraph, PropertyValue, RetrievalQuery,
    ShardedGraph,
};

#[test]
fn result_limit_is_applied_after_ranking_for_all_entry_points() {
    let mut g = IndexedKnowledgeGraph::new();
    g.add_node(
        "bus timeout on an unrelated diagnostic device with a long description",
        None,
        None,
    );
    let best = g.add_node("bus timeout bus timeout bus timeout", None, None);
    for mode in [FusionMode::Linear, FusionMode::Rrf { k: 60.0 }] {
        let w = FusionWeights {
            text: 1.0,
            graph: 0.0,
            mode,
        };
        let hybrid = HybridWeights {
            text: 1.0,
            vector: 0.0,
            graph: 0.0,
            mode,
            ..Default::default()
        };
        for hits in [
            g.search_and_traverse("bus timeout", 2, &[], 0.0, 0, 1, w),
            g.phrase_search_and_traverse("bus timeout", 8, 2, &[], 0.0, 0, 1, w),
            g.search_and_traverse_hybrid("bus timeout", None, 2, &[], 0.0, 0, 1, hybrid),
        ] {
            assert_eq!(hits.len(), 1);
            assert_eq!(hits[0].graph_result.node_id, best);
        }
    }
}

#[test]
fn sharded_graph_ranks_once_and_does_not_invent_text_hits() {
    let mut g = ShardedGraph::new(3);
    let seed = g.add_node("uniqueseed", None).unwrap();
    let child = g.add_node("unrelated", None).unwrap();
    g.add_edge(seed, child, 0.8, vec![]).unwrap();
    let hits = g.search_and_traverse("uniqueseed", 1, &[], 0.0, 1, 2);
    assert_eq!(hits.len(), 2);
    assert_eq!(hits[1].text_score, 0.0);
    assert!((hits[0].fused_score - 1.0 / 61.0).abs() < 1e-12);
    assert!((hits[1].fused_score - 0.4 / 62.0).abs() < 1e-12);
}

#[test]
fn hybrid_from_a_vector_seed_traverses_remote_and_local_edges() {
    let mut g = ShardedGraph::new(3);
    let seed = g
        .add_node_with_embedding("entry", None, Some(&[1., 0.]))
        .unwrap();
    let remote = (0..100)
        .map(|i| g.add_node(&format!("remote{i}"), None).unwrap())
        .find(|id| id.shard != seed.shard)
        .unwrap();
    let end = (0..100)
        .map(|i| g.add_node(&format!("target{i}"), None).unwrap())
        .find(|id| id.shard == remote.shard)
        .unwrap();
    for (from, to, w) in [(seed, remote, 0.9), (remote, end, 0.7)] {
        g.router_mut()
            .add_edge_with_properties(
                from,
                to,
                0.5,
                vec![("confidence".into(), PropertyValue::Float(w))],
            )
            .unwrap();
    }
    let check = |g: &ShardedGraph| {
        let w = HybridWeights {
            traversal_weight_property: Some("confidence".into()),
            ..Default::default()
        };
        let hits =
            g.search_and_traverse_hybrid("", Some(&[1., 0.]), 1, &["confidence"], 0.4, 2, 10, w);
        assert_eq!(hits.len(), 3);
        let last = hits.iter().find(|h| h.node == end).unwrap();
        assert!((last.graph_strength - 0.63).abs() < 1e-12);
        assert!(
            matches!(last.path.as_slice(), [grap::shard::ShardedPathHop::CrossShard{from, to, ..}, grap::shard::ShardedPathHop::Local(_)] if *from == seed && *to == remote)
        );
    };
    check(&g);
    let dir = tempfile::tempdir().unwrap();
    g.save_to_dir(dir.path()).unwrap();
    check(&ShardedGraph::load_from_dir(dir.path()).unwrap());
}

#[test]
fn zero_seeds_disables_vector_expansion_too() {
    let mut g = IndexedKnowledgeGraph::new();
    g.add_node("node", None, Some(&[1., 0.]));
    assert!(g
        .search_and_traverse_hybrid_default("", Some(&[1., 0.]), 0, &[], 0.0, 2, 10)
        .is_empty());
}

#[test]
fn global_centrality_tracks_local_and_cross_shard_edges_after_deletion() {
    let mut single = IndexedKnowledgeGraph::new();
    let mut cluster = ShardedGraph::new(4);
    let mut local = Vec::new();
    let mut global = Vec::new();
    for i in 0..32 {
        let text = format!("control unit {i}");
        local.push(single.add_node(&text, None, None));
        global.push(cluster.add_node(&text, None).unwrap());
    }
    for i in 0..31 {
        for j in [i + 1, 31] {
            single.add_edge(local[i], local[j], 0.8, vec![]);
            cluster.add_edge(global[i], global[j], 0.8, vec![]).unwrap();
        }
    }
    assert!(cluster.ghost_edge_count() > 0);
    single.remove_node(local[7]);
    cluster.remove_node(global[7]).unwrap();
    let expected = grap::ranking::pagerank(&single.graph, None, 0.85, 30);
    for mode in [FusionMode::Linear, FusionMode::Rrf { k: 3.0 }] {
        let query = RetrievalQuery {
            max_seeds: 100,
            limit: 100,
            max_depth: 0,
            weights: HybridWeights {
                text: 0.,
                graph: 0.,
                vector: 0.,
                centrality: 1.,
                mode,
                ..Default::default()
            },
            ..RetrievalQuery::new("control")
        };
        let report = cluster.retrieve(&query);
        assert_eq!(report.hits.len(), 31);
        assert_eq!(report.hits[0].node, global[31]);
        for (rank, hit) in report.hits.iter().enumerate() {
            let i = global.iter().position(|&id| id == hit.node).unwrap();
            assert!((hit.centrality_score - expected[i]).abs() < 1e-12);
            let score = match mode {
                FusionMode::Linear => expected[i],
                FusionMode::Rrf { k } => 1.0 / (k + (rank + 1) as f64),
            };
            assert!((hit.fused_score - score).abs() < 1e-12);
        }
        let page = single.retrieve(&RetrievalQuery { limit: 1, ..query });
        assert_eq!(page.hits[0].node, local[31]);
    }
}

#[test]
fn global_seed_selection_deduplicates_channels_and_retains_negative_cosine() {
    let mut g = ShardedGraph::new(4);
    let first = g
        .add_node_with_embedding("uniqueseed", None, Some(&[1., 0.]))
        .unwrap();
    let opposite = g
        .add_node_with_embedding("opposite", None, Some(&[-1., 0.]))
        .unwrap();
    for i in 0..30 {
        g.add_node_with_embedding(&format!("other{i}"), None, Some(&[0., 1.]))
            .unwrap();
    }
    g.add_edge(first, opposite, 0.8, vec![]).unwrap();
    let q = RetrievalQuery {
        vector: Some(&[1., 0.]),
        max_seeds: 1,
        limit: 50,
        weights: HybridWeights {
            mode: FusionMode::Linear,
            ..Default::default()
        },
        ..RetrievalQuery::new("uniqueseed")
    };
    let report = g.retrieve(&q);
    assert_eq!(
        (
            report.stats.text_seeds,
            report.stats.vector_seeds,
            report.stats.seeds
        ),
        (1, 1, 1)
    );
    assert_eq!(report.hits.len(), 2);
    assert_eq!(report.hits[1].node, opposite);
    assert_eq!(report.hits[1].vector_score, -1.0);
    assert_eq!(report.hits[1].seed, first);
    let negatives = g.retrieve(&RetrievalQuery {
        max_seeds: 32,
        limit: 32,
        ..q
    });
    assert_eq!(
        negatives
            .hits
            .iter()
            .find(|h| h.node == opposite)
            .unwrap()
            .vector_score,
        -1.0
    );
}

#[test]
fn output_pages_match_exhaustive_fusion_even_when_depth_and_id_ties_disagree() {
    let mut g = IndexedKnowledgeGraph::new();
    let nodes: Vec<_> = (0..35)
        .map(|i| g.add_node(if i >= 32 { "entry" } else { "linked" }, None, None))
        .collect();
    // At a strength tie, a descendant with a smaller id can beat the
    // first-popped route, even when the requested page is tiny.
    for i in 1..nodes.len() {
        g.add_edge(
            nodes[i],
            nodes[i - 1],
            if i % 5 == 0 { 0.9 } else { 1.0 },
            vec![],
        );
    }
    for mode in [FusionMode::Linear, FusionMode::Rrf { k: 10.0 }] {
        for include_seeds in [true, false] {
            let mut query = RetrievalQuery {
                max_depth: 40,
                max_seeds: 3,
                limit: usize::MAX,
                include_seeds,
                weights: HybridWeights {
                    mode,
                    ..Default::default()
                },
                ..RetrievalQuery::new("entry")
            };
            let signature = |q: &RetrievalQuery<'_>| {
                g.retrieve(q)
                    .hits
                    .into_iter()
                    .map(|r| (r.node, r.fused_score, r.channel_ranks))
                    .collect::<Vec<_>>()
            };
            let expected = signature(&query);
            for n in 0..=expected.len() {
                query.limit = n;
                assert_eq!(signature(&query), expected[..n]);
            }
        }
    }
}

#[test]
fn explicit_neighbor_budget_reports_omissions_and_exact_fits() {
    let mut g = IndexedKnowledgeGraph::new();
    let seed = g.add_node("entry", None, None);
    for _ in 0..3 {
        let next = g.add_node("neighbor", None, None);
        g.add_edge(seed, next, 0.9, vec![]);
    }
    for cap in [0, 1, 2, 3, usize::MAX] {
        let report = g.retrieve(&RetrievalQuery {
            max_neighbors: Some(cap),
            include_seeds: false,
            limit: 1,
            ..RetrievalQuery::new("entry")
        });
        assert_eq!(report.stats.neighbors_truncated, cap < 3);
        assert_eq!(report.stats.candidates, cap.min(3));
        assert_eq!(report.hits.len(), cap.min(1));
    }
}

#[test]
fn incoming_evidence_keeps_edge_direction_and_survives_topology_changes() {
    let mut g = ShardedGraph::new(4);
    let req = g.add_node("timeout", None).unwrap();
    let case = (0..100)
        .map(|i| g.add_node(&format!("case{i}"), None).unwrap())
        .find(|id| id.shard != req.shard)
        .unwrap();
    let setup = (0..100)
        .map(|i| g.add_node(&format!("setup{i}"), None).unwrap())
        .find(|id| id.shard == case.shard)
        .unwrap();
    let query = RetrievalQuery {
        incoming: true,
        include_seeds: false,
        max_depth: 2,
        weights: HybridWeights {
            traversal_weight_property: Some("confidence".into()),
            ..Default::default()
        },
        ..RetrievalQuery::new("timeout")
    }
    .where_property("approved", PropertyValue::Bool(true))
    .where_in_range("revision", 2., 4.);
    let props = |confidence| {
        vec![
            ("approved".into(), PropertyValue::Bool(true)),
            ("revision".into(), PropertyValue::Int(3)),
            ("confidence".into(), PropertyValue::Float(confidence)),
        ]
    };
    g.router_mut()
        .add_edge_with_properties(case, req, 0.5, props(0.7))
        .unwrap();
    g.router_mut()
        .add_edge_with_properties(setup, case, 0.5, props(0.8))
        .unwrap();
    let saved = g.ghost_edges_snapshot();
    let check = |g: &ShardedGraph, req, case, setup, expected: f64| {
        let report = g.retrieve(&query);
        assert_eq!(report.hits.len(), 2);
        let last = &report.hits[1];
        assert_eq!((last.seed, last.node), (req, setup));
        assert_eq!(last.path.len(), 2);
        assert!(last.path.iter().all(|edge| edge.reversed));
        assert_eq!((last.path[0].from, last.path[0].to), (case, req));
        assert_eq!((last.path[1].from, last.path[1].to), (setup, case));
        assert!((last.graph_strength - expected * 0.8).abs() < 1e-12);
    };
    check(&g, req, case, setup, 0.7);
    // Warm reverse lookups must see inserts, replacement snapshots and deletion.
    g.router_mut()
        .add_edge_with_properties(case, req, 0.5, props(0.9))
        .unwrap();
    check(&g, req, case, setup, 0.9);
    g.restore_ghost_edges(saved);
    check(&g, req, case, setup, 0.7);
    let dir = tempfile::tempdir().unwrap();
    g.save_to_dir(dir.path()).unwrap();
    let mut g = ShardedGraph::load_from_dir(dir.path()).unwrap();
    check(&g, req, case, setup, 0.7);
    let plan = g.plan_rebalance(2);
    let ids = g.router_mut().execute_rebalance_with_mapping(plan).unwrap();
    check(&g, ids[&req], ids[&case], ids[&setup], 0.7);
    g.remove_node(ids[&case]).unwrap();
    assert!(g.retrieve(&query).hits.is_empty());
}
