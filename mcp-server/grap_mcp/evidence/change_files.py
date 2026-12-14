"""Chronological import, replay, and optional handoff to active identification."""

from . import change_review, changes, identification_files, identification_proof
from . import investigation_files as files, recordings, report_files
from .investigation import _digest


FORMAT = "grap-changes-v1"


def journal(baseline, previous, captures, *, max_faults=None, learn_budget=None, max_states=None):
    if previous:
        log, _ = check(previous)
        certificate, runs = log["baseline"], log["runs"]
        max_faults = log["max_faults"]
    else:
        certificate, runs = files.read_json(baseline), []
        identification_proof.verify(certificate)
        if max_faults is None:
            max_faults = 0
    runs.extend(identification_files._runs(certificate["profile"], captures, ordered=True))
    return dict(format=FORMAT, baseline=certificate, runs=runs, max_faults=max_faults,
                learn_budget=learn_budget, max_states=max_states)


def _replay(log):
    fields = {"format", "baseline", "runs", "max_faults", "learn_budget", "max_states"}
    if not isinstance(log, dict) or set(log) != fields or log["format"] != FORMAT:
        raise ValueError("invalid change journal")
    report = changes.analyze(log["baseline"], log["runs"], max_faults=log["max_faults"])
    report["journal_sha256"] = _digest(log)
    session = None
    if log["learn_budget"] is not None:
        session = changes.relearn(log["baseline"], report, budget=log["learn_budget"], max_states=log["max_states"])
        current = session.report()
        report["current"] = dict(state=current["state"], max_states=current["max_states"],
                                 journal_sha256=current["journal_sha256"])
    elif log["max_states"] is not None:
        raise ValueError("--max-states requires --learn-budget")
    return report, session


def _artifacts(log, report):
    raw = files._json(log)
    if len(raw) > recordings.MAX_BYTES:
        raise ValueError("journal exceeds the replay size limit")
    yield "journal.json", raw
    yield "report.json", files._json(report)
    yield "review.html", change_review.render(report, log).encode()


def check(folder):
    log = files.read_json(folder / "journal.json")
    report, session = _replay(log)
    report_files.check(folder, _artifacts(log, report))
    if session:
        files.check(folder / "current", session)
    elif (folder / "current").exists():
        raise ValueError("unexpected current study")
    return log, report


def write(log, dest, graph=False):
    report, session = _replay(log)
    with report_files.snapshot(dest) as folder:
        for name, value in _artifacts(log, report):
            (folder / name).write_bytes(value)
        if session:
            files.write(session, folder / "current")
        if graph:
            from . import change_graph
            files.write_graph(folder, change_graph, report, log)
    return report
