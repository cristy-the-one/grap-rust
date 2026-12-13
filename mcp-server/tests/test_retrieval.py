"""Exercise native retrieval through both graph layouts and the context tool."""

import json
import math
import random

import pygrap
import pytest

from grap_mcp.application import GrapApplication


def make_graph(path, sharded):
    graph = (pygrap.ShardedGraph(str(path), 3) if sharded
             else pygrap.IndexedKnowledgeGraph(str(path)))
    req = graph.add_node("bus timeout", embedding=[1.0, 0.0])
    for i in range(100):
        test = graph.add_node(f"TC-{i} inspect event log", label="TestCase")
        if not sharded or test[0] != req[0]:
            break
    else:
        pytest.fail("fixture needs a ghost edge")
    # Same endpoints, same stored strength, different semantics.
    graph.add_edge(req, test, 0.6, {"relation": "mentions", "confidence": 0.99})
    graph.add_edge(req, test, 0.6, {
        "relation": "verified_by", "confidence": 0.85, "reviewed": True, "revision": 7,
    })
    return graph, req, test


@pytest.mark.parametrize("sharded", [False, True])
def test_report_identifies_the_actual_edge_and_its_weight(tmp_path, sharded):
    path = tmp_path / "graph"
    graph, req, test = make_graph(path, sharded)
    query = pygrap.RetrievalQuery(
        "bus timeout", phrase_gap=5, vector=[1.0, 0.0], max_seeds=1,
        edge_equals={"relation": "verified_by", "reviewed": True},
        edge_ranges={"revision": (7, 7)}, required_properties=["confidence"],
        traversal_weight_property="confidence", include_seeds=False, min_strength=0.5,
    )
    report = graph.retrieve(query)
    assert report["stats"] == {
        "text_seeds": 1, "vector_seeds": 1, "seeds": 1, "candidates": 1,
        "neighbors_truncated": False,
    }
    hit, = report["hits"]
    assert hit["label"] == "TestCase"
    assert hit["node"] == test and hit["seed"] == req
    assert hit["text_score"] == 0.0 and hit["graph_strength"] == 0.85
    assert hit["channel_ranks"] == [("graph", 1)]
    assert hit["fused_score"] == pytest.approx(0.2 / 61)
    hop, = hit["path"]
    assert hop["from"] == req and hop["to"] == test
    assert hop["weight"] == 0.85 and hop["strength"] == 0.6
    assert (hop["edge_id"] is None) == sharded
    assert hop["properties"] == {
        "relation": "verified_by", "confidence": 0.85, "reviewed": True, "revision": 7,
    }
    assert hop["properties"]["reviewed"] is True
    assert type(hop["properties"]["revision"]) is int
    graph.save()
    loaded = (pygrap.ShardedGraph(str(path), 3) if sharded
              else pygrap.IndexedKnowledgeGraph(str(path)))
    assert loaded.retrieve(query) == report
    assert not graph.retrieve(pygrap.RetrievalQuery(
        "timeout", min_strength=0.7, include_seeds=False,
        traversal_weight_property="confidence",
    ))["hits"]


@pytest.mark.parametrize("sharded", [False, True])
def test_context_explains_the_winning_route_without_splitting_it(tmp_path, sharded):
    graph, req, test = make_graph(tmp_path / "graph", sharded)
    app = GrapApplication()
    app._state.set_kg(graph)
    kwargs = dict(explain=True, include_seeds=False, edge_equals={"relation": "verified_by"},
                  traversal_weight_property="confidence")
    report = app.get_context_bundle("timeout", **kwargs)
    assert report["status"] == "ok", report
    hit, = report["bundle"]
    assert hit["node"] == test
    assert hit["label"] == "TestCase"
    assert hit["evidence"]["seed"] == req
    assert hit["evidence"]["path"][0]["properties"]["relation"] == "verified_by"
    assert hit["evidence"]["graph_strength"] == 0.85
    assert report["tokens_used"] > len(hit["text"]) // 4
    json.dumps(report, allow_nan=False)
    small = app.get_context_bundle("timeout", token_budget=report["tokens_used"] - 1, **kwargs)
    assert small["truncated"] and small["bundle"] == []
    capped = app.get_context_bundle("timeout", max_neighbors=0, **kwargs)
    assert capped["truncated"] and capped["retrieval"]["neighbors_truncated"]
    default = app.get_context_bundle("timeout")
    assert "retrieval" not in default and "evidence" not in default["bundle"][0]


@pytest.mark.parametrize("bad_options", [
    {"edge_ranges": {"priority": (3, 1)}}, {"fusion_mode": "typo"}, {"rrf_k": -1},
    {"vector": [float("nan")]}, {"graph_weight": float("inf")},
])
def test_invalid_query_options_are_explicit_errors(bad_options):
    with pytest.raises(ValueError):
        pygrap.RetrievalQuery("timeout", **bad_options)


def test_context_finds_verifying_cases_using_the_automotive_projection(tmp_path):
    from grap_mcp.kee.working_graph import _relation_properties

    graph = pygrap.IndexedKnowledgeGraph(str(tmp_path / "kg"))
    requirement = graph.add_node("REQ-42 display timeout")
    case = graph.add_node("TC-8 inject missing frames")
    other = graph.add_node("diagnostic log")
    graph.add_edge(case, requirement, 0.9, _relation_properties("verifies"))
    graph.add_edge(other, requirement, 1.0, _relation_properties("mentions"))
    app = GrapApplication()
    app._state.set_kg(graph)
    result = app.get_context_bundle(
        "timeout", incoming=True, edge_equals={"verifies": True},
        include_seeds=False, max_depth=1, explain=True,
    )
    assert result["status"] == "ok", result
    row, = result["bundle"]
    assert row["node"] == case and row["evidence"]["seed"] == requirement
    hop, = row["evidence"]["path"]
    assert hop["from"] == case and hop["to"] == requirement and hop["reversed"]
    assert hop["properties"] == {"verifies": True}


def test_bidirectional_pages_against_bounded_walks(tmp_path):
    """Reference uses exact-hop layers, independent of the Rust priority queue."""
    rng = random.Random(231)
    for case in range(60):
        graph = pygrap.ShardedGraph(str(tmp_path / str(case)), 1 + case % 5)
        ids = [graph.add_node(("entry " if i == 0 else "") + f"item{case}node{i}")
               for i in range(12)]
        edges = []
        for _ in range(50):
            source, target = rng.sample(ids, 2)
            strength = rng.choice([0.2, 0.5, 0.75, 1.0])
            confidence = rng.choice([0.0, 0.2, 0.6, 0.75, 1.0])
            approved = rng.choice([True, True, True, False])
            graph.add_edge(source, target, strength,
                           {"approved": approved, "confidence": confidence})
            if approved and strength >= 0.4:
                edges.append((source, target, confidence))

        for incoming in [False, True]:
            layer = {ids[0]: 1.0}
            best = layer.copy()
            for depth in range(6):
                if depth:
                    step = {}
                    for a, b, weight in edges:
                        x, y = (b, a) if incoming else (a, b)
                        if x in layer:
                            step[y] = max(step.get(y, -1), layer[x] * weight)
                            best[y] = max(best.get(y, -1), step[y])
                    layer = step
                expected = sorted((node for node in best if node != ids[0]),
                                  key=lambda node: (-best[node], node))
                for limit in (1, 3, 12):
                    query = pygrap.RetrievalQuery(
                        "entry", max_seeds=1, incoming=incoming, include_seeds=False,
                        edge_equals={"approved": True}, min_strength=0.4,
                        max_depth=depth, limit=limit, traversal_weight_property="confidence",
                    )
                    hits = graph.retrieve(query)["hits"]
                    assert [row["node"] for row in hits] == expected[:limit]
                    for row in hits:
                        node, product = ids[0], 1.0
                        for edge in row["path"]:
                            assert edge["reversed"] == incoming
                            assert edge["properties"]["approved"] and edge["strength"] >= 0.4
                            assert edge["to" if incoming else "from"] == node
                            node = edge["from" if incoming else "to"]
                            product *= edge["weight"]
                        assert node == row["node"]
                        assert math.isclose(product, best[node])
                        assert math.isclose(product, row["graph_strength"])
