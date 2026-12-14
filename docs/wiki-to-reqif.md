# Requirements from a wiki page

`build_automotive_graph.py` reads requirements from ReqIF. A team without a requirements
tool usually keeps its specification as a wiki page: headings, nested bullets, tables and
no identifiers. `scripts/confluence_to_reqif.py` turns such a page into a ReqIF file that
`read_reqif` accepts.

It reads a file and writes files. It does not contact the wiki, so the page text stays on
the machine. It needs only Python 3.11 or newer.

## Try it

The page and the DBC in `examples/wiki-page/` are invented.

```powershell
python scripts/confluence_to_reqif.py examples/wiki-page/lamp_page.md --out run/lamp_spec.reqif `
    --prefix LMP --id-map run/ids.json --dbc examples/wiki-page/lamp_bus.dbc --list
python scripts/build_automotive_graph.py --reqif run/lamp_spec.reqif `
    --dbc examples/wiki-page/lamp_bus.dbc --release R1 --out run/graph
```

Give the ReqIF a different file stem from the DBC. The build uses the stem as the source id
and stops on a duplicate.

The first command prints counts:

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
TBD or TBC in `OpenPoint`. `--scope normative` keeps only objects with `shall`, `must` or
`should`. The default keeps everything, because an informal page states most testable facts
without a modal verb.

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
| `bare_unique` | a signal name that one message owns | no |
| `ambiguous` | a signal name that several messages own | no |
| `unknown` | looks like an identifier, not in the DBC | no |
| `case_differs` | found, but written in another case than the DBC | yes |

`--qualify-signals` rewrites each `bare_unique` name as `Message.Signal` and keeps the
page wording in the attribute `OriginalText`. On the example page this raises the linked
mentions from 3 to 6 of 10, and the signals reached by a requirement from 0 to 2 of 4.
Identifiers are computed from the page wording, so they are the same with and without
this option.

A large `unknown` count means the page names things the DBC does not: pins, nets or
internal variables. Those requirements will have no bus context for test generation.

## Other outputs

- `--review-csv FILE` writes the identifier, section, chapter, keyword, open point and text
  of every object, for a reviewer to check the split.
- `--date` sets the timestamp written into the file. It is fixed by default, so the same
  page gives the same bytes.

## Limits

- Images, attachments and linked spreadsheets are not followed.
- A table needs a header row. Merged cells are not handled.
- HTML input is tested on pages written by hand in the shape of a wiki export.
