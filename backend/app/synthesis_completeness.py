from collections import Counter, defaultdict
from uuid import UUID

from sqlalchemy import select

from backend.app.context_review import latest_version
from backend.app.db import Evidence, ExtractedRecord, Job, MatchDecision, MatchReview, SourceFile
from backend.app.parse_documents import parse_document
from backend.app.parse_synthesis import annotated_stages, synthesis_stages
from backend.app.parsing_types import ParseSettings, locator_key
from backend.app.patent_final_checks import critical

SOURCE_KINDS = {"document_text", "document_image"}
CONFIRMED = {"CONFIRMED_ALGORITHMIC", "CONFIRMED_EXPERT"}
REMEDIATION = {
    "inventory": "Rebuild the source inventory from the pinned DOCX.",
    "annotation": "Recheck the stage assignments against the source.",
    "matching": "Restore the matching decision for the stage.",
    "snapshot": "Rebuild the snapshot from the confirmed matching decisions.",
    "patent_draft": "Regenerate the compound example from the confirmed stages.",
}


def completeness_inputs(db, revision):
    manifest = revision.manifest
    parse = db.get(Job, UUID(manifest["parse_run_id"]))
    settings = ParseSettings.model_validate(parse.config["settings"])
    source_versions = {UUID(item["id"]): item for item in manifest["source_versions"]}
    files = {}
    for source in db.scalars(select(SourceFile).where(
        SourceFile.project_id == revision.project_id, SourceFile.id.in_(source_versions),
    )):
        config = settings.files.get(source.original_name, settings.defaults)
        if not source.original_name.lower().endswith((".docx", ".pdf", ".txt")):
            continue
        if config.synthesis is not None or config.synthesis_annotation is not None or config.auto_extract:
            version = {**source_versions[source.id],
                       "document_suffix": ".pdf" if source.original_name.lower().endswith(".pdf")
                       else ".txt" if source.original_name.lower().endswith(".txt") else ".docx"}
            files[source.id] = (version, config)
    if not files:
        return []

    rows_by_file = defaultdict(list)
    matches_by_file = defaultdict(dict)
    rows = db.execute(select(ExtractedRecord, Evidence.locator, MatchDecision, MatchReview).join(
        Evidence, Evidence.id == ExtractedRecord.evidence_id,
    ).outerjoin(
        MatchDecision, (MatchDecision.record_id == ExtractedRecord.id)
        & (MatchDecision.run_id == revision.match_run_id)
        & (MatchDecision.project_id == revision.project_id),
    ).outerjoin(
        MatchReview, (MatchReview.decision_id == MatchDecision.id)
        & (MatchReview.version == latest_version()),
    ).where(
        ExtractedRecord.project_id == revision.project_id,
        ExtractedRecord.run_id == parse.id, ExtractedRecord.source_file_id.in_(files),
        ExtractedRecord.record_type.in_(SOURCE_KINDS | {"synthesis_stage", "diagnostic", "document_analysis", "table_row"}),
    ).order_by(ExtractedRecord.ordinal))
    for record, locator, decision, review in rows:
        identifier = str(record.id)
        rows_by_file[record.source_file_id].append({
            "id": identifier, "evidence_id": str(record.evidence_id), "kind": record.record_type,
            "locator": locator, "raw": record.raw_payload, "issues": record.issues,
        })
        if effective := review or decision:
            matches_by_file[record.source_file_id][identifier] = (
                effective.status, effective.relation, str(effective.target_id),
            )
    return [(version, config, rows_by_file[file_id], matches_by_file[file_id])
            for file_id, (version, config) in files.items()]


def tagged_stage(stage: dict):
    for item in ("compound_heading", "route_heading", "heading"):
        if source := stage.get(item):
            yield source, item
    for section in ("fragments", "characterization", "schemes"):
        for source in stage[section]:
            yield source, section


def audit_source(source_id, original, annotations, rows, matches, manifest, payload, compound_ids):
    rows_by_locator = defaultdict(list)
    reasons = defaultdict(set)
    associations = defaultdict(list)
    links = defaultdict(list)
    for row in rows:
        key = locator_key(row["locator"])
        if row["kind"] == "diagnostic":
            reasons[key].update(row["issues"])
        else:
            rows_by_locator[(row["kind"], key)].append(row)
    for link in manifest["links"]:
        links[link["record_id"]].append(link)
    examples = defaultdict(list)
    for section in payload["sections"]:
        if section["name"] == "EXAMPLES":
            for block in section["blocks"]:
                for fact in block["fact_ids"]:
                    examples[fact].append(block["id"])

    entries = []
    for annotated in annotations:
        key = locator_key(annotated.locator)
        if annotated.kind == "diagnostic":
            reasons[key].update(annotated.issues)
            continue
        parsed = rows_by_locator[("synthesis_stage", key)]
        if annotated.raw.get("stage_id"):
            parsed = [row for row in parsed if row["raw"].get("stage_id") == annotated.raw["stage_id"]]
        entry = {"kind": "stage", "source_file_id": source_id, "source_locator": annotated.locator,
                 "stage_label": annotated.raw["label"]}
        if len(parsed) != 1 or parsed[0]["raw"] != annotated.raw:
            entry.update(status="DROPPED", first_stage="annotation",
                         reason="STAGE_ANNOTATION_MISMATCH")
        else:
            record, = parsed
            identifier = record["id"]
            entry.update(record_id=identifier, evidence_id=record["evidence_id"])
            matched = matches.get(identifier)
            if matched is None:
                entry.update(status="DROPPED", first_stage="matching", reason="STAGE_DECISION_MISSING")
            elif matched[0] == "REJECTED":
                entry.update(status="EXCLUDED", first_stage="matching", reason="REJECTED")
            elif matched[0] not in CONFIRMED:
                entry.update(status="UNRESOLVED", first_stage="matching", reason=matched[0])
            elif (matched[1] != "SYNTHESIS_OF" or len(links[identifier]) != 1
                  or links[identifier][0].get("target_id") != matched[2]
                  or links[identifier][0].get("source_file_id") != source_id
                  or links[identifier][0].get("evidence_id") != record["evidence_id"]
                  or links[identifier][0].get("synthesis_stage") != annotated.raw):
                entry.update(status="DROPPED", first_stage="snapshot", reason="CONFIRMED_STAGE_MISMATCH")
            elif matched[2] not in compound_ids:
                entry.update(status="EXCLUDED", first_stage="patent_draft", reason="OUTSIDE_DRAFT_SCOPE")
            elif examples[f"synthesis:{identifier}"] != [f"example:{matched[2]}"]:
                entry.update(status="DROPPED", first_stage="patent_draft", reason="STAGE_BLOCK_MISSING")
            else:
                entry.update(status="PENDING", reason="DOCX_NOT_VALIDATED",
                             block_id=f"example:{matched[2]}")
        entries.append(entry)
        for item, use in tagged_stage(annotated.raw):
            associations[locator_key(item["locator"])].append((entry, use))

    for record in original:
        if record.kind not in SOURCE_KINDS:
            if record.kind == "diagnostic" and "image" in record.locator:
                entries.append({"kind": "document_image", "source_file_id": source_id,
                                "source_locator": record.locator, "status": "UNRESOLVED",
                                "first_stage": "inventory", "reason": record.issues[0]})
            continue
        key = locator_key(record.locator)
        parsed = rows_by_locator[record.kind, key]
        entry = {"kind": record.kind, "source_file_id": source_id, "source_locator": record.locator}
        if len(parsed) != 1 or parsed[0]["raw"] != record.raw:
            entry.update(status="DROPPED", first_stage="inventory", reason="SOURCE_INVENTORY_MISMATCH")
        else:
            entry["evidence_id"] = parsed[0]["evidence_id"]
            uses = associations[key]
            content_uses = [(stage, use) for stage, use in uses
                            if use not in {"compound_heading", "route_heading"}]
            if content_uses:
                stage, _ = content_uses[0]
                entry.update({field: stage[field] for field in (
                    "status", "first_stage", "reason", "block_id", "record_id", "stage_label",
                ) if field in stage})
            elif uses:
                entry.update(status="EXCLUDED", first_stage="patent_draft", reason="CONTEXT_HEADING")
            else:
                codes = sorted(reasons[key])
                entry.update(status="UNRESOLVED", first_stage="annotation",
                             reason=codes[0] if codes else "SOURCE_OCCURRENCE_NOT_ASSIGNED")
        entries.append(entry)
    return entries


def audit_synthesis(inputs, manifest, payload, compound_ids, storage, checkpoint):
    entries = []
    for source, config, rows, matches in inputs:
        checkpoint()
        blob = storage.read(source["storage_key"], source["sha256"], source["size"])
        original = list(parse_document(blob, source.get("document_suffix", ".docx"), False, None))
        if config.auto_extract:
            from backend.app.automatic_document_audit import audit_automatic
            entries.extend(audit_automatic(source["id"], original, config, rows, matches,
                                           manifest, payload, compound_ids))
            continue
        annotation = config.synthesis_annotation
        annotations = (annotated_stages(original, annotation, source["sha256"]) if annotation
                       else synthesis_stages(original, config.synthesis))
        entries.extend(audit_source(source["id"], original, annotations, rows, matches,
                                    manifest, payload, compound_ids))
    return entries


def completeness_issues(entries):
    return [critical("SYNTHESIS_COMPLETENESS_LOSS", entry["first_stage"],
                     REMEDIATION[entry["first_stage"]], **entry)
            for entry in entries if entry["status"] in {"DROPPED", "UNRESOLVED"}]


def completeness_report(entries):
    return {"entries": entries, "counts": dict(Counter(item["status"] for item in entries))}
