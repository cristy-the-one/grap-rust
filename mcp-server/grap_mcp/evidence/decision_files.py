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
    if "uncertainty" in spec:
        settings = spec["uncertainty"]
        data.extend([settings["outcomes"], settings.get("upper_bounds")])
    if scope:
        data.append(scope)
    return sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()


def worksheet(report, *, request=None):
    spec = report["spec"]
    stream = StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    uncertain = "uncertainty" in spec
    prefix = ("request_id",) if request else ()
    writer.writerow((*prefix, *_FIELDS, "possible") if uncertain else (*prefix, *_FIELDS))
    for name in [request["case"]] if request else spec["cases"]:
        row = name, _digest(spec, name, report.get("scope")), "", ""
        if request:
            row = (request["id"], *row)
        writer.writerow((*row, "") if uncertain else row)
    return stream.getvalue()


def observations(raw, spec, scope=None, *, request=None):
    reader = csv.reader(StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    fields = (*_FIELDS, "possible") if "uncertainty" in spec else _FIELDS
    if request:
        fields = ("request_id", *fields)
    if next(reader, None) != list(fields):
        raise ValueError(f'expected CSV header {",".join(fields)}')
    for row in reader:
        if len(row) != len(fields):
            raise ValueError(f"line {reader.line_num} needs {len(fields)} fields")
        if request and row.pop(0) != request["id"]:
            raise ValueError(f"line {reader.line_num} does not match the outstanding request")
        key, digest, answer, source = row[:4]
        if key not in spec["cases"] or digest != _digest(spec, key, scope):
            raise ValueError(f"line {reader.line_num} does not match the question and inputs for {key}")
        if len(row) == 5 and row[4]:
            if answer:
                raise ValueError(f"line {reader.line_num} cannot have both answer and possible")
            answer = json.loads(row[4], object_pairs_hook=recordings._unique)
            if not isinstance(answer, (list, dict)) or not answer:
                raise ValueError(f"line {reader.line_num} needs a nonempty answer list or interval")
        if answer or source:
            yield dict(case=key, answer=answer or None, source=source), reader.line_num


def read(path, files=(), *, designs=False, scenarios=(), explain=False, holdout=()):
    if len(files) + len(holdout) > 64:
        raise ValueError("use at most 64 observation files")
    if holdout and not explain:
        raise ValueError("--holdout requires --explain")
    reader = recordings.CaptureFiles()
    raw, meta = reader.load(path, "question")
    spec = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=recordings._unique)
    scope = None
    sources = [meta]
    if scenarios:
        from . import workload_study
        if not designs or len(scenarios) > 15:
            raise ValueError("use --designs with up to 15 additional scenarios")
        reports = {"nominal": spec}
        for name, file in scenarios:
            decision_cases._name(name)
            if name in reports:
                raise ValueError("duplicate scenario name")
            raw, source = reader.load(file, f"scenario.{name}")
            reports[name] = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=recordings._unique)
            sources.append(source)
        spec, neighborhood, workloads = workload_study.combine(reports)
        scope = sha256(json.dumps(sources, sort_keys=True).encode()).hexdigest()
    elif designs:
        from . import decision_designs
        spec, neighborhood = decision_designs.question(spec)
        scope = meta["sha256"]
    decision_cases.validate(spec, [])
    evidence, validation, locations = [], [], []
    for prefix, paths, rows in (("R", files, evidence), ("V", holdout, validation)):
        for i, file in enumerate(paths, 1):
            raw, meta = reader.load(file, f"{prefix}{i}")
            sources.append(meta)
            for observation, line in observations(raw, spec, scope):
                if len(locations) >= decision_cases.MAX_SAMPLES:
                    raise ValueError("too many observations")
                rows.append(observation)
                locations.append(dict(file=meta["id"], line=line))
    report = decisions.analyze(spec, evidence, explain=explain, holdout=validation)
    if designs:
        report.update(scope=scope, neighborhood=neighborhood)
    if scenarios:
        report["workloads"] = workloads
        if workloads["state"] == "infeasible" and report["state"] == "resolved":
            report["state"] = "infeasible"
    for row, origin in zip(report["observations"], locations, strict=True):
        row.update(origin)
    return dict(report, spec=spec, sources=sources)
