# Catch a weaker test on a green build

The [fusion test](../tests/ranking_fusion.rs) checks the value of each
score. Suppose an edit replaces the tolerance check with a check that the
score is finite. Both tests pass on the current implementation. Would they
still catch multiplication in place of division, or subtraction in place
of addition in the denominator?

Grap can use a previous [Cargo impact run](cargo-impact.md) to answer that
question. A Git diff of library functions alone would miss this change.
The baseline fixes the scope, and the current checkout supplies the code,
the declared test links and the edits to execute.

## Save a reference run

[Build the Python extension](instrumentation.md#build-the-python-extension)
from this checkout. Run these PowerShell commands from the repository root.
Use a fresh output directory for each run. Only use `--run` with trusted
code. Cargo builds and tests run offline with your permissions, including
procedural macros and build scripts.

```powershell
$profile = 'examples/grap-impact.json'
$baseline = 'target/rank-reference'
python scripts/impact.py . --profile $profile --at src/ranking.rs:35 --out $baseline --run
$pin = (Get-FileHash "$baseline/report.json" -Algorithm SHA256).Hash
```

Keep the reference directory intact. The comparison reads `plan.json`,
`report.json` and the numbered trial logs. It works with earlier complete
runs that predate this feature. A baseline can have known gaps, provided at
least one test demonstrated a detection. A truncated run or an incomplete
trial cannot serve as a baseline.

For CI, retain a reviewed reference artifact and store its report hash
independently. Pass that trusted value to `--baseline-sha256` on later runs.
Computing the hash again from a replacement artifact would defeat the pin.
The comparison never advances the baseline automatically.

## Check the current checkout

```powershell
python scripts/impact.py . --profile $profile --baseline $baseline --out target/rank-preview
python scripts/impact.py . --profile $profile --baseline $baseline --baseline-sha256 $pin --out target/rank-current --run
```

The preview validates the reference and plans the current tests without
invoking Cargo. With `--run`, Grap selects the same qualified library
functions even if only tests or their profile links changed. It discovers
edits and paths afresh, builds the current checkout in a temporary directory
and repeats the control and mutation trials. The baseline supplies no
executable, command, source patch or profile path. Use `--limit` if either
scope exceeds the default of 16 edits.

## Reproduce the regression in a copy

This example copies only the inputs captured by the Cargo runner to a
new directory under `target`. It leaves the checkout and the reference
unchanged. Run it in the shell where you set up the extension and the
reference above.

```powershell
@'
from pathlib import Path
import sys
sys.path.insert(0, "mcp-server")
from grap_mcp.evidence.cargo_project import CargoProject

files = CargoProject(Path(".")).files.copy()
name = "tests/ranking_fusion.rs"
original = b"assert!((row.score - expected).abs() < 1e-12);"
weaker = b"assert!(row.score.is_finite() && expected > 0.0);"
assert files[name].count(original) == 1
files[name] = files[name].replace(original, weaker)
copy = Path("target/rank-weaker-copy")
copy.mkdir(parents=True, exist_ok=False)
for relative, data in files.items():
    path = copy / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
'@ | python -
if ($LASTEXITCODE) { throw 'Could not prepare the example' }
python scripts/impact.py target/rank-weaker-copy --profile $profile --baseline $baseline --baseline-sha256 $pin --out target/rank-weaker --run
if ($LASTEXITCODE -ne 1) { throw 'Expected a verification regression' }
Start-Process target/rank-weaker/review.html
```

All eight selected tests passed twice on the original build and twice
with probes inactive. The two paths led to different outcomes with each
edit active.

| Path to `rrf_term` | Divide → multiply | Add → subtract |
| --- | --- | --- |
| `RRF-FUSION` through `rrf_fuse` | Lost | Lost |
| `RRF-RETRIEVAL` through `rank` | Retained | Retained |

Continue with [verification repair](verification-repair.md) to build a
test for the two lost detections, run it against the current code and
inspect a verified patch. The repair uses these same two directories.

The review shows the earlier assertion, changed assertion lines and links
to the repeated runs. New plans save up to 280 characters of each assertion's
opening line. Line shifts alone do not count as text changes. A multiline
assertion can change below its opening line. These excerpts are context
only. Detections come from the executions.

## Compare saved runs offline

```powershell
python scripts/compare_impact.py $baseline target/rank-weaker --baseline-sha256 $pin
python scripts/compare_impact.py target/rank-weaker target/rank-current --json
```

The first comparison exits 1. The reverse experiment shows two retained
and two newly detected checks and exits 0. Neither command builds code,
runs tests or writes to either directory. The reader checks the plan against
the report, reconstructs the expected comparison matrix, verifies trial
log hashes and reclassifies the saved test output. Probe markers, toolchain
and execution environment still depend on the producer. Internal consistency
alone cannot establish who ran the campaign.

## Read the result

Each check follows one requirement ID and exact claim, one ordered path of
qualified functions, and one operator with its original and replacement
expressions. Expression text normalizes CRLF. Local edit IDs, line numbers
and test names can change. If the expression is repeated on a path, Grap
declines to guess which site corresponds to the earlier detection.

| Exit | Meaning for an executed history check |
| ---: | --- |
| 0 | All previously demonstrated detections remain. A different test can provide the evidence. |
| 1 | At least one previously detected edit now survives or goes unreached on the same path. |
| 2 | Evidence is incomplete or cannot be compared. Review missing paths, ambiguous edits, changed claims, invalid input or failed controls. This takes priority over exit 1. |

`report.json` contains the process `exit_code`, the ordinary
`impact_exit_code` and a `regression` object. The latter records both
revisions, profile and lockfile hashes, changed build inputs, assertion
excerpts and each check's previous and current detectors. The offline
command prints that comparison with `--json`. A build-input revision hashes
the captured files and can stay the same when only the profile changes.

- `retained` requires at least one current detector on the same path.
  `fewer_detectors` counts retained checks with less redundancy.
- `lost` distinguishes a reached edit that now passes from a path the
  selected tests no longer exercise. Closing a gap elsewhere cannot offset
  a loss.
- `gained` counts previously undetected, comparable checks that now have a
  detector. A new expression has no previous outcome.
- `review` keeps noncomparable evidence visible. Review a rewritten
  expression or a renamed function before adopting a fresh reference.

Known gaps and new edits can leave `impact_exit_code` at 1 even when
`exit_code` is 0. To require both, check both fields. The reduced
`selected-profile.json` is emitted only when both checks pass. Continue to
use `--base` or `--at` to assess functions outside the reference scope.

## Query lost assertions in the graph

The new graph keeps historical assertion sites separate from current test
definitions. A `VerificationChange` links to each current `ImpactAssessment`
through `observed`. The following query recovers the earlier test and line
for each lost edit.

```python
import json
from pathlib import Path
import pygrap

folder = Path("target/rank-weaker")
report = json.loads((folder / "report.json").read_bytes())
graph = pygrap.IndexedKnowledgeGraph(str(folder / "graph"))
start = report["nodes"]["requirements"]["RRF-FUSION"]
query = [
    pygrap.PathStep(label="VerificationChange", edge_equals={"role": "history", "state": "lost"}),
    pygrap.PathStep(label="PriorAssertion", edge_equals={"role": "previous_detector"}),
]
for change, site in graph.trace_paths(start, query)["paths"]:
    print(graph.get_node_text(change["to"]), graph.get_node_text(site["to"]), site["properties"]["line"])
```
