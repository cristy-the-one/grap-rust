//! Python request and response conversion shared by both graph layouts.

use crate::indexed_graph::py_to_property_value;
use grap::{FusionMode, HybridWeights, PropertyFilter, PropertyValue, RetrievalReport};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use std::collections::BTreeMap;

/// Reusable query for graph.retrieve(). All limits except the final limit
/// control candidate selection. edge_equals matches exact typed values.
/// edge_ranges maps each property to an inclusive (min, max) pair.
#[pyclass(frozen)]
pub struct RetrievalQuery {
    text: String,
    vector: Option<Vec<f32>>,
    options: grap::RetrievalQuery<'static>,
}

#[pymethods]
impl RetrievalQuery {
    #[new]
    #[pyo3(signature = (text, *, vector=None, phrase_gap=None, max_seeds=10,
        required_properties=vec![], edge_equals=None, edge_ranges=None,
        min_strength=0.0, incoming=false, max_depth=3, max_neighbors=None, include_seeds=true, limit=20,
        text_weight=0.4, vector_weight=0.4, graph_weight=0.2, centrality_weight=0.0,
        traversal_weight_property=None, fusion_mode="rrf", rrf_k=60.0))]
    #[expect(
        clippy::too_many_arguments,
        reason = "keyword-only Python request options"
    )]
    fn new(
        text: String,
        vector: Option<Vec<f32>>,
        phrase_gap: Option<u32>,
        max_seeds: usize,
        required_properties: Vec<String>,
        edge_equals: Option<&Bound<'_, PyDict>>,
        edge_ranges: Option<BTreeMap<String, (f64, f64)>>,
        min_strength: f64,
        incoming: bool,
        max_depth: u32,
        max_neighbors: Option<usize>,
        include_seeds: bool,
        limit: usize,
        text_weight: f64,
        vector_weight: f64,
        graph_weight: f64,
        centrality_weight: f64,
        traversal_weight_property: Option<String>,
        fusion_mode: &str,
        rrf_k: f64,
    ) -> PyResult<Self> {
        let mode = match fusion_mode {
            "linear" => FusionMode::Linear,
            "rrf" if rrf_k.is_finite() && rrf_k >= 0.0 => FusionMode::Rrf { k: rrf_k },
            "rrf" => {
                return Err(PyValueError::new_err(
                    "rrf_k must be finite and nonnegative",
                ))
            }
            _ => {
                return Err(PyValueError::new_err(
                    "fusion_mode must be 'linear' or 'rrf'",
                ))
            }
        };
        if !min_strength.is_finite() || vector.iter().flatten().any(|v| !v.is_finite()) {
            return Err(PyValueError::new_err(
                "min_strength and vector must be finite",
            ));
        }
        if [text_weight, vector_weight, graph_weight, centrality_weight]
            .iter()
            .any(|&v| !v.is_finite() || v < 0.0)
        {
            return Err(PyValueError::new_err(
                "weights must be finite and nonnegative",
            ));
        }
        let filters = edge_filters(required_properties, edge_equals, edge_ranges)?;
        let weights = HybridWeights {
            text: text_weight,
            vector: vector_weight,
            graph: graph_weight,
            centrality: centrality_weight,
            traversal_weight_property,
            mode,
        };
        let options = grap::RetrievalQuery {
            phrase_gap,
            max_seeds,
            filters,
            min_strength,
            incoming,
            max_depth,
            max_neighbors,
            include_seeds,
            limit,
            weights,
            ..grap::RetrievalQuery::new("")
        };
        Ok(Self {
            text,
            vector,
            options,
        })
    }
}

impl RetrievalQuery {
    pub fn request(&self) -> grap::RetrievalQuery<'_> {
        grap::RetrievalQuery {
            text: &self.text,
            vector: self.vector.as_deref(),
            ..self.options.clone()
        }
    }
}

pub fn to_python<'py, N: Copy, I: IntoPyObject<'py>>(
    py: Python<'py>,
    report: RetrievalReport<'_, N>,
    id: impl Fn(N) -> I,
) -> PyResult<Bound<'py, PyDict>> {
    let output = PyDict::new(py);
    let stats = PyDict::new(py);
    stats.set_item("text_seeds", report.stats.text_seeds)?;
    stats.set_item("vector_seeds", report.stats.vector_seeds)?;
    stats.set_item("seeds", report.stats.seeds)?;
    stats.set_item("candidates", report.stats.candidates)?;
    stats.set_item("neighbors_truncated", report.stats.neighbors_truncated)?;
    output.set_item("stats", stats)?;
    let hits = PyList::empty(py);
    for hit in report.hits {
        let row = PyDict::new(py);
        row.set_item("node", id(hit.node))?;
        row.set_item("seed", id(hit.seed))?;
        row.set_item("text", hit.text)?;
        row.set_item("label", hit.label)?;
        row.set_item("text_score", hit.text_score)?;
        row.set_item("vector_score", hit.vector_score)?;
        row.set_item("graph_strength", hit.graph_strength)?;
        row.set_item("centrality_score", hit.centrality_score)?;
        row.set_item("fused_score", hit.fused_score)?;
        row.set_item("channel_ranks", hit.channel_ranks)?;
        row.set_item("path", path_to_python(py, hit.path, &id)?)?;
        hits.append(row)?;
    }
    output.set_item("hits", hits)?;
    Ok(output)
}

fn edge_filters(
    required_properties: Vec<String>,
    edge_equals: Option<&Bound<'_, PyDict>>,
    edge_ranges: Option<BTreeMap<String, (f64, f64)>>,
) -> PyResult<Vec<(String, PropertyFilter)>> {
    let mut filters: Vec<_> = required_properties
        .into_iter()
        .map(|name| (name, PropertyFilter::Exists))
        .collect();
    if let Some(dict) = edge_equals {
        for (name, value) in dict.iter() {
            filters.push((
                name.extract()?,
                PropertyFilter::Equals(py_to_property_value(&value)?),
            ));
        }
    }
    for (name, (min, max)) in edge_ranges.unwrap_or_default() {
        if !min.is_finite() || !max.is_finite() || min > max {
            return Err(PyValueError::new_err(format!(
                "invalid numeric range for {name}"
            )));
        }
        filters.push((name, PropertyFilter::Range { min, max }));
    }

    Ok(filters)
}

/// A single typed hop for trace_paths. label constrains the reached node.
#[pyclass(frozen)]
#[derive(Clone)]
pub struct PathStep(pub grap::PathStep);

#[pymethods]
impl PathStep {
    #[new]
    #[pyo3(signature = (*, incoming=false, label=None, required_properties=vec![], edge_equals=None, edge_ranges=None, min_strength=0.0))]
    fn new(
        incoming: bool,
        label: Option<String>,
        required_properties: Vec<String>,
        edge_equals: Option<&Bound<'_, PyDict>>,
        edge_ranges: Option<BTreeMap<String, (f64, f64)>>,
        min_strength: f64,
    ) -> PyResult<Self> {
        if !min_strength.is_finite() {
            return Err(PyValueError::new_err("min_strength must be finite"));
        }
        Ok(Self(grap::PathStep {
            incoming,
            label,
            min_strength,
            filters: edge_filters(required_properties, edge_equals, edge_ranges)?,
        }))
    }
}

fn path_to_python<'py, N: Copy, I: IntoPyObject<'py>>(
    py: Python<'py>,
    hops: Vec<grap::EvidenceHop<'_, N>>,
    id: &impl Fn(N) -> I,
) -> PyResult<Bound<'py, PyList>> {
    let path = PyList::empty(py);
    for hop in hops {
        let edge = PyDict::new(py);
        edge.set_item("from", id(hop.from))?;
        edge.set_item("to", id(hop.to))?;
        edge.set_item("reversed", hop.reversed)?;
        edge.set_item("edge_id", hop.edge_id.map(|eid| eid.0))?;
        edge.set_item("strength", hop.strength)?;
        edge.set_item("weight", hop.weight)?;
        let properties = PyDict::new(py);
        for (key, value) in hop.properties {
            if properties.contains(key)? {
                continue;
            }
            match value {
                PropertyValue::Label(v) => properties.set_item(key, v)?,
                PropertyValue::Int(v) => properties.set_item(key, *v)?,
                PropertyValue::Float(v) => properties.set_item(key, *v)?,
                PropertyValue::Bool(v) => properties.set_item(key, *v)?,
            }
        }
        edge.set_item("properties", properties)?;
        path.append(edge)?;
    }

    Ok(path)
}

pub fn paths_to_python<'py, N: Copy, I: IntoPyObject<'py>>(
    py: Python<'py>,
    report: grap::PathReport<'_, N>,
    id: impl Fn(N) -> I,
) -> PyResult<Bound<'py, PyDict>> {
    let output = PyDict::new(py);
    let paths = PyList::empty(py);
    for path in report.paths {
        paths.append(path_to_python(py, path, &id)?)?;
    }
    output.set_item("paths", paths)?;
    output.set_item("widths", report.widths)?;
    Ok(output)
}
