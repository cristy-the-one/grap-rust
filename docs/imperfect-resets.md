# Test what survives a restart

A pending flag reads zero just after a restart. Would it still read
zero if someone had set the flag first? Grap can try both histories,
insert the same restart and compare the next read. The restart's own
acknowledgement cannot answer this question.

Choose the experiment according to what you can control.

| Starting condition | What Grap can establish |
| --- | --- |
| You can prepare a repeatable reference state before each trial | Learn a transition table, check where the restart sends each state and search for a way back to the reference state. |
| You can only collect continuous recordings from an unknown state | Find a direct counterexample to erasure. Matching readings leave erasure unresolved. |

Both modes assume deterministic behavior at the declared event timings,
apart from a bounded number of faulty recordings. The synthetic examples
use Python 3.11 or newer from the repository root. Choose fresh output
directories. The CLI only requests or reads measurements.

If a previously verified restart begins behaving differently,
[track changes](learning-under-change.md) with its certificate and
fresh trials from the same reference preparation.

## Try a flag that survives

In the [flag profile](../examples/imperfect-resets/flag.json), each trial
starts from a trusted preparation with the flag clear. This costs 2
units. The three timed inputs are `set`, `restart` and `read`. Each costs
1 unit and occurs 10 µs after the previous input or the preparation.
Reading consumes the flag. Grap receives no transition table.

The following field extends the [active identification profile](active-identification.md).

```json
{"resets": {"test": ["restart"], "max_faults": 1}}
```

`test` names one or more distinct keys from the input menu. Grap treats
each as an ordinary input whose effect must be measured. Here the
engineer assumes at most two reachable states and allows **one faulty
acquisition across the entire study**.

```powershell
$p = 'examples/imperfect-resets'
$flag = @('--identify', "$p/flag.json", '--budget', '117')
python scripts/investigate.py @flag --supply "$p/retained.csv" --out target/flag-retained
python scripts/investigate.py --check target/flag-retained
python scripts/investigate.py --verify-model target/flag-retained/certificate.json
```

Open `target/flag-retained/review.html`. Once `read` distinguishes two
histories, Grap inserts `restart` before that read. Compare the last
output in the [recorded runs](../examples/imperfect-resets/retained.csv).

| From the initial preparation | Runs | Final outputs |
| --- | --- | --- |
| Restart, read | 13 and 14 | 0, 0 |
| Set, restart, read | 21, 22 and 23 | 0, 1, 1 |

Trial 21 by itself would hide the effect. Each of the two answers has
support from two separate sources. Dropping any one acquisition still
leaves both answers. Grap can report retention as soon as it has this
evidence, even if the remaining budget cannot complete the model.

The complete study takes 29 trials and 117 cost units. The restart leaves
S0 in S0 and S1 in S1. To return to S0 from either possible destination,
the model suggests **read** at a cost of 1. This action consumes the
pending indication. Check its side effects before using it as a recovery
procedure.

## Try the same test with a misleading positive

```powershell
python scripts/investigate.py @flag --supply "$p/cleared.csv" --out target/flag-cleared
python scripts/investigate.py --verify-model target/flag-cleared/certificate.json
```

The [second recording](../examples/imperfect-resets/cleared.csv) has the
opposite error. Trial 21 reports 1, then trials 22 and 23 report 0. The
verified table sends both states to S0. Matching follow-ups alone would
be insufficient to establish this for all histories.

| Effect | Meaning |
| --- | --- |
| `retains` | At least two histories can still give different responses after the restart. |
| `restores` | Every state in the verified model goes to the initial state. |
| `reinitializes` | Every state goes to the same state, which differs from the initial state. |
| `unresolved` | The current evidence leaves the question open. |

For a verified model, Grap starts with the set of all possible
destinations of the restart. It applies each candidate input to the
entire set and visits sets in increasing total cost. The first path to
the singleton S0 is the cheapest fixed sequence that restores S0 from
every destination. The price excludes the restart already performed.
An empty sequence means the restart suffices. A null result means no
fixed sequence over the menu can do it. This calculation uses the model
and makes no assumptions about whether actions are reversible.

## Work without a trusted starting state

The [unknown-start profile](../examples/imperfect-resets/unknown.json)
omits `max_states` and declares the following settings.

```json
{"resets": {"test": ["restart"], "max_faults": 1, "start": "unknown", "depth": 1}}
```

```powershell
python scripts/investigate.py --identify "$p/unknown.json" --budget 50 --supply "$p/unknown.csv" --out target/flag-unknown
python scripts/investigate.py --check target/flag-unknown
```

In this [continuous recording example](../examples/imperfect-resets/unknown.csv),
the same sequence `restart → read` gives 1 at step 2 of trial 2 and
0 at step 4. Trial 1 also supports 0 and trial 8 supports 1. Even if
trial 2 is completely unreliable, the other two observations still
disagree. A single physical recording may support both answers but
counts at most once toward either answer.

The planner tries two identical restart and follow-up sequences in one
run. It can insert a preparation sequence between them. The follow-up
has 1 to `depth` inputs and the preparation has 0 to `depth`. Choose
depth 1 or 2. Both sequences use non-restart inputs. Trials are ordered
by cost and repeated at most `2 × max_faults + 1` times each. The
`reset_cost` field prices starting a recording, even when the initial
state is unknown.

- `retention_detected` means each requested restart has a measured
  disagreement beyond the fault allowance. The evidence includes exact
  run names and step numbers. This case exits 0.
- `inconclusive` means the finite menu of trials ran out without that
  evidence for every restart. A budget stop or missing trial can also
  leave the question open. These cases exit 1.

This mode produces no controller or certificate. Evidence of history
dependence cannot identify a particular physical memory element. Check
for omitted inputs, clock drift and configuration changes as well.

## Collect and verify evidence

Use the [blind worksheet, recording formats or Python measurement
function](active-identification.md#use-your-own-data). Give every
independent acquisition a unique run name. A new name does not make
a duplicated measurement independent. Keep absolute timestamps within
each run, including across the tested restart. The runner needs an
observable integer output for every input. Use zero for silence only
when the acquisition establishes silence.

- The fault allowance ranges from 0 to 3 whole runs. Several errors in
  one run spend at most one unit. With a trusted preparation, each
  prefix used for identification needs more than `max_faults` distinct
  sources agreeing on the whole output sequence up to that step.
  This conservative rule may require additional trials.
- For incompatible transcripts, Grap tries dropping either source in a
  conflicting pair, always removing its entire run from consideration.
  If every branch exceeds the shared limit, the result is `conflict`.
  Even a run with insufficient corroboration is checked against the
  final table. Too many incompatible runs can disprove the state bound.
- `--verify-model` independently replays the raw runs, recounts prefix
  support, verifies the exclusions and checks the state and transition
  evidence. Exclusions are disagreements with the verified table under
  the stated assumptions. They do not prove an instrument failed.
  Excluded runs stay in the certificate and are omitted from the
  generated Rust regression tests.
- `--check` also recomputes experiment choices, costs, findings, the
  offline review and text exports. With [pygrap installed](instrumentation.md#build-the-python-extension),
  add `--graph` to a new run. Follow `tests_restart → supported_by`
  from the study to the measurements supporting a contrast. Follow
  `excluded` to inspect incompatible recordings.
