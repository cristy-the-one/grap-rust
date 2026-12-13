use grap::{IndexedKnowledgeGraph, PropertyValue, ShardedGraph};
use serde_json::{json, Value};
use std::path::Path;
use std::process::Command;

fn run(dir: &Path, args: &[&str]) -> Value {
    let output = Command::new(env!("CARGO_BIN_EXE_grap-cli"))
        .arg("--graph-dir")
        .arg(dir)
        .args(["--json", "query", "bus timeout"])
        .args(args)
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    serde_json::from_slice(&output.stdout).unwrap()
}

#[test]
fn cli_preserves_array_output_and_explains_the_selected_local_edge() {
    let directory = tempfile::tempdir().unwrap();
    let dir = directory.path();
    let mut g = IndexedKnowledgeGraph::new_on_disk();
    let tag = g.graph.properties.register("relation");
    let source = g.add_node("bus timeout", None, None);
    let target = g.add_node("TC-9", None, None);
    g.add_edge(
        source,
        target,
        0.99,
        vec![(tag, PropertyValue::Label("mentions".into()))],
    );
    let eid = g.add_edge(
        source,
        target,
        0.7,
        vec![(tag, PropertyValue::Label("verified_by".into()))],
    );
    g.save_to_dir(dir).unwrap();
    let plain = run(dir, &[]);
    assert_eq!(plain[0]["node_id"], source.0);
    assert!(plain[0]["score"].is_number());
    let compact = run(dir, &["--traverse", "--max-results", "1"]);
    assert_eq!(compact.as_array().unwrap().len(), 1);
    let result = run(
        dir,
        &[
            "--explain",
            "--linked-only",
            "--edge",
            "relation=verified_by",
        ],
    );
    let hit = &result["hits"][0];
    assert_eq!(hit["seed"], source.0);
    assert_eq!(hit["node_id"], target.0);
    assert_eq!(hit["graph_strength"], 0.7);
    assert_eq!(hit["path"][0]["edge_id"], eid.0);
    assert_eq!(hit["path"][0]["properties"]["relation"], "verified_by");
}

#[test]
fn cli_qualifies_ids_and_explains_cross_shard_hops() {
    let directory = tempfile::tempdir().unwrap();
    let dir = directory.path();
    let mut g = ShardedGraph::new(3);
    let source = g.add_node("bus timeout", None).unwrap();
    let target = (0..100)
        .map(|i| g.add_node(&format!("TC-{i}"), None).unwrap())
        .find(|id| id.shard != source.shard)
        .unwrap();
    g.router_mut()
        .add_edge_with_properties(
            source,
            target,
            0.5,
            vec![("confidence".into(), PropertyValue::Float(0.9))],
        )
        .unwrap();
    g.router_mut()
        .add_edge_with_properties(
            target,
            source,
            0.6,
            vec![("verifies".into(), PropertyValue::Bool(true))],
        )
        .unwrap();
    g.save_to_dir(dir).unwrap();
    assert_eq!(run(dir, &[])[0]["node_id"], json!(source));
    let report = run(
        dir,
        &["--explain", "--linked-only", "--weight-by", "confidence"],
    );
    assert_eq!(report["stats"]["candidates"], 1);
    let hop = &report["hits"][0]["path"][0];
    assert_eq!(hop["from"], json!(source));
    assert_eq!(hop["to"], json!(target));
    assert_eq!(hop["strength"], 0.5);
    assert_eq!(hop["weight"], 0.9);
    assert_eq!(hop["edge_id"], Value::Null);

    let report = run(
        dir,
        &[
            "--incoming",
            "--edge",
            "verifies=true",
            "--explain",
            "--linked-only",
        ],
    );
    let hit = &report["hits"][0];
    assert_eq!(hit["seed"], json!(source));
    assert_eq!(hit["node_id"], json!(target));
    assert_eq!(hit["path"][0]["reversed"], true);
    assert_eq!(hit["path"][0]["from"], json!(target));
    assert_eq!(hit["path"][0]["to"], json!(source));
    let capped = run(dir, &["--incoming", "--explain", "--max-neighbors", "0"]);
    assert_eq!(capped["stats"]["neighbors_truncated"], true);
}
