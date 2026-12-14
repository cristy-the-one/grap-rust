"""Resolve COM signal paths inside each ECUC configuration variant separately."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

from grap_mcp.readers.arxml import read_arxml

from .bundle import Artifact
from .verification import step


def _kind(item):
    return next((link.target_id.rsplit("/", 1)[-1] for link in item.links
                 if link.role == "DEFINITION-REF"), "Container")


def _params(item):
    return {key[6:]: value for key, value in item.attributes.items() if key.startswith("param.")}


def _variant(graph, file, signal):
    with TemporaryDirectory() as folder:
        # Fixed filename. No ZIP paths are used for writes.
        path = Path(folder) / "variant.arxml"
        path.write_bytes(file.data)
        items, report = read_arxml([path], source_id=file.path)
    if report["path_conflicts"] or report["split_elements"]:
        raise ValueError(f"ambiguous configuration paths in {file.path}")
    containers = {i.item_id: i for i in items if i.kind_hint == "config_container"}
    nodes = {key: graph.add_node(key, _kind(i)) for key, i in containers.items()}
    by_id = {nodes[key]: i for key, i in containers.items()}
    for key, item in containers.items():
        for link in item.links:
            if link.target_id in nodes:
                role = link.role or link.type
                graph.add_edge(nodes[key], nodes[link.target_id], 1.0, {"role": role})

    for key, item in containers.items():
        label = _kind(item)
        if label not in {"ComSignal", "ComSignalGroup"} or signal not in (key, item.attributes["short_name"]):
            continue
        def trace(*steps):
            return graph.trace_paths(nodes[key], steps)["paths"]

        ref = "ComIPduSignalRef" if label == "ComSignal" else "ComIPduSignalGroupRef"
        pdu = step(ref, "ComIPdu", incoming=True)
        groups = trace(pdu, step("ComIPduGroupRef", "ComIPduGroup"))
        owners = []
        for (edge,) in trace(pdu):
            owner = by_id[edge["from"]]
            owners.append(dict(id=owner.item_id, direction=_params(owner).get("ComIPduDirection"),
                               groups=sorted(by_id[group["to"]].item_id for head, group in groups
                                             if head["from"] == edge["from"])))
        owners.sort(key=lambda owner: owner["id"])
        bases = trace(step("part_of", "ComConfig"),
                      step("part_of", "ComTimeBase", incoming=True))
        time_bases = [by_id[base["from"]] for _, base in bases]
        time_bases.sort(key=lambda b: b.item_id)
        params = _params(item)
        yield dict(source=file.cite(container=key), release=item.release, parameters=params,
                   absent=[p for p in ("ComFirstTimeout", "ComTimeout", "ComTimeoutNotification",
                                       "ComUpdateBitPosition", "ComRxDataTimeoutAction") if p not in params],
                   ipdus=owners, role=ref,
                   time_bases=[dict(id=b.item_id, parameters=_params(b)) for b in time_bases])


def trace_signal(graph, files: list[Artifact], signal: str, variant: str | None = None):
    if len({(a.project, a.revision) for a in files}) != 1:
        raise ValueError("COM tracing requires exactly one project and revision")
    configs = [a for a in files if a.kind == "ecuc_config_arxml"
               and (variant is None or a.path == variant)]
    if not configs:
        raise ValueError(f"no ECUC variant matching {variant!r}")
    matches = [match for config in configs for match in _variant(graph, config, signal)]
    return dict(project=files[0].project, revision=files[0].revision,
                signal=signal, configs_checked=len(configs), matches=matches,
                evidence="configuration_only" if matches else "no_matching_signal")
