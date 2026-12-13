"""Compile bounded, typed laws into normal Rust integration tests without observing the implementation."""

from __future__ import annotations

from fractions import Fraction
from itertools import product
from math import prod
import re

from .replay import _document, _fields, _text
from .state_machine import compile_machine, rust_body


TARGET = "grap_laws"
SOURCE = f"tests/{TARGET}.rs"
MAX_CASES = 512
MAX_LAWS = 32
_COMMON = "id requirement kind"
_IDENT = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")


def _domain(values, low, high):
    if (not isinstance(values, list) or not 1 <= len(values) <= MAX_CASES or
            any(type(n) is not int or not low <= n <= high for n in values)):
        raise ValueError(f"expected a nonempty bounded integer list in [{low}, {high}]")
    if len(set(values)) != len(values):
        raise ValueError("duplicate domain value")
    return sorted(values)


def _grid(*axes):
    if prod(map(len, axes)) > MAX_CASES:
        raise ValueError(f"more than {MAX_CASES} cases in one law")
    return product(*axes)


def _floats(values):
    return "[" + ", ".join(repr(float(value)) for value in values) + "]"


def _loop(declaration, values, pattern, body):
    data = ",\n        ".join(values)
    # Keep one case per line, including wide rational matrix rows.
    return (f"    #[rustfmt::skip]\n    let cases: &[{declaration}] = &[\n        {data},\n    ];\n"
            f"    for (index, &{pattern}) in cases.iter().enumerate() {{\n"
            "        let case = index + 1;\n" + body.strip("\n") + "\n    }\n")


def _permutation(rule):
    _fields(rule, _COMMON + " widths smoothing")
    cases, values = [], []
    for width, k in _grid(_domain(rule["widths"], 2, 12), _domain(rule["smoothing"], 1, 10000)):
        # Cyclic rankings give every node the same multiset of contributions.
        expected = sum(Fraction(1, k + rank) for rank in range(1, width + 1))
        cases.append(dict(width=width, smoothing=k, expected_score=str(expected)))
        values.append(f"({width}, {k}.0, {float(expected)!r})")
    code = _loop("(u32, f64, f64)", values, "(width, k, expected)", """
        let ids = (0..width).collect::<Vec<_>>();
        let names = ["a", "b", "c", "d", "e", "f", "g", "h", "i", "j", "k", "l"];
        let mut channels = (0..width)
            .map(|offset| lib::ranking::RankedChannel {
                name: names[offset as usize],
                weight: 1.0,
                ranked: (0..width)
                    .map(|i| lib::NodeId((i + offset) % width))
                    .collect(),
            })
            .collect::<Vec<_>>();
        let mut reference = Vec::new();
        for rotation in 0..width {
            let rows = lib::ranking::rrf_fuse(&channels, k);
            let order = rows.iter().map(|r| (r.node.0, r.score)).collect::<Vec<_>>();
            assert!(
                order.len() == ids.len(),
                "case {case}: got {} nodes, expected {width}",
                order.len()
            );
            if rotation == 0 {
                reference.clone_from(&order);
            } else {
                for (i, (actual, original)) in order.iter().zip(&reference).enumerate() {
                    assert!(actual == original, "case {case}: channel rotation {rotation} changed position {i} from {original:?} to {actual:?}");
                }
            }
            channels.rotate_left(1);
        }
        for (i, &(id, score)) in reference.iter().enumerate() {
            assert!(
                id == ids[i],
                "case {case}: tie position {i} went to node {id}"
            );
            assert!(
                score == reference[0].1 && (score - expected).abs() <= 1e-12,
                "case {case}: node {id} scored {score}, first score {}, expected {expected}",
                reference[0].1
            );
        }
""")
    return "Rotating equally weighted channels preserves scores and orders tied nodes by ID.", cases, code


def _contributions(rule):
    _fields(rule, _COMMON + " weights smoothing")
    pairs = rule["weights"]
    if (not isinstance(pairs, list) or not 1 <= len(pairs) <= MAX_CASES or
            any(not isinstance(p, list) or len(p) != 2 or
                any(type(n) is not int or not 1 <= n <= 100 for n in p) for p in pairs)):
        raise ValueError("expected pairs of weights in [1, 100]")
    if len({tuple(p) for p in pairs}) != len(pairs):
        raise ValueError("duplicate weight pair")
    cases, values = [], []
    for (a, b), k in _grid(sorted(pairs), _domain(rule["smoothing"], 1, 10000)):
        # Distinct ranks are known by construction. No ranking or deduplication code is shared.
        expected = [Fraction(a, k + 1), Fraction(a + b, k + 2),
                    Fraction(a, k + 3) + Fraction(b, k + 1), Fraction(b, k + 3)]
        cases.append(dict(weights=[a, b], smoothing=k, expected_by_id=list(map(str, expected))))
        values.append(f"({a}.0, {b}.0, {k}.0, {_floats(expected)})")
    code = _loop("(f64, f64, f64, [f64; 4])", values, "(a, b, k, expected)", """
        for scale in [1.0, 2.0] {
            for duplicate in [false, true] {
                let left = if duplicate {
                    vec![0, 0, 1, 2, 1]
                } else {
                    vec![0, 1, 2]
                };
                let right = if duplicate {
                    vec![2, 1, 2, 3]
                } else {
                    vec![2, 1, 3]
                };
                let channels = [
                    lib::ranking::RankedChannel {
                        name: "left",
                        weight: a * scale,
                        ranked: left.into_iter().map(lib::NodeId).collect(),
                    },
                    lib::ranking::RankedChannel {
                        name: "right",
                        weight: b * scale,
                        ranked: right.into_iter().map(lib::NodeId).collect(),
                    },
                ];
                let mut rows = lib::ranking::rrf_fuse(&channels, k);
                assert!(
                    rows.len() == 4,
                    "case {case}: got {} nodes instead of four",
                    rows.len()
                );
                rows.sort_by_key(|r| r.node);
                for (id, row) in rows.iter().enumerate() {
                    let want = expected[id] * scale;
                    assert!(row.node.0 as usize == id && (row.score - want).abs() <= 1e-12,
                        "case {case}: node {id}, scale {scale}, duplicates {duplicate}, got {:?}, expected {want}", (row.node.0, row.score));
                }
            }
        }
""")
    return "Duplicate hits leave contributions unchanged. Doubling both weights doubles every score.", cases, code


def _page(rule):
    _fields(rule, _COMMON + " smoothing")
    cases, values = [], []
    for k in _domain(rule["smoothing"], 1, 10000):
        expected = sum(Fraction(1, k + rank) for rank in (1, 2, 3))
        cases.append(dict(smoothing=k, expected_score=str(expected)))
        values.append(f"({k}.0, {float(expected)!r})")
    code = _loop("(f64, f64)", values, "(k, expected)", """
        let mut g = lib::IndexedKnowledgeGraph::new();
        g.add_node("signal spare spare", None, Some(&[0.8, 0.6]));
        g.add_node("signal signal signal", None, Some(&[0.6, 0.8]));
        g.add_node("signal signal spare", None, Some(&[1.0, 0.0]));
        let query = lib::RetrievalQuery {
            vector: Some(&[1.0, 0.0]),
            max_seeds: 3,
            limit: 3,
            max_depth: 0,
            weights: lib::HybridWeights {
                text: 1.0,
                vector: 1.0,
                graph: 1.0,
                centrality: 0.0,
                mode: lib::FusionMode::Rrf { k },
                ..Default::default()
            },
            ..lib::RetrievalQuery::new("signal")
        };
        let all = g.retrieve(&query);
        assert!(
            all.hits.len() == 3,
            "case {case}: expected three seeds, got {}",
            all.hits.len()
        );
        for hit in &all.hits {
            let mut ranks = hit.channel_ranks.iter().map(|r| r.1).collect::<Vec<_>>();
            ranks.sort_unstable();
            assert!(
                ranks == [1, 2, 3],
                "case {case}: expected balanced ranks, got {:?}",
                hit.channel_ranks
            );
        }
        let order = all
            .hits
            .iter()
            .map(|h| (h.node.0, h.fused_score))
            .collect::<Vec<_>>();
        let page = g.retrieve(&lib::RetrievalQuery { limit: 1, ..query });
        assert!(
            page.hits.len() == 1
                && page.hits[0].node.0 == 0
                && page.hits[0].node == all.hits[0].node,
            "case {case}: expected winner 0, page {:?}, scores {order:?}",
            page.hits.first().map(|h| h.node.0)
        );
        assert!(order.iter().map(|p| p.0).eq(0..3) &&
                order.iter().all(|p| p.1 == order[0].1 && (p.1 - expected).abs() <= 1e-12),
                "case {case}: balanced search returned {order:?}, expected ID order and score {expected}");
""")
    return "Three balanced retrieval channels yield a tie. Limiting the page preserves its winner.", cases, code


def distribution(n, damping_percent, steps):
    """Multiply by a dense rational transition matrix. The final API uses one hole at index 1."""
    d = Fraction(damping_percent, 100)
    uniform = Fraction(1, n)
    columns = [[uniform] * n for _ in range(n)]
    for source, neighbors in [(0, (1, n - 1)), (1, (n - 1,))]:
        columns[source] = [(1 - d) * uniform + d * Fraction(int(i in neighbors), len(neighbors))
                           for i in range(n)]
    scores = [uniform] * n
    for _ in range(steps):
        scores = [sum(a * b for a, b in zip(row, scores)) for row in zip(*columns)]
    return [scores[0], Fraction(), *scores[1:]]


def _pagerank(rule):
    _fields(rule, _COMMON + " live_nodes damping_percent iterations")
    cases, values = [], []
    for n, d, steps in _grid(_domain(rule["live_nodes"], 3, 12), _domain(rule["damping_percent"], 0, 100),
                             _domain(rule["iterations"], 0, 32)):
        expected = distribution(n, d, steps)
        cases.append(dict(live_nodes=n, damping_percent=d, iterations=steps, expected_by_id=list(map(str, expected))))
        values.append(f"({n}, {d / 100!r}, {steps}, &{_floats(expected)})")
    code = _loop("(usize, f64, u32, &[f64])", values, "(n, damping, steps, expected)", """
        let mut g = lib::KnowledgeGraph::new();
        let ids = (0..=n)
            .map(|_| g.add_node("node", None, None))
            .collect::<Vec<_>>();
        let tag = g.properties.register("eligible");
        for (s, t) in [(0, 2), (0, n), (2, n), (0, 1)] {
            g.add_edge(
                ids[s],
                ids[t],
                1.0,
                vec![(tag, lib::PropertyValue::Label("yes".into()))],
            );
        }
        g.add_edge(ids[n], ids[0], 1.0, vec![]);
        g.remove_node(ids[1]);
        let mask = g.properties.build_mask(&["eligible"]);
        let scores = lib::ranking::pagerank(&g, Some(mask), damping, steps);
        assert!(
            scores.len() == expected.len(),
            "case {case}: wrong score count {}",
            scores.len()
        );
        let mass = scores.iter().sum::<f64>();
        assert!(
            (mass - 1.0).abs() <= 1e-12 && scores[1] == 0.0,
            "case {case}: mass {mass}, deleted node {}",
            scores[1]
        );
        for (id, (&actual, &want)) in scores.iter().zip(expected).enumerate() {
            assert!(
                actual >= 0.0 && (actual - want).abs() <= 1e-12,
                "case {case}: node {id}, got {actual}, expected {want}"
            );
        }
""")
    return "Live mass stays at one. Only matching edges between live nodes redistribute it.", cases, code


def _integer(rule, function):
    path, sep, name = function.partition("::")
    if not sep or not path.startswith("src/") or not path.endswith(".rs"):
        raise ValueError("expected a direct library function")
    modules = path[4:-3].split("/")
    if modules == ["lib"] or modules[-1] == "mod":
        modules.pop()
    if any(not _IDENT.fullmatch(part) for part in [*modules, name]):
        raise ValueError("expected plain Rust identifiers for a public function")
    call = "::".join(["lib", *modules, name])
    minimum, maximum = -(2**31), 2**31 - 1
    if rule["kind"] == "i32_clamp":
        _fields(rule, _COMMON + " lower upper")
        lo, hi = rule["lower"], rule["upper"]
        if type(lo) is not int or type(hi) is not int or not minimum <= lo <= hi <= maximum:
            raise ValueError("expected ordered i32 bounds")
        points = {minimum, maximum, 0, (lo + hi) // 2, lo - 1, lo, lo + 1, hi - 1, hi, hi + 1}
        pairs = [(x, min(hi, max(x, lo))) for x in sorted(points) if minimum <= x <= maximum]
        body = """
        let actual: i32 = CALL(x);
        assert!(
            actual == expected,
            "case {case}: f({x}) = {actual}, expected {expected}"
        );
"""
        return (f"Preserve values in [{lo}, {hi}] and saturate outside the interval.",
                [dict(x=x, expected=y) for x, y in pairs],
                _loop("(i32, i32)", list(map(str, pairs)), "(x, expected)", body.replace("CALL", call)))
    _fields(rule, _COMMON + " inputs")
    values = _domain(rule["inputs"], minimum, maximum)
    if rule["kind"] == "i32_nondecreasing":
        if len(values) < 2:
            raise ValueError("nondecreasing needs two or more distinct inputs")
        pairs = list(zip(values, values[1:]))
        body = """
        let a: i32 = CALL(x);
        let b: i32 = CALL(y);
        assert!(a <= b, "case {case}: f({x}) = {a} exceeds f({y}) = {b}");
"""
        return ("Increasing the input cannot decrease the output.", [dict(x=x, y=y) for x, y in pairs],
                _loop("(i32, i32)", list(map(str, pairs)), "(x, y)", body.replace("CALL", call)))
    body = """
        let a: i32 = CALL(x);
        let b: i32 = CALL(a);
        assert!(a == b, "case {case}: f({x}) = {a}, f({a}) = {b}");
"""
    return ("Applying the function twice has the same effect as once.", [dict(x=x) for x in values],
            _loop("i32", list(map(str, values)), "x", body.replace("CALL", call)))


_BUILTINS = {
    "rrf_permutation": ("src/ranking.rs::rrf_fuse", _permutation),
    "rrf_contributions": ("src/ranking.rs::rrf_fuse", _contributions),
    "rrf_page": ("src/retrieval/scoring.rs::rank", _page),
    "pagerank_distribution": ("src/ranking.rs::pagerank", _pagerank),
}


def rust_source(package, tests):
    header = [f"use {package.replace('-', '_')} as lib;\n"] if any("lib::" in body for _, body in tests) else []
    functions = [f"#[test]\nfn {name}() {{\n{body}}}\n" for name, body in tests]
    return "\n".join(header + functions).encode()


def write_suite(folder, project, laws, rust):
    """Keep the exact test adapters alongside the generated Rust in each saved suite."""
    (folder / "tests").mkdir(parents=True)
    (folder / SOURCE).write_bytes(rust)
    paths = {law["driver"]["path"] for law in laws.values() if "path" in law.get("driver", {})}
    for path in paths:
        target = folder / path
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(project.files[path])


def compile_laws(project, links, path, *, expand_replays=False):
    doc, source = _document(path, "laws")
    if doc["project"] != project.package or not _IDENT.fullmatch(project.package.replace("-", "_")):
        raise ValueError("expected the current Cargo package and a conventional crate name")
    if not isinstance(doc["laws"], list) or not 1 <= len(doc["laws"]) <= MAX_LAWS:
        raise ValueError(f"expected 1 to {MAX_LAWS} laws")
    laws, rust, total = {}, [], 0
    for rule in doc["laws"]:
        if not isinstance(rule, dict):
            raise ValueError("expected a law object")
        key = _text(rule.get("id"))
        kind = _text(rule.get("kind"))
        req = _text(rule.get("requirement"))
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", key) or key in laws:
            raise ValueError("expected a unique lowercase law identifier")
        if req not in links:
            raise ValueError(f"unknown requirement {req}")
        functions = links[req]["functions"]
        metadata = {}
        if kind in _BUILTINS:
            function, generate = _BUILTINS[kind]
            if function not in functions:
                raise ValueError(f"{req} must link to {function}")
            description, cases, code = generate(rule)
        elif kind in ("i32_nondecreasing", "i32_idempotent", "i32_clamp"):
            if len(functions) != 1:
                raise ValueError(f"{req} must name one public i32 function")
            function, = functions
            description, cases, code = _integer(rule, function)
        elif kind == "state_machine":
            function = ", ".join(functions)
            if expand_replays:
                rule.pop("replay", None)
            cases, metadata = compile_machine(project, functions, rule)
            description = "Each legal event must return the value specified by its transition."
            code = rust_body(metadata["driver"], cases)
        else:
            raise ValueError(f"unsupported law kind {kind}")
        total += len(cases)
        if total > MAX_CASES:
            raise ValueError(f"at most {MAX_CASES} cases across all laws")
        test = f"{TARGET}::law_{key}"
        laws[key] = dict(requirement=req, kind=kind, description=description, function=function, test=test,
                         cases=cases, **metadata)
        if expand_replays:
            # Keep the exact expanded inputs for optional, separate what-if suites.
            laws[key]["definition"] = rule
        rust.append((f"law_{key}", code))
    return laws, source, rust_source(project.package, rust)
