//! Search must reflect the last successful save even across backend switches.
use grap::{IndexedKnowledgeGraph, NodeId};

#[test]
fn replacing_a_snapshot_changes_both_blob_and_searchable_text() {
    let dir = tempfile::tempdir().unwrap();
    let mut previous = Vec::new();
    for (disk, text) in [
        (true, "alpha"),
        (false, "beta"),
        (false, "gamma"),
        (true, "delta"),
        (true, "epsilon"),
    ] {
        let mut graph = if disk {
            IndexedKnowledgeGraph::new_on_disk()
        } else {
            IndexedKnowledgeGraph::new()
        };
        let node = graph.add_node(text, None, None);
        let deleted = graph.add_node("obsolete", None, None);
        assert!(graph.remove_node(deleted));
        graph.save_to_dir(dir.path()).unwrap();
        assert_eq!(dir.path().join("text_index/manifest.json").is_file(), disk);

        for restored in [
            IndexedKnowledgeGraph::load_from_dir(dir.path()).unwrap(),
            IndexedKnowledgeGraph::load_mmap(dir.path()).unwrap(),
        ] {
            assert_eq!(restored.read_blob(node), text);
            let hits = restored.search(text, 2);
            assert_eq!(hits.len(), 1);
            assert_eq!(hits[0].node_id, NodeId(0));
            assert!(restored.search("obsolete", 1).is_empty());
            for &old in &previous {
                assert!(restored.search(old, 1).is_empty());
            }
        }
        previous.push(text);
    }
}
