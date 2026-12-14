"""Bounds on a persistent unmeasured startup variable from repeated input histories."""


def certificate(rows):
    """Match a pairwise incompatible set of runs with a labeling of exactly that size.

    Children with different full input prefixes can reuse the same mode numbers.
    Different responses to one common prefix require disjoint mode ranges.
    """
    children = [{}]
    current, representative = {}, [None]
    for row in rows:
        run = row["run"]
        node = current.get(run, 0)
        answers = children[node].setdefault(row["history"], {})
        if row["output"] not in answers:
            answers[row["output"]] = len(children)
            children.append({})
            representative.append(run)
        current[run] = answers[row["output"]]

    # Every child has a larger index. The longest incompatible list gives the
    # lower bound, even if it takes several distinct response times to prove it.
    witnesses = [[] for _ in children]
    for i in reversed(range(len(children))):
        if not children[i]:
            witnesses[i] = [representative[i]]
        for answers in children[i].values():
            together = [run for child in answers.values() for run in witnesses[child]]
            if len(together) > len(witnesses[i]):
                witnesses[i] = together

    starts = [1] * len(children)
    for i, groups in enumerate(children):
        for answers in groups.values():
            label = starts[i]
            for child in answers.values():
                starts[child] = label
                label += len(witnesses[child])
    minimum = len(witnesses[0])
    return dict(minimum=minimum, bits=(minimum - 1).bit_length(), witness_runs=witnesses[0],
                assignments={run: starts[node] for run, node in current.items()})
