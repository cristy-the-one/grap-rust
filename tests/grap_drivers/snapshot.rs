//! Observe what the saved graph and text index say about node zero.
use grap::{IndexedKnowledgeGraph, NodeId};

pub struct Driver {
    opened: Option<IndexedKnowledgeGraph>,
    folder: tempfile::TempDir,
}

impl Default for Driver {
    fn default() -> Self {
        Self {
            opened: None,
            folder: tempfile::tempdir().unwrap(),
        }
    }
}

impl Driver {
    pub fn step(&mut self, event: &str, _us: u64) -> i32 {
        match event {
            "save_disk" | "save_memory" => {
                let (mut graph, text) = if event == "save_disk" {
                    (IndexedKnowledgeGraph::new_on_disk(), "alpha")
                } else {
                    (IndexedKnowledgeGraph::new(), "beta")
                };
                graph.add_node(text, None, None);
                graph.save_to_dir(self.folder.path()).unwrap();
                0
            }
            "open" => {
                let graph = IndexedKnowledgeGraph::load_from_dir(self.folder.path()).unwrap();
                let content = match graph.read_blob(NodeId(0)) {
                    "alpha" => 1,
                    "beta" => 2,
                    _ => -1,
                };
                self.opened = Some(graph);
                content
            }
            "search" => {
                let graph = self.opened.as_ref().unwrap();
                let found = |term| {
                    let hits = graph.search(term, 2);
                    i32::from(hits.len() == 1 && hits[0].node_id == NodeId(0))
                };
                found("alpha") | (found("beta") << 1)
            }
            _ => panic!("unexpected event"),
        }
    }
}
