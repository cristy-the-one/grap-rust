"""Replay a decision study against explicit, input-bound measurements."""

import csv
from hashlib import sha256
from io import StringIO
import json

from . import decision_cases, decisions, recordings


_FIELDS = ("case", "input_sha256", "answer", "source")


def _digest(spec, key, scope=None):
    # Bind a reading to its inputs. Changing a hypothesis should not discard a measurement.
    data = [spec["question"], key, spec["cases"][key]["inputs"]]
    if scope:
        data.append(scope)
    return sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()


def worksheet(report):
    spec = report["spec"]
    stream = StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(_FIELDS)
    for name in spec["cases"]:
        writer.writerow((name, _digest(spec, name, report.get("scope")), "", ""))
    return stream.getvalue()


def _observations(raw, spec, scope):
    reader = csv.reader(StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    if next(reader, None) != list(_FIELDS):
        raise ValueError(f'expected CSV header {",".join(_FIELDS)}')
    for row in reader:
        if len(row) != len(_FIELDS):
            raise ValueError(f"line {reader.line_num} needs four fields")
        key, digest, answer, source = row
        if key not in spec["cases"] or digest != _digest(spec, key, scope):
            raise ValueError(f"line {reader.line_num} does not match the question and inputs for {key}")
        if answer or source:
            yield dict(case=key, answer=answer or None, source=source), reader.line_num


def read(path, files=(), *, designs=False):
    if len(files) > 64:
        raise ValueError("use at most 64 observation files")
    reader = recordings.CaptureFiles()
    raw, meta = reader.load(path, "question")
    spec = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=recordings._unique)
    scope = None
    if designs:
        from . import decision_designs
        spec, neighborhood = decision_designs.question(spec)
        scope = meta["sha256"]
    decision_cases.validate(spec, [])
    sources, evidence, locations = [meta], [], []
    for i, file in enumerate(files, 1):
        raw, meta = reader.load(file, f"R{i}")
        sources.append(meta)
        for observation, line in _observations(raw, spec, scope):
            if len(evidence) >= decision_cases.MAX_SAMPLES:
                raise ValueError("too many observations")
            evidence.append(observation)
            locations.append(dict(file=meta["id"], line=line))
    report = decisions.analyze(spec, evidence)
    if designs:
        report.update(scope=scope, neighborhood=neighborhood)
    for row, origin in zip(report["observations"], locations, strict=True):
        row.update(origin)
    return dict(report, spec=spec, sources=sources)
