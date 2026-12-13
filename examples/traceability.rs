//! Which tests verify the requirement I found? A synthetic automotive example.
//! Run with an optional new directory to save the graph for grap-cli.

use grap::{HybridWeights, PropertyValue, RetrievalQuery, ShardedGraph};
use std::error::Error;

fn main() -> Result<(), Box<dyn Error>> {
    let mut g = ShardedGraph::new(4);
    let req = g.add_node(
        "REQ-42  When the heartbeat is missing for 300 ms, display a communication warning.",
        Some("Requirement"),
    )?;
    let boundary = g.add_node(
        "TC-17   Pause status frames for 299 ms. The warning must stay off.",
        Some("TestCase"),
    )?;
    let timeout = g.add_node(
        "TC-18   Pause status frames for 300 ms. Check that the warning appears.",
        Some("TestCase"),
    )?;
    let note = g.add_node("NOTE-1  Layout review mentions REQ-42.", Some("Statement"))?;
    for (from, relation, confidence) in [
        (boundary, "verifies", 0.90),
        (timeout, "verifies", 0.95),
        (note, "refers_to", 1.0),
    ] {
        // The automotive projection encodes a known relation as a boolean key.
        g.router_mut().add_edge_with_properties(
            from,
            req,
            1.0,
            vec![
                (relation.into(), PropertyValue::Bool(true)),
                ("confidence".into(), PropertyValue::Float(confidence)),
            ],
        )?;
    }

    let query = RetrievalQuery {
        incoming: true,
        include_seeds: false,
        max_depth: 1,
        weights: HybridWeights {
            traversal_weight_property: Some("confidence".into()),
            ..Default::default()
        },
        ..RetrievalQuery::new("heartbeat")
    }
    .where_property("verifies", PropertyValue::Bool(true));
    let report = g.retrieve(&query);
    println!("Which tests verify the heartbeat requirement?\n");
    println!("{}\n", g.read_blob(req)?);
    for hit in &report.hits {
        let edge = &hit.path[0];
        println!("{}", hit.text);
        println!(
            "        verifies REQ-42   confidence {:.2}   shard {} -> {}",
            edge.weight, edge.from.shard.0, edge.to.shard.0
        );
    }
    println!(
        "\n{} test links found. Execution results are outside this graph.",
        report.hits.len()
    );

    if let Some(path) = std::env::args_os().nth(1) {
        let path = std::path::Path::new(&path);
        std::fs::create_dir(path)?;
        g.save_to_dir(path)?;
        println!("Saved to {}", path.display());
    }
    Ok(())
}
