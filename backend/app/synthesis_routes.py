from collections import defaultdict
from graphlib import CycleError, TopologicalSorter

from backend.app.patent_export_types import SynthesisExportIssue


def stage_dependencies(stages: dict) -> dict[str, list[tuple[str, str]]]:
    """Resolve only explicit material identifiers in the same pinned source document."""
    inputs = {}
    outputs = {}
    by_record = {}
    starting = defaultdict(set)
    for stage, origin, _ in stages.values():
        if not (materials := stage.get("materials")):
            continue
        source = origin["source_file_id"]
        record = origin["record_id"]
        by_record[record] = origin
        inputs[record] = materials["inputs"]
        starting[source].update(materials["starting_materials"])
        for material in materials["outputs"]:
            key = (source, material)
            if key in outputs:
                raise SynthesisExportIssue(
                    "SYNTHESIS_MATERIAL_MULTIPLE_PRODUCERS",
                    "Use a distinct material identifier for each produced batch.",
                    {**origin, "material_id": material, "other_record_id": outputs[key]},
                )
            outputs[key] = record

    for (source, material), record in outputs.items():
        if material in starting[source]:
            raise SynthesisExportIssue(
                "SYNTHESIS_MATERIAL_ORIGIN_CONFLICT",
                "Give the starting material and the produced material distinct identifiers.",
                {**by_record[record], "material_id": material},
            )

    edges = defaultdict(list)
    graph = TopologicalSorter()
    for record, materials in inputs.items():
        origin = by_record[record]
        source = origin["source_file_id"]
        graph.add(record)
        for material in materials:
            producer = outputs.get((source, material))
            if producer:
                edges[record].append((material, producer))
                graph.add(record, producer)
            elif material not in starting[source]:
                raise SynthesisExportIssue(
                    "SYNTHESIS_INTERMEDIATE_UNRESOLVED",
                    "Include the confirmed stage that supplies this material, or verify its origin.",
                    {**origin, "material_id": material},
                )
    try:
        graph.prepare()
    except CycleError as exc:
        cycle = exc.args[1]
        raise SynthesisExportIssue(
            "SYNTHESIS_ROUTE_CYCLE", "Resolve the cycle between confirmed synthesis stages.",
            {**by_record[cycle[0]], "cycle_record_ids": cycle},
        ) from exc
    return dict(edges)
