import re
from collections import Counter, defaultdict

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
    # Only inspect typed claims after the integrity comparison to avoid treating arbitrary
    # edited JSON as a trusted AST. The reference tree is rebuilt from approved inputs.
    if payload.get("claims") == expected.get("claims") and payload.get("fact_map") == expected.get("fact_map"):
        from backend.app.claim_tree import claim_tree_issues
        issues.extend(critical(item["code"], "patent_draft", "Repair the claim tree.", details=item)
                      for item in claim_tree_issues(payload))
    if payload.get("formula_relations") != expected.get("formula_relations"):
        issues.append(critical("FORMULA_RELATIONS_MISMATCH", "patent_draft",
                               "Rebuild the claims and formula relations."))
    if "disclosure_plan" in payload or "disclosure_plan" in expected:
        from backend.app.draft_checkpoints import disclosure_plan
        if payload.get("disclosure_plan") != disclosure_plan(expected):
            issues.append(critical("DISCLOSURE_PLAN_MISMATCH", "patent_draft",
                                   "Rebuild the disclosure plan from approved inputs."))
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


def document_objects(expected: dict, payload: dict) -> list[dict]:
    kinds = {"approved_markush": "formula", "structure": "compound",
             "assay_result": "activity_table"}
    required = {
        key: (kind, fact["evidence_ids"])
        for key, fact in expected["fact_map"].items()
        if (kind := kinds.get(fact["kind"])) is not None
    }
    required.update({claim["id"]: ("claim", [
        ref for fact in claim["fact_ids"] for ref in expected["fact_map"][fact]["evidence_ids"]
    ]) for claim in expected["claims"]})
    locations = defaultdict(list)
    sections = payload.get("sections")
    for section in sections if isinstance(sections, list) else []:
        if not isinstance(section, dict) or not isinstance(section.get("blocks"), list):
            continue
        for block in section["blocks"]:
            if not isinstance(block, dict):
                continue
            facts = block.get("fact_ids")
            fact_ids = facts if isinstance(facts, list) else []
            match block.get("kind"):
                case "claim":
                    keys = [block.get("claim_id")]
                case "compound":
                    keys = fact_ids[:1]
                case "activity_table":
                    rows = block.get("rows")
                    keys = [row.get("fact_id") for row in (rows if isinstance(rows, list) else [])
                            if isinstance(row, dict)]
                case "formula":
                    keys = fact_ids
                case _:
                    continue
            for key in keys:
                if isinstance(key, str) and key in required and block["kind"] == required[key][0]:
                    locations[key].append({"section": section.get("name"), "block_id": block.get("id")})
    result = []
    for key, (kind, evidence_ids) in required.items():
        found = locations[key]
        status = "READY_FOR_DOCX" if len(found) == 1 else ("DUPLICATED" if found else "DROPPED")
        result.append({"object_id": key, "kind": kind, "locations": found, "status": status,
                       "evidence_ids": sorted(set(evidence_ids)),
                       **({"first_stage": "patent_draft"} if status != "READY_FOR_DOCX" else {})})
    return result


def document_object_report(objects: list[dict]) -> dict:
    return {"entries": objects, "counts": dict(Counter(item["status"] for item in objects))}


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
            if record.get("translation_status") in {"PARTIAL_REVIEW_REQUIRED", "REVIEW_REQUIRED"}:
                gaps.append({**location, "code": "SYNTHESIS_TRANSLATION_REVIEW_REQUIRED",
                             "fact_id": fact_id,
                             "remediation": "Verify the translated passages against the preserved "
                                            "originals and translate remaining source passages."})
            if record.get("procedure_scope") == "PARTIAL":
                gaps.append({**location, "code": "PARTIAL_PREPARATION", "fact_id": fact_id,
                             "remediation": "Review the linked source and supply the omitted "
                                            "preparation steps or an explicit source cross-reference."})
    declaration = re.compile(
        r"не\s+(?:зафиксирован|отражен|запис|сохран|значится|соответств)|"
        r"не\s+сохрани|обрывается|ошибоч|скорее всего|потеряна", re.I)
    for key, fact in payload["fact_map"].items():
        texts = []
        if fact["kind"] == "synthesis":
            texts.extend(value for value in fact.get("fields", {}).values() if isinstance(value, str))
        if fact["kind"] == "assay_result":
            texts.append(fact["observation"]["assay"].get("protocol_description") or "")
        if any(declaration.search(value) for value in texts):
            gaps.append({"code": "SOURCE_DECLARED_GAP_OR_CONFLICT", "fact_id": key,
                         "remediation": "Review the source-declared omission or conflict; "
                                        "do not infer a replacement experimental value."})
    return gaps
