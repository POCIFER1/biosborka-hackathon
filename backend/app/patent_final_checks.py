import re

from pydantic import ValidationError

from backend.app.intake import digest
from backend.app.patent_types import ProseEdit

PLACEHOLDER = re.compile(
    r"\{\{|\$\{|\{[\w .-]+\}|<<[^<>]+>>|\[(?:TODO|TBD|INSERT[^\]]*)\]",
    re.IGNORECASE,
)


def critical(code: str, stage: str, remediation: str, **location) -> dict:
    return {"code": code, "severity": "CRITICAL", "remediation_stage": stage,
            "remediation": remediation, **location}


def permitted_prose(actual: dict, expected: dict) -> bool:
    mutable = {"text", "fact_ids", "review_status"}
    if ({key: value for key, value in actual.items() if key not in mutable}
            != {key: value for key, value in expected.items() if key not in mutable}):
        return False
    try:
        edit = ProseEdit(text=actual.get("text"), fact_ids=actual.get("fact_ids"))
    except ValidationError:
        return False
    return (edit.text == actual["text"]
            and len(set(edit.fact_ids)) == len(edit.fact_ids)
            and set(edit.fact_ids) <= set(expected["allowed_fact_ids"])
            and actual.get("review_status") in (None, "REVIEW_REQUIRED"))


def validate_draft(payload: dict, expected: dict) -> list[dict]:
    """Compare with a trusted rebuild from the approved inputs, allowing prose edits only."""
    issues = []
    if payload.get("document_title") != expected.get("document_title"):
        issues.append(critical("TITLE_MISMATCH", "patent_draft", "Regenerate the document title."))
    if payload.get("drafting_references") != expected.get("drafting_references"):
        issues.append(critical("DRAFTING_REFERENCES_MISMATCH", "patent_draft",
                               "Regenerate the references from their verified context runs."))
    for field, code in (
        ("numbering_order", "NUMBERING_MISMATCH"),
        ("numbering_map", "NUMBERING_MISMATCH"),
        ("fact_map", "FACT_MAP_MISMATCH"),
        ("evidence", "EVIDENCE_MAP_MISMATCH"),
        ("claims", "CLAIMS_MISMATCH"),
    ):
        if digest({"value": payload.get(field)}) != digest({"value": expected[field]}):
            issues.append(critical(code, "patent_draft",
                                   "Regenerate the draft from its approved revision.", field=field))

    sections = payload.get("sections")
    if not isinstance(sections, list) or len(sections) != len(expected["sections"]):
        return [*issues, critical("SECTIONS_MISMATCH", "patent_draft",
                                 "Regenerate the required sections.")]
    for actual, baseline in zip(sections, expected["sections"], strict=True):
        name = baseline["name"]
        if (not isinstance(actual, dict) or actual.get("name") != name
                or not isinstance(actual.get("blocks"), list)
                or len(actual["blocks"]) != len(baseline["blocks"])):
            issues.append(critical("SECTIONS_MISMATCH", "patent_draft",
                                   "Regenerate the required sections.", section=name))
            continue
        for block, reference in zip(actual["blocks"], baseline["blocks"], strict=True):
            location = {"section": name, "block_id": reference["id"]}
            if reference.get("editable"):
                if not isinstance(block, dict) or not permitted_prose(block, reference):
                    issues.append(critical("INVALID_PROSE_FACT_REFS", "patent_draft",
                                           "Use the fact references allowed for the block.", **location))
                elif PLACEHOLDER.search(block["text"]):
                    issues.append(critical("UNRESOLVED_PLACEHOLDER", "patent_draft",
                                           "Resolve the placeholder in the prose block.", **location))
            elif digest([block]) != digest([reference]):
                issues.append(critical("BLOCK_CONTENT_MISMATCH", "patent_draft",
                                       "Regenerate the block from approved facts.", **location))
    return issues


def disclosure_gaps(payload: dict) -> list[dict]:
    """Identify evidence gaps that require review before treating a draft as filing material."""
    sections = {section["name"]: section["blocks"] for section in payload["sections"]}
    gaps = []
    if not payload.get("document_title"):
        gaps.append({"code": "MISSING_INVENTION_TITLE", "remediation": "Provide the invention title."})
    if not sections.get("ABSTRACT"):
        gaps.append({"code": "MISSING_ABSTRACT", "remediation": "Generate and review the abstract."})
    for block in sections["EXAMPLES"]:
        if block["kind"] != "compound":
            continue
        records = block["records"]
        location = {"compound_id": block["compound_id"], "patent_number": block["patent_number"]}
        if not any(record.get("procedure_text") or record.get("steps") for record in records):
            gaps.append({**location, "code": "PREPARATION_NOT_DESCRIBED",
                         "remediation": "Provide a supported route or document how the disclosed "
                                        "methods apply to this compound."})
        for fact_id, record in zip(block["fact_ids"][1:], records, strict=True):
            if record.get("procedure_scope") == "PARTIAL":
                gaps.append({**location, "code": "PARTIAL_PREPARATION", "fact_id": fact_id,
                             "remediation": "Review the linked source and supply the omitted "
                                            "preparation steps or an explicit source cross-reference."})
    return gaps
