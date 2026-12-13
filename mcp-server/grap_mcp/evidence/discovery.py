"""Deterministic candidate generation. No access to tests, plans or graph data."""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from decimal import Decimal
from operator import ge, gt, le, lt

# Probe spacing is a test-design choice. It does not specify instrument precision.
_NUMBER = r"[-+]?\d{1,15}(?:\.\d{1,8})?"
_UNIT = r"(?:ms|µs|us|ns|s|seconds?|milliseconds?|minutes?|hours?|Hz|kHz|MHz|V|mV|A|mA|°C|bytes?|bits?|KiB|MiB|%)"
_RANGE = re.compile(
    rf"\b(?:in (?:the )?range(?: of)?|from)\s+(?P<low>{_NUMBER})\s+to\s+(?P<high>{_NUMBER})"
    rf"(?:\s*(?P<unit>{_UNIT}))?(?![\w%]|\.\d|,\d)", re.I)
_POWER = re.compile(r"\s+or\s+not\s+(?:a\s+)?power\s+of\s+(?:two|2)\b", re.I)
_MODAL = re.compile(r"\b(?:shall|must)\b", re.I)
_GUARD = re.compile(r"^(if|when|while|unless|after|before|without|where)\s+(.+?),(?!\s*(?:and|or)\b)\s+", re.I)
_TAIL = re.compile(r"\s+(only if|only when|if|unless|when|while|after|before)\s+(.+)$", re.I)
_DOCUMENT = re.compile(r"\b(?:(?:user |reference )?manual(?=\s+(?:shall|must))|documentation|user guide|guidelines?)\b", re.I)
_SENTENCE = re.compile(r"(?<=[.!?;])\s+(?=[A-Z0-9\x60])")
_CLAUSE = re.compile(r",\s+(?:and|but)\s+(?=[^,;]*?\b(?:shall|must)\b)|\s+(?:and|but)\s+(?=(?:shall|must)\b)", re.I)
_LIMITS = {
    ge: ("at least", "not less than", "no less than", ">=", "≥"),
    le: ("at most", "not more than", "no more than", "within", "no later than", "not exceed", "<=", "≤"),
    lt: ("less than", "smaller than", "below", "<"),
    gt: ("more than", "greater than", "above", ">"),
}
_RELATIONS = {word: relation for relation, words in _LIMITS.items() for word in words}
_OPERATORS = "|".join(re.escape(word) for word in sorted(_RELATIONS, key=len, reverse=True))
_COMPARE = re.compile(
    rf"(?P<op>{_OPERATORS})\s*(?P<number>{_NUMBER})(?:\s*(?P<unit>{_UNIT}))?(?![\w%]|\.\d|,\d)", re.I)


def matches_name(name, requirement):
    """A lexical cross-check on a link, never sufficient to establish one."""
    def words(text):
        return {word.removesuffix("s") for word in re.findall("[a-z0-9]+", text.lower())}

    terms = words(name)
    return bool(terms) and terms <= words(requirement["title"] + " " + requirement["text"])


def _bounds(sentence):
    """Emit the literal relation and probes, never an inferred pass/fail oracle."""
    for match in sorted([*_RANGE.finditer(sentence), *_COMPARE.finditer(sentence)], key=lambda m: m.start()):
        start, end = match.span()
        prefix, suffix = sentence[:start], sentence[end:]
        if (start and prefix[-1].isalpha() and match[0][0].isalpha()
                or re.search(r"\b(?:not|no|never)\s+$", prefix, re.I)
                or re.match(r"\s*(?:/|\*|\+|±|\.\.|\^|[eE][+-]?\d|-\s*\d)", suffix)):
            continue
        limits = ([Decimal(match["low"]), Decimal(match["high"])] if match.re is _RANGE
                  else [Decimal(match["number"])])
        if limits[0] > limits[-1]:
            continue
        step = Decimal(1).scaleb(min(n.as_tuple().exponent for n in limits))
        probes = {n + delta * step for n in limits for delta in (-1, 0, 1)}
        extra = _POWER.match(suffix)
        op = _RELATIONS[match["op"].lower()] if match.re is _COMPARE else None
        power = extra and op == lt and step == 1 and not match["unit"]
        if power:
            end += extra.end()
            # Include a power of two on the allowed side and its non-power neighbour.
            threshold = max(2, int(limits[0]))
            pivot = 1 << (threshold - 1).bit_length()
            probes.update(map(Decimal, (0, 1, pivot, pivot + 1, pivot * 2)))

        def matches(value):
            if power:
                n = int(value)
                return n < limits[0] or n <= 0 or bool(n & (n - 1))
            if op is not None:
                return op(value, limits[0])
            return limits[0] <= value <= limits[1]

        def explain(value):
            notes = []
            for limit in dict.fromkeys(limits):
                delta = (value - limit) / step
                if delta in (-1, 0, 1):
                    position = {-1: "Just below", 0: "At", 1: "Just above"}[delta]
                    notes.append(f"{position} {limit:f}")
            if power:
                n = int(value)
                notes.append("Power of two" if n > 0 and not n & (n - 1) else "Not a power of two")
            return ". ".join(notes)

        yield dict(expression=sentence[start:end], unit=match["unit"], step=format(step, "f"),
                   limits=[format(n, "f") for n in limits],
                   relation={ge: ">=", le: "<=", gt: ">", lt: "<", None: "range"}[op],
                   kind="range" if op is None else "power_or_lower_bound" if power else "comparison",
                   probes=[dict(value=format(n, "f"), matches=matches(n), reason=explain(n))
                           for n in sorted(probes)])


def _guard(sentence, modal):
    """Identify an explicit guard. Preserve ambiguous coordination verbatim."""
    m = _GUARD.match(sentence)
    if not m and modal:
        m = _TAIL.search(sentence[modal.end():].rstrip(".;"))
    if not m:
        return None
    keyword, text = m[1].lower(), m[2].strip()
    guard = dict(keyword=keyword, text=text)
    if keyword in {"only if", "only when"}:
        return guard
    parts = re.split(r"\s+(and|or)\s+", text, flags=re.I)
    operators = {word.lower() for word in parts[1::2]}
    terms = [re.sub(rf"^{keyword}\s+", "", t, flags=re.I) for t in parts[::2]]
    # Avoid turning noun lists and nested or mixed expressions into truth tables.
    if (keyword in ("if", "when", "unless", "while") and len(operators) <= 1
            and len(terms) <= 6 and not re.search(r"[,()]|\b(?:either|neither)\b", text, re.I)
            and all(re.fullmatch(r"[A-Z][\w.]*", t) or re.search(
                r"\b(?:is|are|has|have|was|were|can|does)\b|[<>=]", t, re.I) for t in terms)):
        operator = operators.pop() if operators else "single"
        base = operator != "or"
        guards = [[base] * len(terms)]
        for idx in range(len(terms)):
            values = guards[0].copy()
            values[idx] = not base
            guards.append(values)
        evaluate = any if operator == "or" else all
        guard.update(operator=operator, terms=terms,
                     scenarios=[dict(values=values, triggers=evaluate(values) != (keyword == "unless"))
                                for values in guards])
    return guard


def _action(sentence, modal, guard):
    """Generate an inspection or experiment, retaining the original claim."""
    if _DOCUMENT.search(sentence):
        return "review", "Find the passage that addresses each named topic and record its section."
    if re.search(r"\b(?:does not change|remains? (?:fixed|constant|unchanged))\b", sentence, re.I):
        return "proposal", "Capture the value at entry, under changing load and before exit. Compare all samples for stability."
    if not modal:
        return "review", "Check whether this context adds a constraint to an adjacent obligation."
    if guard:
        keyword = guard["keyword"]
        if keyword in {"only if", "only when"}:
            return "proposal", ("Check that the behavior cannot occur when the condition is false. "
                                "The condition alone does not require the behavior.")
        if re.search(r"\b(?:only|exactly) one of (?:the )?two\b", guard["text"], re.I):
            return "proposal", "Exercise each alternative alone. Use both and neither as controls and leave unspecified outcomes open."
        if len(guard.get("terms", [])) > 1:
            return "proposal", ("Vary one condition at a time. Check the stated response only when the "
                                "guard applies. Record the other outcomes without assuming an inverse.")
        if keyword in {"before", "after"}:
            return "proposal", "Record the event time and the behavior on both sides of that event. Check their ordering."
        if keyword == "while":
            return "proposal", "Observe the behavior at entry, throughout the active state and at exit."
        if keyword == "unless":
            return "proposal", "Check the response without the exception. Record the exception case separately."
        return "proposal", "Establish the stated condition and check the response. Repeat with the condition absent as a control."
    body = sentence[modal.end():].lower()
    if re.search(r"\b(?:not block|without blocking|non-blocking|concurrently)\b", body):
        return "proposal", "Hold one operation pending and measure whether an independent operation continues to progress."
    if re.search(r"\b(?:fail|be rejected|be reported as an? (?:[\w-]+ )?error)\b", body):
        return "proposal", "Exercise the stated failure case and record the precise error. Repeat with a valid control."
    if re.match(r"\s+not\b", body):
        return "proposal", "Attempt to elicit the prohibited outcome. Define an observation window and record any occurrence."
    if re.search(r"\b(?:fifo|in (?:the )?order|before|after)\b", body):
        return "proposal", "Record ordered input and output sequences with distinct identifiers. Compare order as well as counts."
    if re.search(r"\b(?:per|each|independent)\b", body):
        return "proposal", "Use two instances with different settings. Change one and compare both observations."
    return "review", "Define the stimulus and observable result before turning this statement into a test."


def derive(text: str):
    """Return inspectable candidates with exact half-open offsets into the input."""
    candidates = []
    breaks = [0, *(m.end() for m in _SENTENCE.finditer(text)), len(text)]
    for left, right in zip(breaks, breaks[1:]):
        sentence = text[left:right].strip()
        if not sentence:
            continue
        start = text.index(sentence, left, right)
        span = dict(start=start, end=start + len(sentence), quote=sentence)
        modal = _MODAL.search(sentence)
        document = _DOCUMENT.search(sentence)
        guard = None if document else _guard(sentence, modal)
        # Repeated modal verbs with an explicit connector indicate separate
        # obligations. Keep the entire sentence for inherited subjects or guards.
        clauses = [sentence]
        if modal and not document and not _GUARD.match(sentence):
            parts = _CLAUSE.split(sentence[modal.end():])
            clauses = [sentence[:modal.end()] + parts[0], *parts[1:]]
        for clause in clauses:
            active = _MODAL.search(clause)
            if active and active.start() == 0 and modal and modal.start():
                clause = sentence[:modal.start()] + clause
                active = _MODAL.search(clause)
            clause_guard = guard if len(clauses) == 1 else _guard(clause, active)
            method, action = _action(clause, active, clause_guard)
            candidate = dict(kind="clause", span=span, claim=clause,
                             modality=active[0].lower() if active else None,
                             negative=bool(re.search(r"\b(?:shall|must)\s+not\b", clause, re.I)),
                             guard=clause_guard, **{method: action})
            candidates.append(candidate)
        if not document:
            for boundary in _bounds(sentence):
                candidates.append(dict(kind="boundary", span=span, claim=sentence,
                                       boundary=boundary, guard=guard))
    if not candidates:
        candidates.append(dict(kind="clause", span=dict(start=0, end=0, quote=""),
                               claim="No requirement body available.",
                               review="Locate the source statement before proposing tests."))
    seen = Counter()
    for candidate in candidates:
        basis = candidate["kind"] + "\n" + candidate["claim"] + "\n" + candidate.get("boundary", {}).get("expression", "")
        key = hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]
        seen[key] += 1
        candidate["id"] = f"candidate-{key}-{seen[key]}"
    return candidates
