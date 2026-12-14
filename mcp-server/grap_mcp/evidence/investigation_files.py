"""Resume a self-contained experiment journal and publish a fresh, reproducible snapshot."""

from collections import defaultdict, deque
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from . import decision_cases, decision_files, investigation, investigation_review, recordings, report_files
from .invention import identity


def _json(obj):
    return (json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()


def _load(reader, path):
    raw, _ = reader.load(path, "input")
    return raw


def _readings(reader, spec, paths, request=None):
    if len(paths) > 64:
        raise ValueError("use at most 64 observation files")
    rows = []
    for path in paths:
        raw = _load(reader, path)
        for row, _ in decision_files.observations(raw, spec, request=request):
            rows.append(row)
            if len(rows) > decision_cases.MAX_SAMPLES:
                raise ValueError("too many observations")
    return rows


def start(path, observations, budget, *, invent=None):
    reader = recordings.CaptureFiles()
    spec = json.loads(_load(reader, path).decode("utf-8-sig"), object_pairs_hook=recordings._unique)
    design = None
    if invent is not None:
        design = json.loads(_load(reader, invent).decode("utf-8-sig"), object_pairs_hook=recordings._unique)
        if not isinstance(design, dict):
            raise ValueError("the experiment profile must be an object")
    decision_cases.validate(spec, [], before_expansion=design is not None and "vary" in design)
    return investigation.Session(spec, _readings(reader, spec, observations), budget=budget, invent=design)


def _supplied(raw, path, spec):
    if Path(path).suffix.lower() != ".jsonl":
        for row, _ in decision_files.observations(raw, spec):
            yield spec["cases"][row["case"]]["inputs"], row
        return
    fields = next(iter(spec["cases"].values()))["inputs"].keys()
    for i, line in recordings._lines(raw):
        row = json.loads(line, object_pairs_hook=recordings._unique)
        if (not isinstance(row, dict) or set(row) != {"question", "inputs", "answer", "source"}
                or row["question"] != spec["question"] or not isinstance(row["inputs"], dict)
                or row["inputs"].keys() != fields):
            raise ValueError(f"line {i} must match the question and name every input")
        yield row["inputs"], row


def _inventory(reader, spec, supply):
    """Key by the exact typed input, including for probes that have no case ID yet."""
    if len(supply) > 64:
        raise ValueError("use at most 64 supply files")
    inventory = defaultdict(deque)
    count = 0
    for path in supply:
        raw = _load(reader, path)
        for inputs, row in _supplied(raw, path, spec):
            inventory[identity(inputs)].append((row["answer"], row["source"]))
            count += 1
            if count > decision_cases.MAX_SAMPLES:
                raise ValueError("too many supplied observations")
    return inventory


def continue_study(session, *, reply=None, supply=()):
    """Expose one requested reading at a time. Never use acquisition inventory to pick tests."""
    reader = recordings.CaptureFiles()
    if reply:
        request = session.request
        if not request:
            raise ValueError("no outstanding request")
        rows = _readings(reader, session.catalog(), [reply], request)
        if len(rows) != 1:
            raise ValueError("return one completed reading for the requested case")
        session.submit(request["id"], rows[0])
    if not supply:
        return
    inventory = _inventory(reader, session.catalog(), supply)
    consumed = [event["reading"] for event in session.journal()["events"] if "reading" in event]
    sources = {r["source"]: r for r in consumed}

    def acquire(request):
        queue = inventory[identity(request["inputs"])]
        while queue:
            answer, source = queue.popleft()
            row = dict(case=request["case"], answer=answer, source=source)
            if isinstance(source, str):
                if sources.get(source) == row:
                    continue  # The same acquisition file may be supplied again on resume.
                sources[source] = row
            return row

    session.run(acquire)


def _artifacts(session):
    report, journal = session.report(), session.journal()
    raw = _json(journal)
    if len(raw) > recordings.MAX_BYTES:
        raise ValueError("journal exceeds the replay size limit")
    yield "journal.json", raw
    yield "report.json", _json(report)
    yield "review.html", investigation_review.render(report, journal).encode()
    if request := session.request:
        yield "record.csv", decision_files.worksheet(dict(spec=session.catalog()), request=request).encode()


def resume(folder):
    raw = _load(recordings.CaptureFiles(), folder / "journal.json")
    log = json.loads(raw.decode("utf-8"), object_pairs_hook=recordings._unique)
    session = investigation.replay(log)
    for name, value in _artifacts(session):
        with (folder / name).open("rb") as stream:
            if stream.read(len(value) + 1) != value:
                raise ValueError(f"{name} differs from replay")
    if not session.request and (folder / "record.csv").exists():
        raise ValueError("unexpected record.csv")
    return session


def write(session, dest, graph=False):
    if dest.exists():
        raise ValueError("choose a fresh output directory")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as temp:
        folder = Path(temp) / "result"
        folder.mkdir()
        for name, value in _artifacts(session):
            (folder / name).write_bytes(value)
        if graph:
            try:
                import pygrap
            except ImportError as exc:
                raise ValueError("--graph needs pygrap from this checkout") from exc
            from . import investigation_graph
            index = investigation_graph.record(pygrap.IndexedKnowledgeGraph(str(folder / "graph")),
                                               session.report(), session.journal())
            (folder / "graph-index.json").write_bytes(_json(index))
        report_files.publish(folder, dest)
