# Which tests actually ran?

`trace_paths` follows a fixed sequence of typed edges from a known node. The
[evidence reader](../scripts/trace_evidence.py) uses it to answer two questions.

* Which test observations link to a requirement, and where did those results come from?
* Which I-PDUs and groups reference a signal in each ECUC configuration?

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
