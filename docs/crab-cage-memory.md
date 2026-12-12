# Grap as Crab Cage search memory

Crab Cage needs cheap candidate gates and a rustc oracle. Grap belongs outside
that loop: index past source, diagnostics and outcomes to find evidence for the
next proposal. It should never decide that a candidate is correct.

The `crab_memory` example reads an existing run without modifying it:

```sh
cargo run --release --example crab_memory -- /path/to/crab-out "L0113 comparison"
cargo test --example crab_memory
```

It indexes `journal.jsonl` and the available `work/<hash>.rs` programs, links
candidates through shared diagnostic codes or failed case IDs, and combines BM25 seed retrieval
with graph traversal. Results carry the run path, journal line, candidate hash,
source path and recorded status. Missing source files leave metadata searchable.
For wrong answers, search by case ID, input, expected output or actual output.
A match can lead to other candidates that failed the same case in this run.
Older records without a failure field remain searchable. The importer streams
journal lines and ignores a torn final record, even mid-UTF-8 character.
Malformed complete lines are errors.
No model, embeddings, network service or new dependencies are needed.

A candidate hash is accepted only when it is exactly 16 hexadecimal characters.
That check stops path traversal through the hash. It is not filesystem
containment: a symlink already inside `work/` is followed, so the tool is for
trusted local run directories.

Recorded `proven` means agreement on that run's cases, with that run's compilers.
Search relevance does not strengthen that claim. Re-evaluate retrieved regions
against the current nugget and prove any promoted candidate with rustc. Do not
copy an entire saved program into a replacement region.

## Export recurring mistakes for a local model

Run this once in Grap for a trusted pass-all run. Use UTF-8 output.

    cargo run --quiet --example crab_memory -- /path/to/old-run --failures-json > failures.json

The exporter follows each failed case's edges to its candidates. It counts
identical tuples of case ID, input, expected output and actual output in a
stable order. Schema 1 contains a failures array with count and failure on
each row. These are counts of recorded first failures, not all failed tests.
The export includes case data. It omits source, notes, scores and paths.
No work files are read in this mode.

Use the file with Crab Cage's optional --failure-memory flag. The consumer
checks the current cases and sends a bounded selection to the local model.
Run all gates again on each proposal. Grap stays outside the compiler and
the evaluation loop.
