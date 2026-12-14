# Requirements from a wiki page

`build_automotive_graph.py` reads requirements from ReqIF. A team without a requirements
tool usually keeps its specification as a wiki page: headings, nested bullets, tables and
no identifiers. `scripts/confluence_to_reqif.py` turns such a page into a ReqIF file that
`read_reqif` accepts.

It reads a file and writes files. It does not contact the wiki, so the page text stays on
the machine. It needs only Python 3.11 or newer.

## Try it

The [lamp page](../examples/wiki-page/lamp_page.md) and its DBC are synthetic. After
[installing the bindings and script dependencies](../README.md#start-here-for-automotive),
run this from the checkout. No model server is needed.

```powershell
$demo = "target/lamp-demo"
python scripts/confluence_to_reqif.py examples/wiki-page/lamp_page.md --out "$demo/lamp_spec.reqif" `
    --prefix LMP --id-map "$demo/ids.json" --dbc examples/wiki-page/lamp_bus.dbc
python scripts/build_automotive_graph.py --reqif "$demo/lamp_spec.reqif" `
    --dbc examples/wiki-page/lamp_bus.dbc --release R1 --out "$demo/graph"
python scripts/generate_test_spec.py --preflight --graph "$demo/graph" `
    --scope-ids LMP-2.1-01,LMP-2.1-02,LMP-2.2-02
```

The graph links **8 of 12 mentions**. Two requirements reach `KeepAlive` and one reaches
`LampFault`. Each selected requirement has two context nodes, the signal and its frame.
Try adding `LMP-1-01` to the scope. The overview has zero context, so preflight exits 1.
`questions.txt` in the graph output contains all eight answers. Treat this file, the ID
map and the other outputs as private for real inputs.

The conversion step reports the following counts.

```text
input format=markdown
objects=11 skipped_not_normative=0
keywords shall_not=1 must_not=0 shall=1 must=1 should=0 may=1 will=0 none=7
open_points=1
ids new=11 kept=0 changed=0 retired=0
dbc messages=2 signals=4
names message=2 qualified=0 bare_unique=2 ambiguous=0 unknown=3 case_differs=0
```

`--list` adds the identifiers, the first line of each object and the names in each class.
Leave it out when the page must not appear on screen.

## Getting the page into a file

Save the page body as Markdown or as HTML. Both give the same objects. HTML can be the
wiki's own export or the body returned by its REST API. `--format` overrides the automatic
choice.

## What becomes an object

| In the page | In the ReqIF file |
|---|---|
| Heading | Chapter in the hierarchy; `read_reqif` returns it in `heading_path` |
| Paragraph | One object |
| Table row | One object, written as `Column: cell; Column: cell` |
| List item that is only a label, such as `Diagnostics:` | Chapter; each sub-item is an object |
| Any other list item | One object; its sub-items stay in its text, because they are its conditions |
| List item with no text | Nothing; its sub-items move up |

Every object has the type `Requirement`. The converter does not decide what is a
requirement. It records the first modal verb it finds in the attribute `Keyword` (`shall`,
`shall not`, `must`, `must not`, `should`, `may`, `will` or `none`) and marks text that says
TBD or TBC in `OpenPoint`. `--scope normative` filters by this first modal (`shall`, `must` or
`should`, including their negative forms). The default keeps every object. Keep that
default to retain table rows, assignments and timing statements for review.

## Identifiers

An identifier is `PREFIX-SECTION-NN`, for example `LMP-2.2-01`. The section is the number
of the nearest numbered heading.

With `--id-map FILE` the identifiers survive edits to the page:

- unchanged text keeps its identifier;
- edited text keeps it while the wording is at least 75% similar and in the same section;
- a removed item's identifier is retired and is not given out again.

Without `--id-map` the identifiers are positional and shift when an item is inserted.
Tests and review decisions that cite them would then point at the wrong text.

## Bus names

A requirement reaches a signal only through a mention that the build can link. With
`--dbc`, the converter compares identifier-like words with the DBC, without regard to case,
and counts them:

| Class | Meaning | Linked by the build? |
|---|---|---|
| `message` | a message name | yes |
| `qualified` | `Message.Signal` | yes |
| `bare_unique` | a bare name unique across all loaded buses | yes |
| `ambiguous` | a signal name that several messages own | no |
| `unknown` | looks like an identifier, not in the DBC | no |
| `case_differs` | found, but written in another case than the DBC | yes |

The converter's name counts are a preview. The graph also recognizes hexadecimal frame IDs
and checks collisions across the loaded sources. The two signals named `Level` need a
qualifier, for example `LMP_CMD.Level`. Inspect `ambiguous.json` for alternatives.
`--qualify-signals` remains available for external tools that require `Message.Signal`.
Grap can use the original wording directly. An explicit [alias file](runbook-first-real-run.md#3-build-the-graph)
can connect known pin names to their graph targets.

## Check a C host test

The [synthetic test](../examples/wiki-page/host/test_sleep.c) checks all four combinations
of wake and keep-alive inputs. Its `Test: sleep_entry Verifies: LMP-2.1-02` comment names
the exact test registered in CMake. With CMake 3.21+, a C compiler and a generator installed,
continue in the same shell.

```powershell
cmake -S examples/wiki-page/host -B "$demo/host"
cmake --build "$demo/host" --config Release
ctest --test-dir "$demo/host" -C Release --output-junit report.xml
python scripts/build_automotive_graph.py --reqif "$demo/lamp_spec.reqif" `
    --dbc examples/wiki-page/lamp_bus.dbc --release R1 --out "$demo/with-tests" `
    --junit "$demo/host/report.xml" --test-source examples/wiki-page/host/test_sleep.c
```

Question 7 drops from 11 unverified items to 10. Only the sleep-entry item gained an
incoming `verifies` edge. The report and source references, including SHA-256 digests,
are on the edge in `projection.json`. This records a passing tagged host test. The engineer
still needs to check what the assertions actually cover and that the report belongs to
the same revision as the source.

## Other outputs

- `--review-csv FILE` writes the identifier, section, chapter, keyword, open point and text
  of every object, for a reviewer to check the split.
- `--date` sets the timestamp written into the file. It is fixed by default, so the same
  page gives the same bytes.

## Limits

- Images, attachments and linked spreadsheets are not followed.
- A table needs a header row. Merged cells are not handled.
- HTML input is tested on pages written by hand in the shape of a wiki export.
