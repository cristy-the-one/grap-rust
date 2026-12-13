# Recover a detection that a passing suite lost

A ranking test used to reject two mistakes. It now accepts every finite
score. The original fixture still contains useful inputs and independent
expected values. Grap can build a separate regression test around the
assertion that actually caught each mistake.

[The repair command](../scripts/repair_impact.py) takes two complete
[impact runs](verification-regressions.md), the current checkout and
its profile. It reads Rust code from trusted local sources. The saved
reports identify the test, file hash, assertion location and call path.
A log message or assertion excerpt never becomes executable code.

## Try it on the ranking example

[Rebuild the Python extension](instrumentation.md#build-the-python-extension)
from this checkout. Generation needs `pygrap.cargo_test_layout`. Use the
[weakened copy](verification-regressions.md#reproduce-the-regression-in-a-copy)
from the regression walkthrough. Here the original repository is the trusted
reference and `target/rank-weaker-copy` is the current project.

```powershell
$inputs = @(
    'target/rank-weaker-copy',
    '--profile', 'examples/grap-impact.json',
    '--baseline', 'target/rank-reference',
    '--current', 'target/rank-weaker',
    '--reference', '.'
)
python scripts/repair_impact.py @inputs --out target/rank-repair-preview
Start-Process target/rank-repair-preview/review.html
```

The preview parses Rust and shows candidate code without running Cargo.
Review the setup as well as the assertion. Pass `--run` only if you trust
the project **and** the reference tests. Build scripts, procedural macros
and tests execute offline with your local permissions in a temporary copy.

```powershell
python scripts/repair_impact.py @inputs --run --out target/rank-repair
Start-Process target/rank-repair/review.html
```

One new test covers both losses in this example. Grap keeps the input
channels, the duplicate node and the independently calculated scores. It
removes the unrelated row-count assertion and retains the tolerance check.
The current test stays in place. The result is a separate Rust test in
the same module.

| Trial on the generated test | Required observation in both runs |
| --- | --- |
| Current implementation | Pass |
| Instrumented build with all edits inactive | Pass and reach the selected paths |
| Replace division with multiplication on the fusion path | Fail at the recovered assertion |
| Replace addition with subtraction on the fusion path | Fail at the recovered assertion |

All earlier tests run as well. The other caller, retrieval, must retain
its detections. In the example the expanded profile selects nine tests
and restores all four path and edit checks.

## Use a baseline from Git

When the current package lives at the same path in a Git checkout, use
`--ref` with the trusted commit containing the earlier test. Grap resolves
the commit once and reads the relevant blobs without checking out files.
For a separate source copy, use `--reference` as above.

```powershell
python scripts/repair_impact.py . --profile $profile --baseline $baseline --current $current --ref $trustedCommit --out target/proposal --run
```

Supply `--baseline-sha256` and `--current-sha256` to check pinned hashes of
the two `report.json` files. Store those hashes independently of the runs.
The current project and profile must match the measured snapshot. The
earlier test file must reproduce its recorded SHA-256, allowing Git newline
conversion only when that produces an exact match. If the file is unchanged
and only its profile link disappeared, Grap can restore the link without
any reference argument or new Rust code.

## Decide whether to adopt the result

The command writes to a new output directory. It leaves source, profiles
and existing runs untouched. Use `--json` for the machine-readable result
or open `review.html` to inspect the candidate and individual trial logs.

| Exit | State | Interpretation |
| ---: | --- | --- |
| 0 | `preview` or `no_loss` | No recommendation. A preview has no execution evidence. |
| 0 | `verified` | All lost detections recovered. Review the patch and updated profile. |
| 1 | `unavailable` or `unrecovered` | The available tests cannot cover every loss or a proposed test missed an expected detection. |
| 2 | `conflict` | The recovered assertion already fails twice on the original build. Check the expected value and the implementation. |
| 2 | `review`, `incomplete` or input error | Evidence is incomparable, stale or incomplete. No repair is recommended. |

Only `verified` produces `verified-profile.json` and, when code changed,
`verified.patch`. The patch paths are relative to the **current Cargo
project**. Apply it only there. The ranking example uses a disposable copy
and the main checkout already has its original strong assertion.

For a real repair at the Git repository root, review `git apply --check`
against the same revision, inspect the patch, then apply it and adopt the
profile changes together. The new profile preserves unrelated links.
Recheck the patched source with the original baseline and the new profile.

```powershell
git apply --check target/proposal/verified.patch
git apply target/proposal/verified.patch
python scripts/impact.py . --profile target/proposal/verified-profile.json --baseline $baseline --run --out target/rechecked
```

Skip the two patch commands for a link-only repair. Run the full project
suite before committing. A successful repair can coexist with older
unrelated coverage gaps. Inspect `impact_exit_code` in the verification
report for the ordinary score.

## Evidence and limits

- Grap audits both campaigns and recomputes losses from the comparisons.
  Changed requirement wording, ambiguous sites and missing paths need
  review before generation. A different caller cannot satisfy a lost check.
- The Rust parser locates plain synchronous `#[test]` functions, inline
  modules and whole assertion statements by source span. It can recover a
  deleted test while its file and enclosing module remain. Tests with extra
  attributes, custom return types or embedded assertion expressions can
  require manual work. Earlier fixtures can depend on helpers that changed.
- Selection greedily favors tests that cover more remaining losses. Ties
  prefer reconnecting an existing test, then smaller candidates. Removing
  another assertion can remove side effects. The full candidate set must
  pass together. There is no claim of a globally minimal test suite.
- A successful verification checks the dependency lock, ordered edits,
  paths and every earlier test outcome. Each proposed detection must fail
  at its intended statement twice with matching output and path evidence.
  A crash or ignored test cannot supply that evidence.
- `repair.json` records both report hashes, the proposed revision, changed
  file hashes and exact assertion locations. Open `verification/review.html`
  for the complete rerun. In `verification/graph`, each `VerificationRepair`
  links to its `TestDefinition` via `candidate` and to the fresh
  `ImpactAssessment` for each recovered edit via `recovers`.
