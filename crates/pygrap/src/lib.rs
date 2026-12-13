//! pygrap - Python bindings for the grap knowledge graph engine.
//!
//! This is currently an internal / WIP tool. It is not published on PyPI.

use pyo3::prelude::*;

mod cargo_facts;
mod errors;
mod indexed_graph;
mod lifecycle;
mod probe_sites;
mod retrieval;
mod rust_evidence;
mod sharded_graph;
mod state_sites;
mod wire;

pub use errors::GraphError;

/// Python module exposed as `import pygrap`
#[pymodule]
fn pygrap(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("__version__", env!("CARGO_PKG_VERSION"))?;

    // Register custom exception
    m.add("GraphError", m.py().get_type::<GraphError>())?;

    // Register classes
    m.add_class::<retrieval::RetrievalQuery>()?;
    m.add_class::<retrieval::PathStep>()?;
    m.add_class::<indexed_graph::IndexedKnowledgeGraph>()?;
    m.add_class::<indexed_graph::QueryResult>()?;
    m.add_class::<indexed_graph::MergeReport>()?;
    m.add_class::<indexed_graph::TraversalResult>()?;
    m.add_class::<sharded_graph::ShardedGraph>()?;
    m.add_class::<sharded_graph::RebalancePlanPy>()?;
    m.add_class::<sharded_graph::ShardedQueryResult>()?;
    m.add_class::<lifecycle::Workspace>()?;
    m.add_class::<lifecycle::Version>()?;
    m.add_class::<lifecycle::Activation>()?;
    m.add_class::<lifecycle::AuditEvent>()?;
    m.add_class::<lifecycle::RunRecord>()?;
    m.add_class::<lifecycle::ReconstructionReport>()?;
    m.add_class::<lifecycle::RetentionReport>()?;

    m.add_function(wrap_pyfunction!(version, m)?)?;
    m.add_function(wrap_pyfunction!(rust_evidence::rust_evidence, m)?)?;
    m.add_function(wrap_pyfunction!(probe_sites::probe_sites, m)?)?;
    m.add_function(wrap_pyfunction!(cargo_facts::cargo_facts, m)?)?;
    m.add_function(wrap_pyfunction!(cargo_facts::cargo_test_layout, m)?)?;
    m.add_function(wrap_pyfunction!(state_sites::state_sites, m)?)?;

    // Register wire submodule
    wire::register(m)?;

    Ok(())
}

/// Returns the version of the pygrap bindings.
#[pyfunction]
fn version() -> &'static str {
    env!("CARGO_PKG_VERSION")
}

// A damaged or partial saved graph must fail to open, never become a fresh
// empty graph that a subsequent save could overwrite. Empty workdirs are valid.
fn existing_graph_path(dir: &std::path::Path) -> bool {
    [
        "graph",
        "text_index",
        "vector_index",
        "manifest.json",
        "shards",
        "graph.meta",
        "graph.topo",
    ]
    .iter()
    .any(|entry| dir.join(entry).exists())
}
