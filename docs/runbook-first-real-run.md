# Runbook: the first real run (P-17, then GJ-06)

Use the [installation steps](../README.md#start-here-for-automotive) and try the
[offline lamp example](wiki-to-reqif.md) first. The example uses only invented inputs.
For real runs, use a separate private folder and a model served on this machine.

Commands are PowerShell, run from the root of the grap-rust checkout with its venv active.

**For a single command**, `scripts\first-real-run.ps1` does §1 to §5 and writes the §7 report
to `<run>\report.md`. Before anything runs, it refuses a run folder inside a git repository, a
model server that isn't on this machine, a model the server doesn't list, and a run id that
has already been used. Each step's full output goes to `<run>\logs\`. The report keeps only
the count and status lines, with their exit codes and durations. `-From generate` (or
`judge`) resumes an existing run, for example after the model server is fixed.

```powershell
.\scripts\first-real-run.ps1 -RunId p17-1 -ReqIf D:\corpus\spec.reqif -Dbc D:\corpus\bus.dbc `
    -Release R1 -ScopeIds REQ-A,REQ-B -Model <model id> -Recording D:\logs\drive.asc
```

---

The wrapper creates its own folder. Give it a new run ID. It checks the stub graph
before local statement extraction and checks the final graph again before generation.
`-SkipStubBuild` skips the first check if local extraction is needed to supply context.
Optional inputs are `-Aliases`, `-JUnit` and `-TestSource`. `-KeepRejected` stores a
failed validation in `<run>\rejected`. Use distinct filenames for copied inputs.

## 0. Rules for this run

These hold for every step and every file the run produces.

- **No customer file and no run output goes into either repository.** The ReqIF, DBC and ARXML
  files, the recordings, and everything the run writes (graph, workspace, emitted documents,
  `specification.json`, `request.json`, `verdict.json`) stay under the run folder in §1, which is
  outside both repositories. Don't copy any of them into `C:\dev\grap-rust` or
  `D:\projects\signal-loom`, and don't paste them into an issue, a PR, a chat or a model prompt
  outside this machine.
- **The model is local.** `--provider local` calls the server at `GRAP_LLM_BASE_URL` on this
  machine. Don't point that variable at a hosted service. Requirement text goes into the prompt,
  and it must not leave the machine without written clearance.
- **The gold set stays where it is.** It is read from `C:\dev\grap-gold\`. Open sheets are read
  by default. The sealed sheets are read only by `score_gold.py --sealed`, and only once the
  open results are settled (§6).
- **Share only reviewed aggregates.** Keep the per-requirement preflight lines, case IDs,
  ID map, alias table, logs, `questions.txt`, `ambiguous.json` and any rejected draft
  inside the private run folder. The wrapper omits the preflight and case IDs from
  `report.md`. Review paths and model identifiers before sharing any output.

---

## 1. Set up the run folder

For the manual commands below, use one new folder per run. Set `PYTHONUTF8` before
starting Python on Windows. The offline hashing embedder is sufficient for the examples.
It does not provide semantic similarity.

```powershell
$env:PYTHONUTF8 = "1"
$env:GRAP_EMBED_BACKEND = "hashing"
$RUN = "D:\grap-runs\p17-1"
New-Item -ItemType Directory -Force "$RUN\in", "$RUN\graph-out", "$RUN\ws", "$RUN\spec-out", "$RUN\judge-out" | Out-Null
```

Copy the inputs into `$RUN\in`: the ReqIF file(s), the DBC file(s), any ARXML file(s), and
(for §5) one recording as `.asc`.

If the requirements are a wiki page and not a ReqIF file, convert the page first with
`scripts/confluence_to_reqif.py`; see [requirements from a wiki page](wiki-to-reqif.md).

**Pick a scope before you start:** 3 to 10 requirements that you know well and that name
signals you can find in the DBC. The first run is for finding out what breaks, not for
covering the corpus.

---

## 2. Start the local model and check it answers

Start your model server; `scripts/serve-bonsai.ps1` starts the llama.cpp one. Then tell grap
where it is and which model to use:

```powershell
$env:GRAP_LLM_BASE_URL = "http://127.0.0.1:11434/v1"   # your server's /v1 address
$env:GRAP_LLM_MODEL    = "<model id your server lists>"
$env:GRAP_LLM_TIMEOUT  = "300"     # seconds per request on a CPU-only machine
$env:GRAP_LLM_RETRIES  = "0"       # fail quickly while checking this server
Invoke-RestMethod "$env:GRAP_LLM_BASE_URL/models" | ConvertTo-Json -Depth 4
python scripts/model_check.py
```

Pick a model ID in that list. The default request timeout is 120 seconds. Retries and
validation rounds can make total runtime longer. The model check builds the bundled
brake-light graph offline and times local generation, including validation, in a temporary
directory. Exit 0 means the model passed that one rehearsal. No minimum model size has
been established. A failure on this fixture is a reason to check the model, token cap or
timeout before sending a larger scope. The automotive commands accept only local HTTP(S)
endpoints on `localhost`, `127.0.0.1` or `::1` and disable proxies and redirects.

---

## 3. Build the graph

Start with a stub build. It uses extracted statement spans and identifier rules offline.
Check the scope before starting local extraction.

```powershell
python scripts/build_automotive_graph.py --reqif "$RUN\in\<spec>.reqif" --dbc "$RUN\in\<bus>.dbc" `
    --release <release> --out "$RUN\graph-stub"
python scripts/generate_test_spec.py --preflight --graph "$RUN\graph-stub" --scope-ids REQ-A,REQ-B,REQ-C
if ($LASTEXITCODE) { throw "Check requirement links before calling the model" }
python scripts/build_automotive_graph.py --reqif "$RUN\in\<spec>.reqif" --dbc "$RUN\in\<bus>.dbc" `
    --release <release> --out "$RUN\graph-out" --provider local
```

- `--dbc`, `--arxml` and `--reqif` can each be repeated. An ARXML file keeps the release from
  its AUTOSAR schema. `--release` is used for files that state none, including a DBC whose
  `VERSION` is blank.
- A failing step stops the build and names itself (`step N (name) failed: …`).
  `structural_missing` above zero stops it at step 7.

Compare the step 4 and 5 counts, the step 6 linking summary and `questions.txt` from the
two builds. Here is how to diagnose missing context.

- A DBC signal can be written as `Message.Signal` or by its bare name when unique across
  all loaded sources. The matcher folds case, recognizes underscore and camel-case
  boundaries, and preserves the original text. It also recognizes hexadecimal frame IDs
  such as `0x120`. A decimal timing value is never treated as a frame ID.
- `ambiguous.json` lists item IDs, character offsets and the competing graph keys. A new
  bus can invalidate an earlier automatic link. A rebuild preserves human decisions on
  unchanged mentions. Supply the entire bus set on each build.
- `bus.dbc` and `bus.reqif` use their filenames as source IDs when loaded together.
  A unique stem stays unchanged. Two inputs with the same filename still need distinct
  names. If a source ID changes, start a new graph folder and review links again.
- For a known hardware mapping, pass `--aliases "$RUN\in\names.csv"` to both builds.
  The CSV has the header `alias,entity_id`. For example, `FAULT_N,LMP_STATUS.LampFault`
  is valid only if that pin names the same quantity. The alias is one identifier.
  A target must be an exact unique native ID or full graph key. Conflicting spellings
  stay ambiguous. An alias cannot express inversion, unit conversion or a timing rule.

### Informal requirements and test evidence

The ReqIF reader keeps unrecognized types and explicit information as searchable elements.
Use `IsRequirement` or `Object Type` to disambiguate a generic export. For the Sheet 4
review packet, `make_testpoint_packet.py` tags each input with a `normative` flag.
The default triggers are `modal` (whole words `shall` or `must` regardless of case),
`assignment` (`Short press = flash`), `period` (`every 100 ms`) and `table` (table objects or
column-value rows). Use `--triggers modal` for a narrow sample or add `should` to the
chosen list. An explicit `Normative` flag takes precedence on eligible objects. The manifest
records the selected rules. These sampling rules leave the source text and graph intact.

For question 7, pass `--junit report.xml` from the same revision and optionally repeat
`--test-source test.c`. A case may end in `[Verifies: REQ-1]`, have a `Verifies` property
in the JUnit XML, or match a source comment exactly. For example, use
`// Test: sleep_entry Verifies: REQ-1, REQ-2`. A `// Verifies: REQ-1` comment immediately
above a simple `void test_name(...)` declaration also works. Only unique case names,
unambiguous requirement IDs and passing results create `verifies` edges. Failed, skipped
or duplicate cases leave the gap open. A JUnit report is a single snapshot. Grap does
not run the tests or prove that the tags reflect the assertions.
[Try the CTest example](wiki-to-reqif.md#check-a-c-host-test).

From here on, `graph-out` (the local build) is the graph used.

---

## 4. Generate the specification (P-17)

```powershell
python scripts/generate_test_spec.py --graph "$RUN\graph-out" --workspace "$RUN\ws" `
    --run-id p17-1 --scope-ids REQ-A,REQ-B,REQ-C --provider local --out "$RUN\spec-out"
```

- `--scope-ids` takes requirement ids (the ReqIF identifiers) or Requirement node keys,
  separated by commas. An id that matches no requirement is an error and nothing runs.
- **Success** prints `p17-1 <path to specification.json>` and exits 0.
- Local generation checks context before opening the workspace or calling the model.
  Empty, unknown or unreachable scopes exit 1. `--preflight` runs just this check on
  either graph. A nonzero count can include frames and other entities. Check the actual
  signals in question 2. Stub replies can still replay isolated validation fixtures.
- A failed validation prints the status and the number of issues on the last round.
  No specification or testpoints are emitted. To inspect the failed checks by case,
  add `--keep-rejected "$RUN\rejected"` with a **new** directory. It saves the final
  parsed draft and that round's issues together in `rejected.json`. Treat this as
  private diagnostic material. Invalid JSON has no parsed draft to retain.

Repeat with a new `--run-id` for each scope you try. Runs can share the workspace.

---

## 5. Judge a recording (GJ-06)

This needs a `specification.json` from §4, and one real recording of the same bus as the DBC.

Build loom-judge once, from the signal-loom checkout:

```powershell
cargo build --release -p loom-judge --manifest-path D:\projects\signal-loom\Cargo.toml
$LOOM = "D:\projects\signal-loom\target\release\loom-judge.exe"
```

Then:

```powershell
python scripts/judge_recording.py --spec "$RUN\spec-out\specification.json" --spec-id p17-1 `
    --log "$RUN\in\<recording>.asc" --dbc "$RUN\in\<bus>.dbc" --loom-judge $LOOM `
    --run-id p17-1 --workspace "$RUN\ws" --out "$RUN\judge-out"
```

- `--run-id` and `--workspace` must be the ones §4 used. An unknown run is refused before
  loom-judge starts.
- `--dbc FILE@CHANNEL` binds a DBC to one CAN channel. Without `@`, it applies to all of them.
- **Exit 0:** the verdict is imported as one `judge_verdict` event per case, and a counts line
  is printed. Share that line.
- **Exit 2:** loom-judge refused the request or the files; its own message is printed. Nothing
  is imported. A refusal is a finding: record it.
- **Exit 1:** loom-judge could not start, crashed, or the import refused the verdict (the
  verdict was for a different request, or the format is wrong). Nothing is imported.

`$RUN\judge-out` holds `request.json` and `verdict.json`. To look at a verdict case by case,
open the recording in signal-loom: it shows the same evidence the verdict was judged on.

---

## 6. Score the context and review the cases (P-17's remaining part)

```powershell
python scripts/score_gold.py --gold C:\dev\grap-gold\<automotive folder> --system "$RUN\spec-out\testpoints.json"
python scripts/export_testpoint_review.py --gold C:\dev\grap-gold\<automotive folder> `
    --system "$RUN\spec-out\testpoints.json" --out "$RUN\review.csv"
```

Fill the `verdict` column of `review.csv` (same, acceptable, wrong, missing) yourself. Score with
`--sealed` only after the open-sheet results are written down and nothing more will be tuned
against them. The first scores are the baseline; no threshold is set.

---

## 7. What to report back

Paste these into the chat. They contain no corpus content.

0. **The scorecard first.** The run's result is `verdicts=N of M cases (reviewed checks only)`: generated tests that
   reached a pass or a fail on the recording. A passed validation only lets a case in; on its
   own it is not a result. `cases_with_checks` shows how many cases the judge could test at
   all. `pass_already_held=K of P check passes` counts passes whose expected value already
   held before the trigger (loom-judge from SL-22 on): such a pass did not depend on the
   trigger, so it says little. `scripts\first-real-run.ps1` writes this block at the end of
   every run, including one that stopped. The headline counts pass and fail only over cases
   whose every check a person approved; review a check with
   `python scripts/review_checks.py --run <run> --approve <case>:<check>`.
1. The `step 4` and `step 5` lines of both builds (§3).
2. For each run id: the generation line, i.e. `p17-1 …` or `<status> n_issues=<n>` (§4).
3. The judge counts line, or the refusal message (§5).
4. Once §6 is runnable: the scorer's printed aggregates.
5. Anything that broke but isn't in this runbook, with the step and the exit code.

---

## Reading the generated testpoints

Each successful run writes `testpoints.json` beside `specification.json`. The `needs`
field contains the native IDs fetched for that requirement. The positive cases supply
the preconditions, stimulus, expected result and pass criterion. Distinct variants and
negative stimuli are joined in case order. The packet leaves the human testability
judgment open, so the scorer reports that figure as `n/a`.
