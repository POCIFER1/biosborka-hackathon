from collections.abc import Iterator

from backend.app.parsing_types import (
    Record, SynthesisAnnotation, SynthesisSettings, diagnostic, identifier, locator_key,
)


def annotated_stages(
    records: list[Record], annotation: SynthesisAnnotation, source_sha256: str,
) -> Iterator[Record]:
    if annotation.source_sha256 != source_sha256:
        yield diagnostic("SYNTHESIS_ANNOTATION_SOURCE_CHANGED", {})
        return

    inventory = {
        locator_key(record.locator): (ordinal, record)
        for ordinal, record in enumerate(records, 1)
        if record.kind in {"document_text", "document_image"}
    }
    assigned = set()
    stages = []
    invalid = False
    for stage in annotation.stages:
        groups = {}
        for name, locators in (("procedure", stage.procedure),
                               ("characterization", stage.characterization),
                               ("schemes", stage.schemes)):
            expected = "document_image" if name == "schemes" else "document_text"
            selected = []
            for reference in locators:
                locator = reference.model_dump(exclude_none=True)
                key = locator_key(locator)
                found = inventory.get(key)
                if found is None or found[1].kind != expected:
                    yield diagnostic("SYNTHESIS_ANNOTATION_LOCATOR_UNAVAILABLE", locator)
                    invalid = True
                    continue
                assigned.add(key)
                selected.append(found)
            groups[name] = sorted(selected, key=lambda item: item[0])
        stages.append((stage, groups))
    if invalid:
        return

    for stage, groups in stages:
        source_order, anchor = groups["procedure"][0]
        fragments = [{"locator": item.locator, "text": item.excerpt}
                     for _, item in groups["procedure"]]
        characterization = [{"locator": item.locator, "text": item.excerpt}
                             for _, item in groups["characterization"]]
        schemes = [{"locator": item.locator, **item.raw} for _, item in groups["schemes"]]
        procedure_text = "\n\n".join(item["text"] for item in fragments)
        raw = {
            "label": stage.label, "stage_id": stage.stage_id, "route_label": stage.route_label,
            "heading": {**fragments[0], "label": stage.label}, "source_order": source_order,
            "fragments": fragments, "characterization": characterization, "schemes": schemes,
            "annotation": {"source_sha256": source_sha256, "reviewer_id": annotation.reviewer_id,
                           "rationale": annotation.rationale},
        }
        if stage.inputs or stage.outputs:
            raw["materials"] = {"inputs": stage.inputs, "outputs": stage.outputs,
                                "starting_materials": annotation.starting_materials}
        fields = {
            "procedure_text": procedure_text,
            "analytical_text": "\n\n".join(item["text"] for item in characterization) or None,
        }
        yield Record("synthesis_stage", anchor.locator, procedure_text, raw, {
            "identifier": identifier(stage.compound_id, annotation.compound_namespace),
            "fields": fields,
        })

    for key, (_, record) in inventory.items():
        if key not in assigned:
            code = ("SYNTHESIS_TEXT_NOT_ANNOTATED" if record.kind == "document_text"
                    else "SYNTHESIS_SCHEME_UNRESOLVED")
            yield diagnostic(code, record.locator, record.excerpt)


def synthesis_stages(records: list[Record], settings: SynthesisSettings) -> Iterator[Record]:
    markers = {
        "compound": settings.compound_prefix,
        "route": settings.route_prefix,
        "stage": settings.stage_prefix,
        "characterization": settings.characterization_prefix,
        "scheme": settings.scheme_prefix,
    }
    compound = route = header = None
    fragments, characterization, schemes = [], [], []
    scheme_paragraphs = set()
    found_stage = False

    def stage_record():
        assert header is not None
        stage = {
            "label": header["label"], "heading": header,
            "compound_heading": compound, "route_heading": route,
            "fragments": fragments, "characterization": characterization, "schemes": schemes,
        }
        fields = {
            "procedure_text": "\n\n".join([header["text"], *(item["text"] for item in fragments)]),
            "analytical_text": "\n\n".join(item["text"] for item in characterization) or None,
        }
        identity = identifier(compound["label"], settings.compound_namespace) if compound else None
        issues = (
            (() if identity else ("SYNTHESIS_COMPOUND_UNRESOLVED",))
            + (() if header["label"] else ("SYNTHESIS_EMPTY_HEADING",))
        )
        return Record("synthesis_stage", header["locator"], fields["procedure_text"],
                      stage, {"identifier": identity, "fields": fields}, issues)

    for record in records:
        if record.kind == "document_image":
            paragraph = record.locator.get("paragraph")
            if header is not None and paragraph in scheme_paragraphs:
                schemes.append({"locator": record.locator, **record.raw})
            else:
                yield diagnostic("SYNTHESIS_SCHEME_UNRESOLVED", record.locator)
            continue
        if record.kind != "document_text":
            continue

        locator, text = record.locator, record.excerpt
        paragraph = locator.get("paragraph")
        line = text.lstrip()
        match = next(((kind, line[len(prefix):].strip()) for kind, prefix in markers.items()
                      if prefix and paragraph is not None and line.startswith(prefix)), None)
        item = {"locator": locator, "text": text}
        if match and match[0] in {"compound", "route", "stage"}:
            if header is not None:
                yield stage_record()
            header = None
            fragments, characterization, schemes = [], [], []
            scheme_paragraphs.clear()
            kind, label = match
            if not label:
                yield diagnostic("SYNTHESIS_EMPTY_HEADING", locator, text)
            heading = {**item, "label": label}
            if kind == "compound":
                compound, route = heading, None
            elif kind == "route":
                route = heading
            else:
                header = heading
                scheme_paragraphs.add(paragraph)
                found_stage = True
        elif header is None:
            if compound is not None or match is not None:
                yield diagnostic("SYNTHESIS_TEXT_OUTSIDE_STAGE", locator, text)
        elif match and match[0] == "characterization":
            characterization.append(item)
        else:
            fragments.append(item)
            if match and match[0] == "scheme":
                scheme_paragraphs.add(paragraph)

    if header is not None:
        yield stage_record()
    if not found_stage and any(record.kind == "document_text" for record in records):
        yield diagnostic("SYNTHESIS_STAGE_MARKER_NOT_FOUND", {})
