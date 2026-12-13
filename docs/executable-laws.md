# Find behavior the existing tests never checked

A one-result search returned node 1. Three candidates each earned exactly
one first, one second and one third place. The tie-break should have selected
node 0. All eleven tests in the [earlier ranking profile](../examples/grap-impact.json)
passed on that same source.

[The challenge command](../scripts/challenge.py) turns a declared rule and
finite input domain into an ordinary Rust integration test. The expected
values are computed before the library runs. A law can use an independent
calculation, an invariant such as total probability, or a *metamorphic
relation* such as rotating the channels without changing the scores.

You choose which law expresses the requirement. Grap checks the declared
links and generates cases. It cannot infer the intended semantics from a
sentence or prove that a passing sample covers every input.

For requirements that depend on earlier events or elapsed time, use the
[`state_machine` law](state-machines.md). It checks intermediate outputs
and can export a smaller test after a repeatable failure.

## Try it on Grap

[Build the Python extension](instrumentation.md#build-the-python-extension)
from this checkout. Use PowerShell from the repository root and a new output
directory for each command.

```powershell
$profile = 'examples/grap-impact.json'
$laws = 'examples/grap-laws.json'
python scripts/challenge.py . --profile $profile --laws $laws --out target/law-preview
Start-Process target/law-preview/review.html
```

The preview creates a candidate source file, an augmented profile and a
graph without invoking Cargo. Inspect the expectations in `challenge.json`
or the generated `tests/grap_laws.rs`. The checkout stays unchanged.

```powershell
python scripts/challenge.py . --profile $profile --laws $laws --out target/law-run --run
python scripts/challenge.py . --profile $profile --laws $laws --out target/law-sort --run --mutate 'src/ranking.rs::rrf_score'
Start-Process target/law-sort/review.html
```

Only run trusted projects. Cargo builds in a temporary directory with
default features, offline dependencies and your process permissions.
Build scripts, procedural macros and tests can execute code. A supplied
lockfile must stay unchanged. The [Cargo snapshot limits](cargo-impact.md#supply-project-links)
apply here. `--timeout` defaults to 10 seconds per test invocation.

## What exposed the ranking defect

On revision `1e1df5b`, the generated tests found two counterexamples without
changing a library function. Each failure repeated in two fresh processes.

| Case | Expected | Observed before the fix |
| --- | --- | --- |
| Cyclic rankings of three nodes, equal weights, `k = 2` | Each score is 1/3 + 1/4 + 1/5 = 47/60. Ties use ascending ID. | Rotating the channel list changed the order from `[0, 2, 1]` to `[0, 1, 2]`. |
| Text, vector and graph ranks each used once, `k = 13` | Each score is 1/14 + 1/15 + 1/16 = 337/1680. The first page starts at node 0. | Node 1 scored `0.2005952380952381` and node 0 scored `0.20059523809523808`. A one-result page returned node 1. |

[Standalone fusion](../src/ranking.rs) and [retrieval](../src/retrieval/scoring.rs)
now sum the terms in the same numerical order before tie-breaking or selecting
a page. The channel explanations keep their original order. This guarantees
the same sum for the same multiset of floating-point contributions. Different
terms that happen to have equal exact sums can still round differently.
[Two focused regression tests](../tests/ranking_order.rs) also run under
ordinary `cargo test`.

The [four example laws](../examples/grap-laws.json) generate 85 cases. Each
law becomes one test, which stops at its first failing assertion. A planned
case can include several transformations.

| Kind | Inputs | Check |
| --- | --- | --- |
| `rrf_permutation` | `widths` from 2 to 12 and `smoothing` | All cyclic rotations preserve ranking and exact score ties. |
| `rrf_contributions` | Pairs of positive integer `weights` up to 100 and `smoothing` | Duplicate hits preserve distinct ranks. Doubling weights doubles the expected score of each node. |
| `rrf_page` | `smoothing` | Verify the three balanced channel ranks, score, tie order and the actual one-result page. |
| `pagerank_distribution` | `live_nodes` from 3 to 12, `damping_percent` from 0 to 100, `iterations` from 0 to 32 | A dense rational transition matrix predicts the distribution. Deleted nodes get zero, the mask excludes an edge, dangling mass is redistributed and live mass sums to one. |

Smoothing takes integers from 1 to 10,000. The generator uses fractions and
converts the final expected values to `f64` once. Absolute error up to
`1e-12` is allowed for approximate numerical values. Ordering and equality
of identical contributions remain exact.

## Use it on a library with no tests

Suppose package `sample` has a public `fn snap(x: i32) -> i32` in
`src/lib.rs`. A constant zero function is nondecreasing and idempotent.
It still violates the requirement to preserve values inside a given
interval. Combine an independent expectation with both relationships.

Save the links as `links.json` in that project.

```json
{
  "version": 1,
  "project": "sample",
  "requirements": [{
    "id": "LIMIT",
    "claim": "Keep inputs in [-10, 30] unchanged and saturate outside that interval.",
    "functions": ["src/lib.rs::snap"],
    "tests": []
  }]
}
```

Save these rules alongside it as `laws.json`.

```json
{
  "version": 1,
  "project": "sample",
  "laws": [
    {"id": "bounds", "requirement": "LIMIT", "kind": "i32_clamp", "lower": -10, "upper": 30},
    {"id": "stable", "requirement": "LIMIT", "kind": "i32_idempotent", "inputs": [-11, -10, 0, 30, 31]},
    {"id": "ordered", "requirement": "LIMIT", "kind": "i32_nondecreasing", "inputs": [-11, -10, 0, 30, 31]}
  ]
}
```

```powershell
$crate = '../sample'
python scripts/challenge.py $crate --profile "$crate/links.json" --laws "$crate/laws.json" --out target/check-limits --run
```

The clamp rule derives the bounds and their representable neighbors, the
midpoint, zero and both `i32` extremes. Idempotence checks `f(f(x)) == f(x)`.
Monotonicity checks adjacent pairs of sorted distinct inputs. These three
rules use one public, deterministic `i32 -> i32` function in a conventional
library module. A missing export or incompatible signature fails the build.

Only the documented rule kinds and their exact fields are accepted. Use unique
lowercase law IDs beginning with a letter, up to 48 characters including
digits and underscores. Lists must be nonempty and contain distinct values.
The limit is 32 laws and 512 cases total. The rules contain no Rust snippets.

## Measure what the generated tests add

Repeat `--mutate` to select more functions. With no `--run` this previews the
edits. The default `--limit` is 16. A truncated run is incomplete.

```powershell
python scripts/challenge.py . --profile $profile --laws $laws --out target/law-ranking --run `
  --mutate 'src/ranking.rs::rrf_fuse' --mutate 'src/ranking.rs::rrf_term' `
  --mutate 'src/ranking.rs::rrf_score' --mutate 'src/ranking.rs::pagerank' `
  --mutate 'src/ranking.rs::pagerank_from_edges'
```

The corrected build passed all 85 cases. On that build, 15 isolated edits
exercised 27 combinations of caller path and edit. The historical profile
deliberately keeps its original eleven tests so the comparison is repeatable.
It excludes the two new permanent regression tests.

| State | Pairs | Meaning |
| --- | ---: | --- |
| `additional` | 2 | Only generated tests caught the edit, despite earlier linked tests. Both paths caught removal of the contribution sort. |
| `shared` | 16 | Both groups caught the edit. |
| `existing` | 9 | Only earlier tests caught the edit. |
| `first` | 0 | A generated test caught an edit for a requirement with no earlier linked tests. |
| `missed` | 0 | No selected test caught the edit on that path. |

Only requirements named by the laws participate. Every law and its earlier
linked tests must pass twice on the original build before mutation scoring.
Selecting a single shared helper still runs the other laws as controls.
An inactive probe build must pass the same checks. The command reloads and
validates a completed [impact campaign](cargo-impact.md#read-the-evidence)
before crediting detections. See the detailed review to distinguish a
surviving edit from a path a particular test never reached.

After adopting the generated file, pass the augmented profile to the
[impact command](cargo-impact.md#compare-a-real-git-revision) to select a
smaller suite. A separate rerun on this example kept the channel rotation,
page and PageRank laws plus the existing cross-shard centrality test.
Those four tests retained all 27 detections in 39 comparisons, down from
120. Keep the full set for other behavior. For example, the duplicate-hit
law checks a distinct contract even though this edit set did not need it.

## Read the result

- `review.html` links to the generated source, assertions and execution logs.
  `challenge.json` includes the source and profile hashes, planned cases,
  observations, graph IDs and measurements. `--json` prints the same report.
- `evidence/graph` connects each requirement to a `VerificationLaw` and its
  generated `TestDefinition`. Follow `violated_by` to a `Counterexample` on
  the original build, or `detects` to a measured `ImpactAssessment`.
- `profile.json` retains the earlier links and adds the generated tests. To
  adopt the suite, review and copy `tests/grap_laws.rs` into the library,
  run `cargo test --test grap_laws` and use that profile with the impact
  command. A conflicting test target or differing source is rejected.

| Exit | Meaning |
| --- | --- |
| 0 | Preview created, or all selected checks passed with no measured gaps. |
| 1 | A generated assertion failed twice on the original build, or an edit went undetected on a selected path. |
| 2 | Invalid input or incomplete evidence, including a failed earlier test, a build failure, an unexpected panic, a timeout or inconsistent observations. |

A counterexample requires a matching generated assertion location, case
number and diagnostic on both runs. Review the rule and fixture before
changing the implementation. A passing run establishes evidence only for
these cases, this source snapshot and the selected edits.
