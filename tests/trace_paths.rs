use grap::{IndexedKnowledgeGraph, NodeId, PathStep, PropertyFilter, PropertyValue, ShardedGraph};

fn step(key: &str, incoming: bool, label: &str) -> PathStep {
    PathStep {
        incoming,
        label: Some(label.into()),
        filters: vec![(
            key.into(),
            PropertyFilter::Equals(PropertyValue::Bool(true)),
        )],
        ..Default::default()
    }
}

#[test]
fn exact_paths_keep_parallel_edges_revisits_and_gaps() {
    let mut g = IndexedKnowledgeGraph::new();
    let req = g.add_node("R", Some("Requirement"), None);
    let test = g.add_node("T", Some("Test"), None);
    let note = g.add_node("N", Some("Note"), None);
    let verifies = g.graph.properties.register("verifies");
    let about = g.graph.properties.register("about");
    for (from, weight) in [(test, 0.4), (note, 1.0), (test, 0.8)] {
        g.add_edge(
            from,
            req,
            weight,
            vec![(verifies, PropertyValue::Bool(true))],
        );
    }
    g.add_edge(test, req, 0.9, vec![(about, PropertyValue::Bool(true))]);
    let mut steps = vec![
        step("verifies", true, "Test"),
        step("about", false, "Requirement"),
    ];
    let report = g.trace_paths(req, &steps, 4).unwrap();
    assert_eq!(report.widths, [2, 2]);
    assert_eq!(report.paths.len(), 2);
    assert_ne!(report.paths[0][0].edge_id, report.paths[1][0].edge_id);
    for path in &report.paths {
        assert_eq!((path[0].from, path[0].to), (test, req));
        assert!(path[0].reversed && !path[1].reversed);
        assert_eq!(path[1].to, req);
    }
    assert!(g.trace_paths(req, &steps, 3).is_err());
    steps[0].min_strength = 0.5;
    steps.push(step("missing", true, "Test"));
    steps.push(step("about", false, "Requirement"));
    let gap = g.trace_paths(req, &steps, 2).unwrap();
    assert_eq!(gap.widths, [1, 1, 0, 0]);
    assert!(gap.paths.is_empty());
    assert_eq!(g.trace_paths(req, &[], 0).unwrap().paths.len(), 1);
    assert!(g.trace_paths(NodeId(u32::MAX), &steps, 9).is_err());
    g.remove_node(test);
    assert!(g.trace_paths(test, &steps, 9).is_err());
    assert_eq!(g.trace_paths(req, &steps, 9).unwrap().widths, [0; 4]);
}

#[test]
fn mixed_local_and_remote_paths_share_a_run_without_losing_tests() {
    let mut g = ShardedGraph::new(3);
    let req = g.add_node("one", Some("Requirement")).unwrap();
    let run = g.add_node("two", Some("Run")).unwrap();
    let mut tests = vec![];
    for i in 0..100 {
        let t = g.add_node(&format!("test{i}"), Some("Test")).unwrap();
        if !tests
            .iter()
            .any(|id: &grap::GlobalNodeId| id.shard == t.shard)
        {
            tests.push(t);
            for (to, name) in [(req, "verifies"), (run, "in_run")] {
                g.router_mut()
                    .add_edge_with_properties(
                        t,
                        to,
                        0.9,
                        vec![(name.into(), PropertyValue::Bool(true))],
                    )
                    .unwrap();
            }
        }
        if tests.len() == 3 {
            break;
        }
    }
    assert_eq!(tests.len(), 3);
    let steps = [step("verifies", true, "Test"), step("in_run", false, "Run")];
    let check = |g: &ShardedGraph| {
        let report = g.trace_paths(req, &steps, 6).unwrap();
        assert_eq!(report.widths, [3, 3]);
        for t in &tests {
            let path = report.paths.iter().find(|p| p[0].from == *t).unwrap();
            assert_eq!(path[0].edge_id.is_some(), t.shard == req.shard);
            assert_eq!(path[0].properties[0].0, "verifies");
            assert_eq!((path[1].from, path[1].to), (*t, run));
            assert_eq!(path[1].properties[0].0, "in_run");
        }
    };
    check(&g);
    let dir = tempfile::tempdir().unwrap();
    g.save_to_dir(dir.path()).unwrap();
    check(&ShardedGraph::load_from_dir(dir.path()).unwrap());
}
