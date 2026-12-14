# Invent an experiment

What if every chilled parcel also went to the west station? Repeating
those trials cannot tell you whether temperature or station triggered
manual inspection. Grap can propose a combination you have never tried,
record the competing predictions and wait for an independent measurement.

Use the [investigation runner](autonomous-investigation.md) with
`--invent PROFILE.json` on a new study. The profile declares what you can
vary, what each model can predict and what each experiment costs.
You can also ask Grap to locate a change between two measured points.
If you can reset the system and the order of earlier inputs matters,
use [active identification](active-identification.md) to invent sequences.
The examples below use synthetic data, Python 3.11 or newer and fresh
output directories. Run them from the repository root.

## Break a correlation

The [parcel question](../examples/invention/parcels.json) lists three cases.
Its original model predicts automatic handling everywhere.

| Width | Chilled | Station | Measured handling |
| ---: | --- | --- | --- |
| 400 mm | No | East | Automatic |
| 401 mm | Yes | West | Manual |
| 401 mm | No | East | Automatic |

Two possible exceptions explain all three observations. Either chilled
parcels go to inspection or west station parcels do. The [profile](../examples/invention/parcels-domain.json)
allows Grap to change either input while keeping a listed width.

```json
{
  "vary": {"chilled": [false, true], "station": ["east", "west"]},
  "project": {"normal": []},
  "cost": 2
}
```

```powershell
$p = 'examples/invention'
$parcels = @("$p/parcels.json", '--observations', "$p/parcels.csv", '--budget', '4')
python scripts/investigate.py @parcels --invent "$p/parcels-domain.json" --out target/parcels-open
```

The runner pauses with exit 1. Open `target/parcels-open/review.html`.
Five combinations are new. Grap requests just one of them. Starting with
the 401 mm ambient parcel, change **only the station** from east to west.
The temperature rule predicts automatic handling. The station rule
predicts inspection. Give the operator a copy of the blank `record.csv`
to keep the forecasts private, or continue with the recorded trials.

```powershell
python scripts/investigate.py --resume target/parcels-open --supply "$p/parcels-trials.jsonl" --out target/parcels-result
python scripts/investigate.py --check target/parcels-result
```

The first answer is manual. Grap then challenges the surviving station
rule with a different parcel, 400 mm and chilled at the west station.
That result is also manual. The two trials cost 4 units. The evidence
supports the station rule among these candidates. A further explanation
could still agree on every measurement.

### Specify the domain

- `vary` gives a list of distinct scalar values for each adjustable input.
  Grap crosses those lists within each existing combination of the
  remaining inputs. The original cases and checks stay in place,
  including checks inferred from the original question. If the starting
  cases have no single-input comparison and you omit `checks`, Grap
  infers those comparisons from the expanded cases instead. The profile
  must then create at least one such pair.
- `project` names the inputs each original model depends on. An empty list
  means the model is constant. For example, `"location": ["station"]`
  reuses that model's listed prediction for the same station. Every
  original model needs one fixed answer per listed case. Contradictions
  in a projection invalidate the profile. A new combination is skipped
  if any model lacks a matching example. The dependency is an explicit
  assumption. Expected answers and readings never fill a model table.
- After the original checks agree, Grap can still distinguish named
  models that predict different answers on the new combinations. It
  stops comparing models once their predictions there agree. If every
  model fails, [exception discovery](missing-conditions.md) can test
  proposed rules across the expanded set.
- `cost` prices each new combination in whole units from 1 to 1,000,000,000.
  Listed cases keep their prices, including `null` for unavailable tests.
  Use `"exclude": [{"station": "west", "chilled": false}]` to disallow
  any measurement matching both values. Each exclusion applies to listed
  and generated inputs, including boundary searches. Prior evidence
  remains available. Choose exclusions that reflect your actual equipment.
- Use up to 256 values per field, 4,096 combinations before filtering,
  256 total cases in the expanded table and 64 exclusion patterns.
  `report.json` records the new cases and counts of existing, excluded
  and uncovered combinations under `invention`.

## Locate a change

A local cache returns a hit at 0 ms and a miss at 64 ms. Neither the
[question](../examples/invention/cache.json) nor its [profile](../examples/invention/cache-domain.json)
assumes an expiry rule. Ask for two adjacent ages with different answers.

```json
{"boundaries": [{"base": "start", "edit": "end", "step": 1, "cost": 1}]}
```

```powershell
$cache = @("$p/cache.json", '--observations', "$p/cache.csv", '--budget', '6')
$cache += @('--invent', "$p/cache-domain.json", '--supply', "$p/cache-trials.jsonl")
python scripts/investigate.py @cache --out target/cache-result
python scripts/investigate.py --check target/cache-result
```

| Age tested in ms | Reading | Remaining interval in ms |
| ---: | --- | --- |
| 32 | Hit | 32–64 |
| 48 | Miss | 32–48 |
| 40 | Hit | 40–48 |
| 44 | Miss | 40–44 |
| 42 | Hit | 42–44 |
| 43 | Miss | 42–43 |

The two endpoints establish a local change. There could be more changes
elsewhere, even between endpoints with the same answer.

- Name up to 16 distinct pairs of listed cases. Each pair must differ in
  exactly one integer input. The positive integer `step` defaults to 1
  and must divide the span. All other inputs stay fixed. The original
  investigation runs first, including any `vary` experiments.
- Grap uses direct readings to find the narrowest interval it can test
  with different answers at its ends. It chooses an affordable point
  nearest the middle, preferring a cheaper trial on a tie. A listed
  point retains its cost. Other points use the pair's `cost`. No table
  of all possible integers is needed. With several searches, Grap picks
  the cheapest proposed next trial and shares the readings.
- A reading outside the expanded model tables is marked `direct_only`
  in the history. It can narrow the interval without entering a model
  fit. Under [uncertainty](uncertainty.md) a point needs one plausible
  answer from its own evidence. Repeats cost money and require fresh
  sources. All trials share the same fault allowance.
- `located` identifies adjacent, measured grid points. `unbracketed`
  means the measured points agree. `blocked` means a needed measurement
  is unavailable. At a `budget` stop, `--resume` and `--add-budget` can
  continue from the same evidence.

## Supply measurements

The CLI reads files and never operates equipment. Use the usual
[blind worksheet or measurement function](autonomous-investigation.md#pause-for-a-reading).
Python callers can pass the profile as `invent=profile` to
`investigation.Session`. The journal preserves the profile and every
accepted request. A resumed study recomputes the original choices.

For prerecorded measurements without case IDs, pass a `.jsonl` file to
`--supply`. Each line contains exactly the question, all typed inputs,
the observed answer and a fresh source.

```json
{"question":"At what age does a cache lookup change?","inputs":{"tier":"local","age_ms":32},"answer":"hit","source":"Trial 1"}
```

The question and input values must match exactly. For example, `32`,
`32.0` and `"32"` are distinct. Use the question's answer labels and
units. The [cache trials](../examples/invention/cache-trials.jsonl) are
in reverse order. Only the requested reading enters the journal. If
several rows match, file and row order determine which comes first.
A missing reading pauses the study without charge.

With [graph export](autonomous-investigation.md#evidence-and-limits),
follow `invented → requested_in → result` from the study to a new
experiment's observation. Follow `localized → endpoint` to inspect the
readings supporting a measured change.
