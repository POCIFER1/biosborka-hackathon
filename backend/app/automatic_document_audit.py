"""Replay verified extraction at export; never call the model during validation."""
from backend.app.automatic_documents import coverage, replay_document, bind_protocols
from backend.app.synthesis_completeness import audit_source
from backend.app.parsing_types import locator_key


def audit_automatic(source_id, original, config, rows, matches, manifest, payload, compound_ids):
    reports = [row for row in rows if row["kind"] == "document_analysis"]
    location = {"kind": "document_analysis", "source_file_id": source_id, "source_locator": {}}
    if len(reports) != 1:
        return [{**location, "status": "DROPPED", "first_stage": "annotation",
                 "reason": "AUTO_EXTRACTION_REPORT_MISSING"}]
    try:
        facts = replay_document(original, config, reports[0]["raw"])
        objects = coverage(original, facts, config.document_result_tables)
        if objects != reports[0]["raw"]["objects"]:
            raise ValueError("Object dispositions changed")
    except (ValueError, KeyError, IndexError, TypeError):
        return [{**location, "status": "DROPPED", "first_stage": "annotation",
                 "reason": "AUTO_EXTRACTION_REPLAY_MISMATCH"}]
    stages = [fact for fact in facts if fact.kind == "synthesis_stage"]
    entries = audit_source(source_id, original, stages, rows, matches, manifest, payload, compound_ids)
    source_entries = {(entry["kind"], locator_key(entry["source_locator"])): entry for entry in entries
                      if entry["kind"] in {"document_text", "document_image"}}
    protocols = bind_protocols(original, facts, config.document_result_tables)
    expected_protocols = {value["text"] for value in protocols.values()}
    actual_protocols = {row["assay"].get("protocol_description")
                        for values in manifest["observations"].values() for row in values}
    linked_indices = {span["inventory_index"] for protocol in protocols.values()
                      if protocol["text"] in actual_protocols for span in protocol["spans"]}
    reference_indices = {span["inventory_index"] for protocol in protocols.values()
                         if protocol["text"] in actual_protocols for span in protocol["reference_spans"]}
    observations = {row["record_id"]: compound for compound, values in manifest["observations"].items()
                    for row in values}
    table_records = [row for row in rows if row["kind"] == "table_row"]
    for obj in objects:
        entry = source_entries[obj["kind"], locator_key(obj["locator"])]
        if obj["status"] in {"UNRESOLVED", "PARTIAL"}:
            entry.update(status="UNRESOLVED", first_stage="annotation", reason="AUTO_SOURCE_NOT_FULLY_ASSIGNED")
        elif obj["status"] == "TABLE_RESULT":
            loc = obj["locator"]
            settings = [t for t in config.document_result_tables if t.table == loc["table"]]
            if any(loc["row"] <= t.header_rows for t in settings):
                entry.update(status="EXCLUDED", first_stage="patent_draft", reason="RESULT_TABLE_HEADER")
                continue
            value_columns = {j for t in settings for i, j in t.column_pairs
                             if loc["column"] in {i, j, t.compound_column, t.batch_column}}
            records = [row for row in table_records if row["locator"].get("table") == loc["table"]
                       and row["locator"].get("row") == loc["row"]
                       and row["locator"].get("column") in value_columns]
            if not records or len(records) != len(value_columns):
                entry.update(status="DROPPED", first_stage="annotation", reason="AUTO_RESULT_RECORD_MISSING")
            elif any(row["id"] not in observations for row in records):
                entry.update(status="UNRESOLVED", first_stage="matching", reason="AUTO_RESULT_NOT_CONFIRMED")
            elif not any(observations[row["id"]] in compound_ids for row in records):
                entry.update(status="EXCLUDED", first_stage="patent_draft", reason="OUTSIDE_DRAFT_SCOPE")
            elif any(f"activity:{row['id']}" not in payload["fact_map"] for row in records):
                entry.update(status="DROPPED", first_stage="patent_draft", reason="AUTO_ACTIVITY_FACT_MISSING")
            else:
                entry.update(status="EXCLUDED", first_stage="patent_draft", reason="NORMALIZED_RESULT_TABLE")
        elif obj["inventory_index"] in linked_indices:
            entry.update(status="PENDING", first_stage="patent_draft", reason="DOCX_NOT_VALIDATED",
                         block_id="example-assay-protocols")
        elif obj["inventory_index"] in reference_indices:
            entry.update(status="EXCLUDED", first_stage="patent_draft", reason="PROTOCOL_TABLE_REFERENCE")
    if expected_protocols - actual_protocols:
        entries.append({**location, "status": "UNRESOLVED", "first_stage": "snapshot",
                        "reason": "AUTO_PROTOCOL_NOT_LINKED_TO_CONFIRMED_RESULTS"})
    return entries
