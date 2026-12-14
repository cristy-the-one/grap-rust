//! Search Crab Cage evidence without joining its compilation/scoring hot path.
//! cargo run --example crab_memory -- /path/to/crab-out "L0113 comparison"

use std::collections::{BTreeMap, HashMap};
use std::error::Error;
use std::fs;
use std::io::{BufRead, BufReader};
use std::path::Path;

use grap::{FusionWeights, IndexedKnowledgeGraph, NodeId, PropertyValue};
use serde::Deserialize;

#[derive(Deserialize)]
struct Record {
    hash: String,
    status: String,
    #[serde(default)]
    gate: String,
    #[serde(default)]
    proposer: String,
    #[serde(default)]
    note: String,
    #[serde(default)]
    score: Option<f64>,
    #[serde(default)]
    diagnostics: Vec<Diagnostic>,
    failure: Option<CaseFailure>,
}

#[derive(Deserialize, serde::Serialize, PartialOrd, Ord, PartialEq, Eq)]
struct CaseFailure {
    id: String,
    input: String,
    expected: String,
    actual: String,
}

#[derive(Deserialize)]
struct Diagnostic {
    code: String,
    message: String,
}

#[derive(Default)]
struct Failures {
    by_candidate: HashMap<NodeId, CaseFailure>,
    cases: HashMap<String, NodeId>,
}

impl Failures {
    fn export(mut self, graph: &IndexedKnowledgeGraph) -> serde_json::Value {
        let mut counts = BTreeMap::new();
        for case in self.cases.values() {
            for (candidate, _) in graph.neighbors_by_relation(
                *case,
                "evidence",
                PropertyValue::Label("shares_failed_case".into()),
            ) {
                if let Some(failure) = self.by_candidate.remove(&candidate) {
                    *counts.entry(failure).or_insert(0u64) += 1;
                }
            }
        }
        let rows: Vec<_> = counts
            .into_iter()
            .map(|(failure, count)| serde_json::json!({"failure": failure, "count": count}))
            .collect();
        serde_json::json!({"schema": 1, "failures": rows})
    }
}

fn import_run(
    out: &Path,
    mut export: Option<&mut Failures>,
) -> Result<IndexedKnowledgeGraph, Box<dyn Error>> {
    let mut graph = IndexedKnowledgeGraph::new();
    let evidence = graph.graph.properties.register("evidence");
    let mut codes: HashMap<String, NodeId> = HashMap::new();
    let mut cases: HashMap<String, NodeId> = HashMap::new();
    let mut reader = BufReader::new(fs::File::open(out.join("journal.jsonl"))?);
    let mut line = Vec::new();
    for index in 0usize.. {
        line.clear();
        if reader.read_until(b'\n', &mut line)? == 0 {
            break;
        }
        if line.iter().all(u8::is_ascii_whitespace) {
            continue;
        }
        let record: Record = match serde_json::from_slice(&line) {
            Ok(record) => record,
            // Crab Cage permits an incomplete final record after a crash.
            Err(_) if !line.ends_with(b"\n") => break,
            Err(error) => return Err(format!("journal line {}: {error}", index + 1).into()),
        };
        // The 16-hex check stops path traversal through the hash. It is not
        // filesystem containment: a symlink already inside work/ is followed.
        if record.hash.len() != 16 || !record.hash.bytes().all(|b| b.is_ascii_hexdigit()) {
            return Err(format!("invalid candidate hash on line {}", index + 1).into());
        }
        let source_path = out.join("work").join(format!("{}.rs", record.hash));
        let source = if export.is_some() {
            String::new()
        } else {
            match fs::read_to_string(&source_path) {
                Ok(source) => source,
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => String::new(),
                Err(error) => return Err(error.into()),
            }
        };
        let diagnostic_text = record
            .diagnostics
            .iter()
            .map(|d| format!("{} {}", d.code, d.message))
            .collect::<Vec<_>>()
            .join("\n");
        let failure = record
            .failure
            .as_ref()
            .map(|f| {
                format!(
                    "\nfailed case: {}\ninput: {}\nexpected: {}\nactual: {}",
                    f.id, f.input, f.expected, f.actual
                )
            })
            .unwrap_or_default();
        let candidate = graph.add_node(
            &format!("run: {}\njournal line: {}\nhash: {}\njournal status: {}\nscore: {:?}\ngate: {}\nproposer: {}\nnote: {}\nsource: {}\n{}\n{}{failure}",
                out.display(), index + 1, record.hash, record.status, record.score,
                record.gate, record.proposer, record.note,
                source_path.display(), source, diagnostic_text),
            Some(&record.hash), None,
        );
        if let Some(f) = record.failure {
            let case = *cases
                .entry(f.id.clone())
                .or_insert_with(|| graph.add_node(&format!("failed case {}", f.id), None, None));
            let props = || vec![(evidence, PropertyValue::Label("shares_failed_case".into()))];
            graph.add_edge(case, candidate, 1.0, props());
            graph.add_edge(candidate, case, 1.0, props());
            if let Some(rows) = &mut export {
                rows.by_candidate.insert(candidate, f);
            }
        }
        for diagnostic in record.diagnostics {
            let code = *codes.entry(diagnostic.code.clone()).or_insert_with(|| {
                graph.add_node(
                    &format!("diagnostic {}", diagnostic.code),
                    Some(&diagnostic.code),
                    None,
                )
            });
            let props = || vec![(evidence, PropertyValue::Label("shares_diagnostic".into()))];
            graph.add_edge(code, candidate, 1.0, props());
            graph.add_edge(candidate, code, 1.0, props());
        }
    }
    if let Some(rows) = export {
        rows.cases = cases;
    }
    Ok(graph)
}

fn import(out: &Path) -> Result<IndexedKnowledgeGraph, Box<dyn Error>> {
    import_run(out, None)
}

fn main() -> Result<(), Box<dyn Error>> {
    let mut args = std::env::args().skip(1);
    let out = args
        .next()
        .ok_or("usage: crab_memory RUN_DIRECTORY QUERY...")?;
    let query = args.collect::<Vec<_>>().join(" ");
    if query == "--failures-json" {
        let mut failures = Failures::default();
        let graph = import_run(Path::new(&out), Some(&mut failures))?;
        println!("{}", failures.export(&graph));
        return Ok(());
    }
    if query.is_empty() {
        return Err("supply a search query".into());
    }
    let graph = import(Path::new(&out))?;
    for result in graph.search_and_traverse(
        &query,
        5,
        &["evidence"],
        0.0,
        2,
        10,
        FusionWeights::default(),
    ) {
        println!("relevance: {:.4}\n{}\n", result.fused_score, result.text);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn export_counts_equal_wrong_answers_and_omits_source_and_notes() {
        let dir = tempfile::tempdir().unwrap();
        fs::create_dir(dir.path().join("work")).unwrap();
        // An unreadable source must not affect export.
        fs::create_dir(dir.path().join("work/aaaaaaaaaaaaaaaa.rs")).unwrap();
        let mut lines = String::new();
        for (hash, actual) in [
            ("aaaaaaaaaaaaaaaa", "3"),
            ("bbbbbbbbbbbbbbbb", "3"),
            ("cccccccccccccccc", "4"),
        ] {
            let record = serde_json::json!({"hash":hash, "status":"scored", "note":"private", "failure":{
                "id":"a", "input":"1", "expected":"2", "actual":actual
            }});
            lines.push_str(&format!("{record}\n"));
        }
        fs::write(dir.path().join("journal.jsonl"), lines).unwrap();
        let mut rows = Failures::default();
        let graph = import_run(dir.path(), Some(&mut rows)).unwrap();
        let export = rows.export(&graph);
        assert_eq!(export["schema"], 1);
        assert_eq!(export["failures"].as_array().unwrap().len(), 2);
        assert_eq!(export["failures"][0]["count"], 2);
        assert_eq!(export["failures"][0]["failure"]["actual"], "3");
        assert_eq!(export["failures"][1]["count"], 1);
        assert!(!export.to_string().contains("private"));
    }

    #[test]
    fn finds_related_failures_without_sources_or_diagnostics() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("journal.jsonl");
        let mut bytes = concat!(
            r#"{"hash":"aaaaaaaaaaaaaaaa","status":"scored","failure":{"id":"ramp","input":"1","expected":"2","actual":"overflowmarker"}}"#, "\r\n",
            r#"{"hash":"bbbbbbbbbbbbbbbb","status":"scored","failure":{"id":"ramp","input":"1","expected":"2","actual":"3"}}"#, "\n",
            r#"{"hash":"cccccccccccccccc","status":"scored","failure":{"id":"spikes","input":"1","expected":"2","actual":"3"}}"#, "\n"
        ).as_bytes().to_vec();
        bytes.extend_from_slice(b"{\"note\":\"\xf0\x9f");
        fs::write(&path, &bytes).unwrap();
        let graph = import(dir.path()).unwrap();
        assert_eq!(graph.search("overflowmarker", 10).len(), 1);
        let hits = graph.search_and_traverse(
            "overflowmarker",
            5,
            &["evidence"],
            0.0,
            2,
            10,
            FusionWeights::default(),
        );
        assert!(hits
            .iter()
            .any(|r| r.text.contains("bbbbbbbbbbbbbbbb")
                && r.text.contains("expected: 2\nactual: 3")));
        assert!(!hits.iter().any(|r| r.text.contains("cccccccccccccccc")));
        bytes.push(b'\n');
        fs::write(&path, bytes).unwrap();
        assert!(matches!(import(dir.path()), Err(e) if e.to_string().contains("journal line 4")));
    }

    #[test]
    fn retrieves_real_source_and_related_diagnostic_evidence() {
        let dir = tempfile::tempdir().unwrap();
        fs::create_dir(dir.path().join("work")).unwrap();
        fs::write(
            dir.path().join("work/0123456789abcdef.rs"),
            "fn compare_unique_marker() {}",
        )
        .unwrap();
        fs::write(dir.path().join("journal.jsonl"), concat!(
            "{\"hash\":\"0123456789abcdef\",\"status\":\"rejected\",\"diagnostics\":[{\"code\":\"L0113\",\"message\":\"comparison needs dereference\"}]}\n",
            "{\"hash\":\"fedcba9876543210\",\"status\":\"proven\",\"score\":0}\n{\"hash\":"
        )).unwrap();
        let graph = import(dir.path()).unwrap();
        let hits = graph.search("compare_unique_marker", 5);
        assert_eq!(hits.len(), 1);
        assert_eq!(
            graph.graph.node_label(hits[0].node_id),
            Some("0123456789abcdef")
        );
        let related = graph.search_and_traverse(
            "L0113",
            5,
            &["evidence"],
            0.0,
            2,
            10,
            FusionWeights::default(),
        );
        assert!(related
            .iter()
            .any(|r| r.text.contains("comparison needs dereference")));
        assert!(!related.iter().any(|r| r.text.contains("fedcba9876543210")));
    }

    #[test]
    fn refuses_hashes_that_could_escape_the_work_directory() {
        let dir = tempfile::tempdir().unwrap();
        fs::write(
            dir.path().join("journal.jsonl"),
            "{\"hash\":\"../../secret\",\"status\":\"proven\"}\n",
        )
        .unwrap();
        assert!(import(dir.path()).is_err());
    }

    #[test]
    fn traversal_reaches_neighbor_absent_from_text_search_seeds() {
        let dir = tempfile::tempdir().unwrap();
        fs::create_dir(dir.path().join("work")).unwrap();
        let query = "zephyrquartzmarker";
        fs::write(
            dir.path().join("work/aaaaaaaaaaaaaaaa.rs"),
            "fn seed_only() { let _ = \"zephyrquartzmarker\"; }\n",
        )
        .unwrap();
        fs::write(
            dir.path().join("work/bbbbbbbbbbbbbbbb.rs"),
            "fn neighbor_only() { let _ = 1; }\n",
        )
        .unwrap();
        let journal = concat!(
            "{\"hash\":\"aaaaaaaaaaaaaaaa\",\"status\":\"rejected\",\"diagnostics\":[{\"code\":\"E4401\",\"message\":\"shared gate failed\"}]}\n",
            "{\"hash\":\"bbbbbbbbbbbbbbbb\",\"status\":\"rejected\",\"diagnostics\":[{\"code\":\"E4401\",\"message\":\"shared gate failed\"}]}\n",
        );
        assert!(
            !journal.contains(query),
            "the query term must appear only in candidate A's source"
        );
        fs::write(dir.path().join("journal.jsonl"), journal).unwrap();

        let graph = import(dir.path()).unwrap();
        let seeds = graph.search(query, 5);
        let seed_labels: Vec<_> = seeds
            .iter()
            .map(|hit| graph.graph.node_label(hit.node_id))
            .collect();
        assert!(
            seed_labels.contains(&Some("aaaaaaaaaaaaaaaa")),
            "text search should seed candidate A: {seed_labels:?}"
        );
        assert!(
            !seed_labels.contains(&Some("bbbbbbbbbbbbbbbb")),
            "candidate B must not be a text-search seed: {seed_labels:?}"
        );
        assert!(
            !seed_labels.contains(&Some("E4401")),
            "the shared diagnostic must not be a text-search seed: {seed_labels:?}"
        );

        let related = graph.search_and_traverse(
            query,
            5,
            &["evidence"],
            0.0,
            2,
            10,
            FusionWeights::default(),
        );
        let neighbor = related
            .iter()
            .find(|result| result.text.contains("bbbbbbbbbbbbbbbb"))
            .expect("candidate B is reachable only by traversing the shared diagnostic");
        assert!(
            !neighbor.text.contains(query),
            "candidate B text must not contain the query term"
        );
        let diagnostic = related
            .iter()
            .find(|result| result.text.contains("diagnostic E4401"))
            .expect("shared diagnostic is on the path from A to B");
        assert!(
            !diagnostic.text.contains(query),
            "diagnostic text must not contain the query term"
        );
    }
}
