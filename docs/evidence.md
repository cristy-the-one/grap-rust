# Which tests actually ran?

`trace_paths` follows a fixed sequence of typed edges from a known node. The
[evidence reader](../scripts/trace_evidence.py) combines graph queries and local
document analysis to answer six questions.

* Which test observations link to a requirement, and where did those results come from?
* Which I-PDUs and groups reference a signal in each ECUC configuration?
* [Which checks does the requirement text suggest?](#discover-candidate-checks)
* [Where do the requirement, code, tests and runs disagree?](#look-for-contradictions)
* [Do recorded events satisfy ordering, timing and state rules?](temporal.md)
* [Which individual checks are still open?](#review-individual-obligations)

## Discover candidate checks

Start with the [synthetic controller requirements](../examples/requirements.txt).
The document path uses Python 3.11 or newer and the standard library. Run from
the repository root in PowerShell. Use new names for exported files.

```powershell
python scripts/trace_evidence.py examples/requirements.txt --discover --requirement BUS-01
python scripts/trace_evidence.py examples/requirements.txt --discover --html controller.html
Start-Process .\controller.html
```

BUS-01 asks for an acknowledgement within 50 ms when ignition is on and the bus
is awake. Grap proposes 49, 50 and 51 ms. It also suggests the following trials.

| Ignition on | Bus awake | What to check |
|---|---|---|
| Yes | Yes | Check the response against the deadline. |
| No | Yes | Record the response as a control. |
| Yes | No | Record the response as a control. |

This varies each condition once while holding the other fixed. The requirement
leaves the outcome of both controls unspecified. The step comes from the precision
of the written number. Confirm clock resolution and the physical domain before
choosing test inputs.

### Input and interpretation

* **Text** uses UTF-8, one requirement per paragraph. Prefix a paragraph with
  `[ID]` and a space for a stable key. The fallback is the filename stem and
  first line number.
* **ReqIF** uses requirement objects identified by SPEC-OBJECT IDENTIFIER.
  Headings and definitions are skipped. **RST** uses the existing
  `.. *_req:: Title` directives with an `:id:` field.
* **Evidence ZIP** reads the RST requirements from one selected revision.
  The discovery rules see only the body text. The next step uses the graph
  to look for matching inputs. No verification plan is read during discovery.

The deterministic rules recognise English `shall` and `must` clauses, some
explicit conditions, timing and order, simple comparisons and inclusive ranges
of the form `in the range 1 to 128`. Simple AND or OR guards of up to six
terms get one-at-a-time trials. `unless` inverts the condition. `only if`
introduces a necessary condition. Mixed or nested logic stays in the source
for review. A match in a probe table means the literal numeric predicate
holds, even if the required behavior is rejection. A reviewer must resolve
ambiguous wording, missing units, references to other sentences and the
expected result. The rules can miss constraints and misread natural language.

Use `--json` for the normalized body, file and body hashes, and the original
sentence behind each candidate. Half-open character offsets refer to that
body, including when a clause inherits its subject. Candidate IDs are local
to a requirement. They include a digest of the claim, kind and numeric
expression, plus an occurrence number for duplicates.

## Reproduce the Kyron example

Use Python 3.11 or newer and a pygrap wheel from this checkout. From the repository
root in PowerShell, use a virtual environment with maturin installed.

```powershell
maturin build --release -m crates/pygrap/Cargo.toml -o target/evidence-wheel
python -m pip install --no-deps --force-reinstall (Get-ChildItem target/evidence-wheel/*.whl | Select-Object -First 1).FullName
$zip = 'D:\workspace\grap-rust-evidence.zip'
python scripts/trace_evidence.py $zip
python scripts/trace_evidence.py $zip --matrix --revision c021cdcc
```

The archive is an external input. The first command on the ZIP checks the manifest
and lists project revisions. Choose a unique prefix. Each query constructs a fresh
in-memory graph. Use `--shards 4` to exercise the cluster path.

The original ZIP has one Kyron test-definition file for the selected revision.
To repeat the expanded analysis, the optional [collector](../scripts/expand_kyron_evidence.py)
retrieves 16 Python and 15 Rust files from the same commit, checks the
[SHA-256 pins](../scripts/kyron-sources.json) and writes a new ZIP. Use
`--checkout PATH` for offline operation with a byte-preserving local checkout.
It copies only raw inputs and manifest rows. The original archive is untouched.
The destination must be new.

```powershell
$full = 'target/kyron-analysis.zip'
python scripts/expand_kyron_evidence.py $zip $full
python scripts/trace_evidence.py $full --matrix --revision c021cdcc --run 48519364606
$req = 'comp_req__kyron_runtime__task_queue_size'
python scripts/trace_evidence.py $full --revision c021cdcc --requirement $req --parameter 1 --run 48519364606
python scripts/trace_evidence.py $full --revision c021cdcc --requirement $req --executed-only --json
python scripts/trace_evidence.py $zip --signal SIGNAL_D --variant com/sample/com.arxml
```

## What the archive demonstrates

At [Kyron c021cdcc](https://github.com/eclipse-score/kyron/tree/c021cdcc5acc4c598bc0e0e0cf7b8a2607f9dfc3),
the requirement file contains 24 component requirements. The table counts
requirements with at least one matching record in the selected inputs.

| Evidence for the push run | Original ZIP | Expanded ZIP |
|---|---:|---:|
| Rust `req-Id` references | 9 | 23 |
| Definition linked to a direct pytest result | 5 | 20 |

The [direct push job](https://github.com/eclipse-score/kyron/actions/runs/48519364606)
has 340 case observations, of which 325 connect to an explicit partial verification
annotation in the expanded input. The other 15 remain unlinked. Multiple requirements
can share an observation. A partial link and a passing test cannot establish complete
requirement coverage.

[Task queue size](https://github.com/eclipse-score/kyron/blob/c021cdcc5acc4c598bc0e0e0cf7b8a2607f9dfc3/src/kyron/docs/requirements/requirements.rst#L191)
illustrates why the entire [test identity and fixture](https://github.com/eclipse-score/kyron/blob/c021cdcc5acc4c598bc0e0e0cf7b8a2607f9dfc3/tests/test_cases/tests/runtime/execution_engine/test_builder_params.py#L38)
matter. These are two passing checks with different expected program outcomes.

| Test | Raw parameter | Configured size | Expected return code |
|---|---:|---:|---|
| `TestTaskQueueSize_Valid::test_valid[1]` | 1 | 2 | SUCCESS |
| `TestTaskQueueSize_Invalid::test_invalid[1]` | 1 | 1 | PANIC |

The push job reports 38 queue cases. The nightly console reports 760 observations
of the same 38 family and parameter pairs. The [Bazel push job](https://github.com/eclipse-score/kyron/actions/runs/48519365567)
records a cache hit and zero executed targets. Its XML matches an earlier
[run at 343d4af4](https://github.com/eclipse-score/kyron/actions/runs/48063796907)
byte for byte. The documentation run has the same XML but lacks a matching target
log, so its status is `predates_run`. The worker priority cases show three skips
in the cached report and three passes on the direct push.

Four requirements have no explicit test links in the expanded inputs. These are
review leads. The following checks are proposals, separate from the imported facts.

| Requirement suffix | Next check |
|---|---|
| `no_task_prio` | Inspect the spawn API and scheduler ordering independently. |
| `fifo_task_queue` | Check local order and global queue progress under sustained local load separately. |
| `yield_now` | Trace scheduling around a yield with another runnable task. |
| `yield_guideline` | Review the user manual for both guidance topics. |

For the TOPPERS sample, `SIGNAL_D` maps to receiving `IPDU_B` in
`com/sample/com.arxml`. The first timeout is 2.0, timeout 4.0, and receive
time base 0.1. The callback is `Rte_COMCbkRxTOut_sn0`. The two application
variants use `ComIPdu_1` and `Rte_COMCbkRxTOut_snD`. The reader isolates files
even when absolute ECUC paths coincide. Group membership alone says nothing
about runtime enablement. This is schema 4.0.3. No equivalence to R24-11
requirement numbers or runtime behavior is inferred.

## Compare suggested inputs with the archive

With the expanded ZIP from above, generate an offline report and editable plan.

```powershell
python scripts/trace_evidence.py $full --revision c021cdcc --run 48519364606 --discover --html target/discovery.html --draft-plan target/draft.json
python scripts/trace_evidence.py $full --revision c021cdcc --discover --requirement $req --json
python scripts/trace_evidence.py $full --revision c021cdcc --gaps --profile target/draft.json
```

For these 24 Kyron requirements, discovery creates 39 test suggestions
and 13 review items. Two numeric rules yield 11 probes. Eight values have
execution records in the push run. Three are absent from the linked fixtures
that Grap could decode.

| Rule | Values observed | Additional values to consider |
|---|---|---|
| Worker count from 1 through 128 | 0, 1, 128, 129 | 2 and 127 just inside the range |
| Reject sizes below 2 or outside the powers of two | 0, 1, 2, 4 | 3 isolates the power-of-two constraint above the minimum |

The script compares configured values after fixture transformations. It requires
a source-declared link, one numeric rule and a single decoded fixture name
whose words occur in the title or body. This association is a hypothesis.
Units, decimal scales and conflicting names leave it unmapped. Other tests,
fixtures that could not be decoded and unlinked observations may cover the value.

| Probe state | Meaning in the selected evidence |
|---|---|
| `observed` | At least one matching pass, failure or unexpected pass in a confirmed execution. |
| `report_only` | A matching case exists without such an execution, for example a cached result or a skip. |
| `not_observed` | The fixture contains the value but no matching, consistently linked observation was found. |
| `missing_from_fixture` | The value is absent from the decoded linked fixtures. |
| `unmapped` | The document stands alone or Grap could not select an input. |

The draft uses the existing version 1 plan format. It preserves the requirement
hashes and emits only `proposal` and `review` checks. All 24 requirements remain
open even when a suggested input ran. Before promoting a suggestion to a scored
check, confirm its meaning and supply the pinned test source, selector, assertion
lines and any required inputs as described below. Keep the original plan intact.

## Look for contradictions

Use the pygrap wheel from this checkout. The new `rust_evidence` binding reads
Rust syntax with `syn` and keeps source locations. It never builds the archived
project or expands its macros. From the repository root, select the ZIP and
revision used above.

```powershell
python scripts/trace_evidence.py $full --revision c021cdcc --run 48519364606 --contradictions
python scripts/trace_evidence.py $full --revision c021cdcc --run 48519364606 --contradictions --html target/conflicts.html
python scripts/trace_evidence.py $full --revision c021cdcc --contradictions --requirement $req --json --fail-on-conflict
```

The HTML starts with boundaries, conflicting values, failed tests and gaps.
Clear the checkbox to see the full comparison. Each row concerns a single
requirement and configured integer. For example, an inclusive maximum of 16
and a Rust expression `n < 16` disagree at 16. Grap checks neighbours of the
implementation's constants too. An internal exclusion like `n != 9` can surface
even when the test fixtures jump straight from 1 to 16.

| Evidence | What the comparison uses |
|---|---|
| Requirement | One supported English configuration range or explicit acceptance or rejection rule. Ranges include both endpoints. Outside values require an explicit rejection statement. A one-way rule leaves its inverse unspecified. |
| Rust | A single linked, top-level inherent setter with an unsigned argument. The leading `assert!` can join integer comparisons and `is_power_of_two()` with `&&`. Simple assignments and a trailing `self` may follow. |
| Test intent | A linked pytest definition must directly forward the decoded fixture into the same field of the `runtime` dictionary in `test_config`. Its first executable statement must assert `results.return_code == ResultCode.SUCCESS` or `ResultCode.PANIC`. |
| Run | Counts by run, attempt, origin and status, with a sample source locator per group. Only consistently linked passes and failures from confirmed executions qualify as direct results. |
| Recorded outcome | Optional JUnit testcase property `return_code`, with exactly one integer and an archived `test_harness` file named `result_code.py` defining distinct literal values of `ResultCode.SUCCESS` and `ResultCode.PANIC`. Other codes remain undecoded. |

This comparison interprets SUCCESS as acceptance and PANIC as rejection.
Passing a setter's guard only permits entry. A subsequent operation may fail
for an unrelated reason. A failure by itself supplies no actual return code.
Review the individual assertion and the surrounding scenario before assigning
a cause. Conflicts count distinct requirement/input pairs. One input can have
several disagreeing pairs of sources. The JSON includes paths, source hashes,
lines, fixture parameters, test names, grouped observations and reasons for
abstention. `--run` limits observations and preserves the static comparisons.

For Kyron revision `c021cdcc`, run `48519364606`, the analysis compares two
of 24 requirements. It finds **no conflicting input among 49 sampled values**.
There are 46 linked direct results and no decoded return codes. The 22 other
requirements stay outside this comparison.

| Candidate | Linked pytest fixture | Rust unit-test source in the expanded archive |
|---|---|---|
| 2 workers | Absent | Four calls in `runtime_impl.rs` |
| 127 workers | Absent | `MAX_NUM_OF_WORKERS - 1` in `execution_engine.rs` |
| Queue size 3 | Absent | No matching call found by this reader |

Rust test references are syntax matches on the builder type and method names,
including conditional tests. They say nothing about whether those tests ran.
The reader follows literal arguments and simple file-local integer constants.
It does not resolve imports, aliases, build configurations or dynamic dispatch.
For `usize` the comparison conservatively uses the 32-bit range. Individual
test configurations may include other variables. Unbound tests, unreadable
Rust files and unsupported predicates stay visible. Agreement is limited to
the inspected inputs.

By default the command reports findings and exits successfully. With
`--fail-on-conflict`, a conflicting input yields exit 1. An empty comparison
or Rust parse error without any detected conflict yields exit 2. A partial
comparison can still exit 0. Check `summary.abstained` if other requirements
matter for a release decision. The [synthetic regression tests](../mcp-server/tests/test_contradictions.py)
exercise changed limits, a contradictory passing test, cached reports, skipped
cases, ambiguous inputs and actual return codes.

## Review individual obligations

The [Kyron plan](../examples/kyron-obligations.json) proposes 86 checks across
24 requirements. This is a draft engineering interpretation of the supplied
sources. Keep it separate from blinded evaluation labels. A passing example
does not establish general conformance.

After building the expanded ZIP above, try the direct push run in PowerShell.

```powershell
python scripts/trace_evidence.py $full --revision c021cdcc --run 48519364606 --gaps --requirement $req
python scripts/trace_evidence.py $full --revision c021cdcc --run 48519364606 --gaps --html target/review.html
python scripts/trace_evidence.py $full --revision c021cdcc --run 48519364606 --gaps --json --fail-on-gap
```

Open the HTML file locally. Clear **Show only open items** to see passing
samples as well. The page works offline. Source links open the corresponding
revision on GitHub. Choose a new output name for each export.

For this run, 55 checks have matching passing samples. The other 31 split into
15 proposals, 14 manual reviews, one missing fixture input and one inconclusive
result. Twenty requirements have at least one open check. The original ZIP
alone lacks the test files for 41 checks. Those appear as `missing_source`.

* **Queue size** — the valid fixture transforms 1 into 2. The invalid fixture
  uses 1 directly. The plan also probes 3, the closest invalid input above the
  minimum. The selected invalid fixture does not contain 3. This boundary input
  is an engineering choice. Another proposed test compares two engines configured
  with different sizes.
* **Fixed worker pool** — observing the configured count in a snapshot leaves
  stability over time open. The proposal asks for observations under changing load.
* **Error handling** — the selected handler check passes for 10 and 30 tasks and
  reports expected failures for 31 and 128 tasks. A mixed set stays inconclusive.

### Reading the results

1. A plan selects one project. Requirement IDs map to the SHA-256 of their UTF-8
   body text as returned by the reader. A changed body produces `stale_requirement`.
   A missing requirement and a requirement without a plan both keep the gate open.
2. Each executable check names one complete test family, the SHA-256 of its
   source file and specific one-based assertion lines. The test must explicitly
   cite the requirement. Direct assertion sites must occur before possible early
   returns or yields. Nested assertions, implicit assertions in helpers and
   dynamic inputs require separate review. Static checks do not prove which
   instructions ran.
3. If a fixture and values are specified, match the decoded values after
   transformation. Distinguish an absent fixture value from a defined case
   without observations. Every required value must have a passing observation
   in the same report. Repetitions and separate partial runs cannot fill a gap.
   Without a value filter, a check samples the selected family. The tool does
   not infer that every parameter or scenario ran.
4. Only executed reports can support a check. Conflicts, linked failures,
   skips, unexpected passes and expected failures prevent a clean result.
   Cached evidence remains inspectable. Omit `--run` to consider all reports
   at the revision. The check gate is conservative across repeats.
5. `--fail-on-gap` returns 1 for any open item in the requested scope. Without
   that switch a completed report returns 0. Invalid requests return 2.
   `--gaps` cannot be combined with `--parameter` or `--executed-only`, which
   could hide missing inputs or the reason a run cannot provide evidence.

### Adapting the plan

Use `--profile path/to/plan.json` with `--gaps`. Start from the example's
`version`, `project`, `files` and `requirements` maps. The version is 1.
Each file alias has a project-relative `path` and lowercase `sha256`. Each
requirement has a `text_sha256` and a list of checks with unique local IDs.
Every check carries an `id`, a `claim` and one of three kinds of evidence.

| Kind | Required fields | Interpretation |
|---|---|---|
| Test | `test`, `assertions` | `alias::Class::method` and direct assertion line numbers. Optionally pair `fixture` with a list of integer `values`. |
| Review | `review` | A person must inspect the named evidence. |
| Proposal | `proposal` | A candidate test or observation to add. |

Review the claim, assertion semantics, expected results and source changes
before updating any hashes. The tool verifies source identity and matching
observations. The plan author remains responsible for the meaning of each link.

## Trace semantics

```python
import pygrap

steps = [
    pygrap.PathStep(incoming=True, label="TestDefinition",
                    edge_equals={"role": "partially_verifies"}),
    pygrap.PathStep(label="Observation", edge_equals={"role": "has_observation"}),
    pygrap.PathStep(label="Run", edge_equals={"role": "observed_in", "origin": "executed"}),
]
report = graph.trace_paths(requirement_node, steps, max_hops=100_000)
```

The corresponding Rust types are `PathStep` and `PathReport`. The indexed
graph, shard router and sharded graph share edge expansion with ranked retrieval.
A step combines direction, reached label, minimum strength, required property names,
typed equality and inclusive numeric ranges. Each hop retains the stored arrow,
properties and local edge ID where one exists. Paths can revisit a node. Distinct
edges survive even when two routes terminate at the same run. `widths` counts
matching prefixes after each step. An empty sequence has one empty match.
Exceeding the prefix or output hop budget raises an error and returns no partial page.

The verification adapter also follows direct JUnit `PartiallyVerifies` links.
The two routes are joined by observation identity. A JUnit-only link stays on
that one result. A console line needs a matching source declaration at the
same revision, file, class and method. A disagreement is flagged as
`link_mismatch` and excluded from positive conclusions.

## Evidence limits

* The manifest checks internal integrity. It cannot authenticate the publisher.
  Paths must be under `raw/<project>/<revision>/`. The ZIP may contain at most
  256 MiB uncompressed. The reader ignores tools, generated reports and
  `references.jsonl`. A null path and digest denote a reference only.
* The Python reader recognizes literal `partially_verifies` lists, in-file
  single inheritance, and simple bounded integer fixtures. It never imports
  archived code. A decoded input describes the fixture's returning branch.
  Unsupported inputs stay unknown. Run controls, skips and assertions still matter.
* Run and attempt IDs must agree with the archived Actions metadata and head SHA.
  The parser targets Kyron-style pytest logs and single-target Bazel summaries.
  `--executed-only` selects reports with execution evidence. Individual cases
  can still be skipped, xfailed or failed. Check per-case outcomes with `--json`.
* `execution_observed` means at least one linked pass, failure or unexpected pass
  in an executed report. It is independent of test success. Missing links describe
  the supplied material. Input hashes, source lines, JUnit ordinals, run IDs and
  skip reasons are available in the JSON trace.
