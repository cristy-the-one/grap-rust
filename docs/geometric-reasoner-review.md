# What Grap can learn from Geometric Reasoner 124M

**Adopt paired tests with independent expected answers. Defer model integration.**
The published MiniBench result holds up as a count of the recorded answers.
Its scope is narrow. Grap can use the testing method today to check whether
a decision changes for the right reason.

Reviewed 14 December 2026. All Sophontic references below use Julian D.
Michels’ [Geometric Reasoner 124M at df9caf5](https://github.com/SophonticAI/Geometric-Reasoner-124M/tree/df9caf53b5a0f43f6fa61e9fd96b1a74fd497b60).

## What the archive establishes

I checked Michels’ [MiniBench curriculum](https://github.com/SophonticAI/Geometric-Reasoner-124M/blob/df9caf53b5a0f43f6fa61e9fd96b1a74fd497b60/demo/data/curriculum/test-curriculum.jsonl)
and the [vanilla-format-rescued-vs-sophontic-v9 packet](https://github.com/SophonticAI/Geometric-Reasoner-124M/blob/df9caf53b5a0f43f6fa61e9fd96b1a74fd497b60/demo/data/packets/vanilla-format-rescued-vs-sophontic-v9/SHA256SUMS.txt#L3-L8).
All three SHA-256 digests matched for the curriculum, answer events and pair
results. Joining 12,000 events to the curriculum by pair ID and side, I
checked prompt equality, the recorded key and each trimmed output against
that key. Counting a pair only when both answers were correct reproduced
all 6,000 pair verdicts.

| Recorded condition | Correct answers | Correct pairs |
| --- | ---: | ---: |
| Sophontic Phase 4b | 6,000 / 6,000 | 3,000 / 3,000 |
| GPT-2 with a binary readout | 3,025 / 6,000 | 31 / 3,000 |

There are **2,967 distinct unordered pairs**. To reproduce the count, parse
each curriculum row as JSON and count unique values of
`tuple(sorted((row["original"]["prompt"], row["perturbed"]["prompt"])))`.
Keep exact strings. All 3,000 ordered pairs are distinct. Within D1, 33
pairs also occur in reverse. This changes how many distinct contrasts the
score represents. It says nothing about overlap with training data.

Every pair changes the correct answer. The [evaluation contract](https://github.com/SophonticAI/Geometric-Reasoner-124M/blob/df9caf53b5a0f43f6fa61e9fd96b1a74fd497b60/docs/pairrecord_v1.md?plain=1#L37-L50)
also supports changes to irrelevant facts that should leave the answer
unchanged. The headline score gives no measurement of that ability.
The ten external API models in the [comparison](https://github.com/SophonticAI/Geometric-Reasoner-124M/blob/df9caf53b5a0f43f6fa61e9fd96b1a74fd497b60/demo/data/README.md?plain=1#L1-L12)
saw only the 300 highest-difficulty pairs.

I did not run downloaded code or weights, retrain a model or independently
derive the gold labels. The release distinguishes [record validation](https://github.com/SophonticAI/Geometric-Reasoner-124M/blob/df9caf53b5a0f43f6fa61e9fd96b1a74fd497b60/demo/evaluation/verify.py#L26-L98)
from [inference checks on 60 sampled pairs](https://github.com/SophonticAI/Geometric-Reasoner-124M/blob/df9caf53b5a0f43f6fa61e9fd96b1a74fd497b60/demo/models/README.md?plain=1#L68-L70).
Its [scope statement](https://github.com/SophonticAI/Geometric-Reasoner-124M/blob/df9caf53b5a0f43f6fa61e9fd96b1a74fd497b60/docs/public_disclosure_boundary.md?plain=1#L14-L18)
excludes optimizer state and parts of the training process.

## How far does it transfer?

The [checkpoint](https://github.com/SophonticAI/Geometric-Reasoner-124M/blob/df9caf53b5a0f43f6fa61e9fd96b1a74fd497b60/demo/models/manifest.json#L14-L35) uses GPT-2 with
four latent positions. In the style of [COCONUT](https://arxiv.org/abs/2412.06769),
the [forward pass](https://github.com/SophonticAI/Geometric-Reasoner-124M/blob/df9caf53b5a0f43f6fa61e9fd96b1a74fd497b60/demo/models/pytorch/holodiff/v5_chain_forward.py#L150-L189)
feeds hidden states back into consecutive positions before a final readout.
The [adapter](https://github.com/SophonticAI/Geometric-Reasoner-124M/blob/df9caf53b5a0f43f6fa61e9fd96b1a74fd497b60/demo/models/pytorch/sophontic_geometric_reasoning.py#L135-L151)
feeds prompts into the predictor, which [decodes a single token](https://github.com/SophonticAI/Geometric-Reasoner-124M/blob/df9caf53b5a0f43f6fa61e9fd96b1a74fd497b60/demo/models/pytorch/sophontic_geometric_reasoning.py#L61-L90).
That output alone provides no path through a graph or checkable timing witness.

- **Training matters.** The authors describe [six synthetic task types with new instances](https://github.com/SophonticAI/Geometric-Reasoner-124M/blob/df9caf53b5a0f43f6fa61e9fd96b1a74fd497b60/docs/minibench.md?plain=1#L157-L206).
  [Paper 10](https://github.com/SophonticAI/Geometric-Reasoner-124M/blob/df9caf53b5a0f43f6fa61e9fd96b1a74fd497b60/manuscripts/10.%20CONTEXT_EXPANSION_AND_CEILING.md?plain=1#L962-L979) reports 60.47% for the foundation checkpoint
  and 90.53% for a closer control with matching training opportunity.
  [Several interventions changed together](https://github.com/SophonticAI/Geometric-Reasoner-124M/blob/df9caf53b5a0f43f6fa61e9fd96b1a74fd497b60/manuscripts/10.%20CONTEXT_EXPANSION_AND_CEILING.md?plain=1#L1028-L1078) in the final
  step to 100%. The table cannot isolate the effect of geometry.
- **Other tasks have different outcomes.** [Paper 11](https://github.com/SophonticAI/Geometric-Reasoner-124M/blob/df9caf53b5a0f43f6fa61e9fd96b1a74fd497b60/manuscripts/11.%20COMPARATIVE_BENCHMARK_REPORT.md?plain=1#L434-L458)
  reports a 19.3% macro average for strict pairs on five public benchmark
  families after further answer-supervised training. A separate [Paper 14
  experiment](https://github.com/SophonticAI/Geometric-Reasoner-124M/blob/df9caf53b5a0f43f6fa61e9fd96b1a74fd497b60/manuscripts/14.%20Oracle-Driven%20Progressive%20Latent%20Internalisation.md?plain=1#L11-L37) reports 91.0% with staged derivations versus
  45.5% for its control on one binary Horn entailment set. A later run
  confused unknown answers with false ones. These are author-reported
  experiments with different training and evaluation sets.

## What the method caught in Grap

The [local experiment](experiments/paired_checks.py) uses the same scorer
for two different engineering questions. Each trial holds an original
input, a change with a different expected answer and a control with the
same expected answer. The predictor receives individual inputs in shuffled
order. A pair passes only if **both answers are correct**. An unresolved
answer fails the pair. The scorer rejects repeated and reversed pairs.

With [pygrap built from this checkout](instrumentation.md#build-the-python-extension),
run from the repository root.

```powershell
python docs/experiments/paired_checks.py
python -m pytest mcp-server/tests/test_paired_checks.py -q
```

| Decision rule | Original correct | Change pair passed | Control pair passed | All three correct |
| --- | ---: | ---: | ---: | ---: |
| Typed retrieval, indexed | 144/144 | 144/144 | 144/144 | 144/144 |
| Typed retrieval, four shards | 144/144 | 144/144 | 144/144 | 144/144 |
| Remove the relation filter, each layout | 144/144 | 0/144 | 0/144 | 0/144 |
| Schedule competing jobs | 24/24 | 24/24 | 24/24 | 24/24 |
| Check average load alone | 12/24 | 0/24 | 12/24 | 0/24 |

**Retrieval.** Ask for the strongest test verifying a heartbeat requirement.
A and B verify it at confidence 0.95 and 0.90. C has a non-verifying link at 0.80.
Remove A's verification and B must win. Independently raise C's confidence
to 1.0 and A must still win. Without the filter the answers are A, A, C.
Every original passes even with that deliberate defect. The experiment
checks the returned edge and its direction. The 144 cases cover 24 node
orders and six assignments of names to roles on **one graph shape**.

**Scheduling.** The render deadline equals its execution cost. If graphics
starts at render completion, the job passes. One tick earlier, it misses.
The control shifts graphics one tick farther into the same outcome. The
average load is identical in each trial. The 24 cases vary the period,
release and cost on **one workload shape**. Half start with a miss.

These are deterministic regression checks with known answers. They show
that the method detects two deliberately introduced shortcuts. Neither
the number of permutations nor the pass rate estimates performance on
new graph shapes or real workloads. The experiment uses Grap's own code
and fixtures throughout.

## How to generalize the check

The [decision review](decision-checks.md) applies this method to new
questions, with or without a predictor. It also finds four-case examples
where changing one other field reverses the effect of an edit.

Build on [Grap’s executable laws](executable-laws.md) and the [paired
scoring idea](https://github.com/SophonticAI/Geometric-Reasoner-124M/blob/df9caf53b5a0f43f6fa61e9fd96b1a74fd497b60/perturbation_paradigm/scoring.py#L87-L118). Share a small
record containing the original case, one edit, both expected outcomes,
their derivation and the evidence for each observed outcome. Let each
domain define what counts as an answer and a valid explanation.

1. For the same base case, generate one edit that must change the answer
   and one that must preserve it. Compute expectations independently,
   using [bounded graph walks](../mcp-server/tests/test_retrieval.py#L128)
   or [tick-by-tick simulation](../mcp-server/tests/test_chain_schedule.py#L13).
2. Run each side separately. Score both answers and validate the returned
   path or timing witness. Report change and preservation rates separately,
   with denominators. Track unresolved or truncated runs explicitly. A
   [truncated search](retrieval.md#request-evidence-through-mcp) cannot
   establish absence.
3. Group reversed pairs, renamed nodes and reordered records by underlying
   fixture before splitting evaluation sets. Hold out entire graph shapes
   and workloads. Include a deliberately weakened implementation to show
   which faults the controls can detect.

To try a new domain, supply immutable inputs to `Trial(base, change,
control, expected, replacement)` and pass the trials and a prediction
function to `score`. The two labels are strings. A prediction can return
`None` if it lacks evidence. Keep labels and explanations outside the
predictor's input. See [the scorer tests](../mcp-server/tests/test_paired_checks.py)
for cases where a changed answer still fails.

**A second idea worth testing** is learning from intermediate derivations,
as in Paper 14. Grap already produces [failure witnesses](architecture-synthesis.md#scope-of-the-result).
An optional predictor could order the surviving routes for a design so
the first counterexample is found earlier. Merely reordering the designs
in an exhaustive grid saves no checks. Measure against checking the
previously failing route first, on unseen workloads, with identical budgets.
Record time, memory, checks, misses and unresolved cases. Only keep a
predictor if it saves work including inference cost. Require the existing
verifier to confirm each failure and check every route before acceptance.
An unresolved case must still block a claim of optimality.

Use Grap’s own fixtures. The release [reserves patent rights for code and
weights](https://github.com/SophonticAI/Geometric-Reasoner-124M/blob/df9caf53b5a0f43f6fa61e9fd96b1a74fd497b60/LICENSE#L58-L64) and [sets separate terms for the recorded
data](https://github.com/SophonticAI/Geometric-Reasoner-124M/blob/df9caf53b5a0f43f6fa61e9fd96b1a74fd497b60/LICENSE#L79-L91), including permission requirements for training.
