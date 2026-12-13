# Trace a Cargo change to the tests that can detect it

The helper `rrf_term` in [ranking.rs](../src/ranking.rs) contributes to both
standalone rank fusion and [retrieval scoring](../src/retrieval/scoring.rs).
A change to its denominator can leave rankings unchanged while producing
incorrect scores. A retrieval test can catch that mistake even when all the
standalone tests pass.

[The impact command](../scripts/impact.py) traces both paths through a Grap
knowledge graph. It measures each requirement separately using the project's
existing Rust test harness.

To guard earlier detections across revisions, including test-only changes,
use [a saved run as the baseline](verification-regressions.md).
To test a claim that has no earlier assertion, [generate tests from executable laws](executable-laws.md).

## Try a single function

[Build the Python extension](instrumentation.md#build-the-python-extension)
from this checkout. Use PowerShell from the repository root. Each output
directory must be new.

```powershell
$profile = 'examples/grap-impact.json'
python scripts/impact.py . --profile $profile --at src/ranking.rs:35 --out target/rank-plan
Start-Process target/rank-plan/review.html
```

`--at` selects the enclosing function. Repeat it to select multiple functions.
The preview creates `plan.json`, a reloadable `graph/` and an offline
`review.html`. It parses local files without invoking Cargo.

```powershell
python scripts/impact.py . --profile $profile --at src/ranking.rs:35 --out target/rank-run --run
Start-Process target/rank-run/review.html
```

Only pass `--run` for a trusted project. Cargo runs offline in a temporary
source copy. Build scripts, procedural macros and tests run with your local
permissions and environment. These directories provide no security isolation.
Dependencies must already be cached. A lockfile, when present, is used with
`--locked`. Cargo can create a missing lockfile in the temporary copy.

Open the two requirement tables. The formula edits replace division with
multiplication and change `k + rank` to `k - rank`. The original fusion tests
for ordering, consensus, weights and duplicate hits let both changes through.
The [new score test](../tests/ranking_fusion.rs) checks two numerical values
independently of order and catches both. The retrieval assertions provide
separate evidence through the other caller.

## Compare a real Git revision

```powershell
$base = '95a9da0'
python scripts/impact.py . --profile $profile --base $base --file src/ranking.rs --out target/rank-history --run
Start-Process target/rank-history/review.html
```

This historical base predates Grap's shared ranking helpers. Replace it with
an available commit in a shallow clone. `--base` compares the committed
library functions against the current working tree, including unstaged
changes and new conventional modules. Repeat `--file` to narrow the comparison
or omit it to consider Rust files under `src/`. Only the current source runs.
The tool reads Git objects without modifying the index or checking out files.

The example profile keeps the eleven tests linked before the channel-order
fix. Against this base five functions changed. Fifteen edits applied to 27
route and edit pairs. The eleven tests caught 25. Expect exit code 1 and
two surviving edits in the review. Both omit the sort in `rrf_score`, once
through each caller. The [executable laws](executable-laws.md) catch both.
The two permanent [regression tests](../tests/ranking_order.rs) also run
in the normal Rust suite, outside this historical comparison.

One of the eleven tests checks a hand-calculated PageRank iteration.
With three live nodes, damping 0.6, a source pointing to a relay and sink,
and the relay pointing to the sink, the expected scores are 0.2, 0.3 and 0.5.
A deleted fourth node must have score zero.

`selected-profile.json` is written after a complete run with all pairs
detected. The selection repeatedly takes the test with the most additional
detections, treating the same edit on two requirements as separate evidence.
The selector also preserves separate paths when a single requirement
reaches a shared edit through multiple callers. Rerun the selection before
relying on it, and keep the full suite for other behavior and new changes.
For example, after a successful single-function run, use
`--profile target/rank-run/selected-profile.json --at src/ranking.rs:35`
with a new output directory.

## Supply project links

The [example profile](../examples/grap-impact.json) declares reviewable
links. Its IDs describe local test contracts. They are example identifiers,
independent of an external requirements database.

```json
{
  "version": 1,
  "project": "sample",
  "requirements": [
    {
      "id": "SCALE-1",
      "claim": "Return the weighted score.",
      "functions": ["src/scoring.rs::score"],
      "tests": ["lib::scoring::tests::exact", "contracts::weighted_score"]
    }
  ]
}
```

- `project` is the root package name in `Cargo.toml`. Functions use
  `path::function` or `path::Type::method`. Declare the entry points that
  implement each requirement. Shared helpers can be found through their callers.
- `lib::` identifies a library unit test. `contracts::` selects the integration
  target `tests/contracts.rs`. Append the exact test name, including inline
  module names. Ambiguous or unknown links are rejected.
- The parser follows conventional external modules from `src/lib.rs` and
  resolves direct calls, including explicit grouped and renamed imports.
  Static edges are candidates. Method dispatch, glob imports, arbitrary
  re-exports, macro-generated code and function pointers can hide other paths.
  Inline test modules are supported. Production function discovery is scoped
  to file-level functions and simple inherent methods.
- The build snapshot includes the root manifest, optional lockfile, `build.rs`
  and Rust files in `src`, `tests`, `examples` and `benches`. Explicitly named
  workspace members use the same layout. The runner targets the root library
  package with default features. Custom targets, external path dependencies,
  source symlinks and extra build assets may require a different layout.
  Removed functions and unsupported changes can leave gaps in the report.

## Read the evidence

1. The graph follows incoming `calls` edges to entry points and traverses
   `req-Id` and `partially_verifies` links to test definitions.
2. Cargo builds the original test binaries and then a second set with probes
   and selectable edits. Each selected test must pass twice in both builds.
   Each execution is an isolated libtest process with an exact name filter.
3. Function guards track the profiled calls on the current thread. Each edit
   can activate only at its expression under the selected sequence of tracked
   functions. Untracked frames are invisible. A path absent from both inactive
   probe runs is marked unreached. Grap tests one edit on one path at a time.
4. Detection requires two failures at the same parsed assertion location in
   the selected test, matching output signatures and repeated path evidence.
   A crash, timeout, skipped test or changed reachability is incomplete.
   A reached change that passes twice survives. A requirement gets credit for
   an edit if at least one of its tests detects it on a linked path.
5. The report stores hashes of build inputs, binaries and execution logs.
   The source revision identifies the captured files. It differs from the
   Git base. The graph also stores each comparison, with node IDs in
   `report.json` for lookup by test, requirement and mutation.

The default limit is 16 edits. Use `--limit` for larger scopes and `--timeout`
to change the 10-second test timeout. Each Cargo build has a 300-second
timeout. `--json` prints the plan or report on standard output.

| Exit | Meaning |
| ---: | --- |
| 0 | Preview created, or all tested requirement and edit pairs detected with no reported gaps. |
| 1 | At least one pair survived or was unreached in a complete campaign. |
| 2 | Invalid input, unresolved scope, truncated plan, failed build or incomplete execution evidence. |

These are the exit codes for `--at` and `--base`. With `--baseline`, the
[history check](verification-regressions.md#read-the-result) controls the
exit code and the current campaign score remains in `impact_exit_code`.

The result covers the selected requirements, expressions and executions.
It cannot establish coverage of all Rust callers or prove that a requirement
is complete.

## Query the saved graph

After the single-function run, use Python from the repository root to
find the tests that actually detected an edit for standalone fusion.

```python
from pathlib import Path
import json
import pygrap

folder = Path("target/rank-run")
report = json.loads((folder / "report.json").read_bytes())
graph = pygrap.IndexedKnowledgeGraph(str(folder / "graph"))
start = report["nodes"]["requirements"]["RRF-FUSION"]
query = [
    pygrap.PathStep(label="ImpactAssessment", incoming=True, edge_equals={"role": "checks"}),
    pygrap.PathStep(label="TestDefinition", incoming=True,
                    edge_equals={"role": "assessment", "state": "detected"}),
]
matches = graph.trace_paths(start, query)
print(sorted({graph.get_node_text(path[-1]["from"]) for path in matches["paths"]}))
```

For the example profile this returns the exact-score test. The retrieval
tests are linked to a different requirement, even though the same function
is under test. Each assessment node ID also appears in the report's
`comparisons` array alongside its two trial records or the unreached result.
