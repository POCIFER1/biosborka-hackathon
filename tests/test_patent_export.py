from copy import deepcopy
from io import BytesIO
from uuid import UUID

import pytest
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn

from backend.app.domain import Problem
from backend.app.patent_docx import assemble_docx
from backend.app.patent_export_types import SynthesisExportIssue
from backend.app.patent_final_checks import disclosure_gaps, validate_draft
from backend.app.patent_generation import build_draft
from backend.app.parsing_types import Record
from backend.app.synthesis_completeness import audit_source
from backend.app.synthesis_routes import stage_dependencies
from test_patent_draft import fixture_draft


@pytest.fixture
def baseline():
    return build_draft(**fixture_draft())


@pytest.mark.parametrize(("outputs", "starting", "code"), [
    (["M1", "M2"], [], "SYNTHESIS_ROUTE_CYCLE"),
    (["M1", "M1"], [], "SYNTHESIS_MATERIAL_MULTIPLE_PRODUCERS"),
    (["M1", "M2"], ["M2"], "SYNTHESIS_MATERIAL_ORIGIN_CONFLICT"),
])
def test_synthesis_graph_rejects_conflicting_material_origins(outputs, starting, code):
    stages = {
        str(i): ({"materials": {"inputs": [incoming], "outputs": [outgoing],
                                "starting_materials": starting}},
                 {"record_id": str(i), "source_file_id": "docx", "source_locator": {"paragraph": i}},
                 [])
        for i, (incoming, outgoing) in enumerate(zip(["M2", "M1"], outputs, strict=True), 1)
    }
    with pytest.raises(SynthesisExportIssue) as error:
        stage_dependencies(stages)
    assert error.value.code == code
    assert error.value.source["source_file_id"] == "docx"
    assert "source_locator" in error.value.source


@pytest.mark.parametrize(("broken", "first_stage"), [
    ("inventory", "inventory"), ("match", "matching"),
    ("snapshot", "snapshot"), ("plan", "patent_draft"),
])
def test_synthesis_trace_retains_the_first_boundary_of_loss(broken, first_stage):
    heading = {"locator": {"paragraph": 2}, "text": "Stage: A", "label": "A"}
    scheme = {"locator": {"paragraph": 2, "image": 1}, "sha256": "scheme-hash"}
    stage = {"label": "A", "heading": heading, "fragments": [], "characterization": [],
             "schemes": [scheme]}
    inventory = [Record("document_text", heading["locator"], heading["text"],
                        {"text": heading["text"]}),
                 Record("document_image", scheme["locator"], "", {"sha256": scheme["sha256"]})]
    annotated = Record("synthesis_stage", heading["locator"], heading["text"], stage)
    rows = [{"id": item.kind, "evidence_id": "e-" + item.kind, "kind": item.kind,
             "locator": item.locator, "raw": item.raw, "issues": []}
            for item in [*inventory, annotated]
            if broken != "inventory" or item.kind != "document_image"]
    matches = ({} if broken == "match"
               else {"synthesis_stage": ("CONFIRMED_EXPERT", "SYNTHESIS_OF", "compound")})
    manifest = {"links": [{
        "record_id": "synthesis_stage", "source_file_id": "source",
        "evidence_id": "e-synthesis_stage", "target_id": "compound",
        "synthesis_stage": stage if broken != "snapshot" else {**stage, "schemes": []},
    }]}
    payload = {"sections": [{"name": "EXAMPLES", "blocks": [{
        "id": "example:compound",
        "fact_ids": [] if broken == "plan" else ["synthesis:synthesis_stage"],
    }]}]}
    result = audit_source("source", inventory, [annotated], rows, matches, manifest, payload,
                          {"compound"})
    image, = [entry for entry in result if entry["kind"] == "document_image"]
    assert image["status"] == "DROPPED"
    assert image["first_stage"] == first_stage
    assert image["source_locator"] == {"paragraph": 2, "image": 1}


@pytest.mark.parametrize(("change", "code"), [
    ("section", "SECTIONS_MISMATCH"),
    ("duplicate_number", "NUMBERING_MISMATCH"),
    ("boolean_number", "NUMBERING_MISMATCH"),
    ("claim_cycle", "CLAIMS_MISMATCH"),
    ("claim_missing_parent", "CLAIMS_MISMATCH"),
    ("claim_expansion", "CLAIMS_MISMATCH"),
    ("definition", "BLOCK_CONTENT_MISMATCH"),
    ("unit", "BLOCK_CONTENT_MISMATCH"),
    ("category", "BLOCK_CONTENT_MISMATCH"),
    ("wrong_image", "BLOCK_CONTENT_MISMATCH"),
    ("wrong_example", "BLOCK_CONTENT_MISMATCH"),
    ("evidence", "EVIDENCE_MAP_MISMATCH"),
    ("facts", "FACT_MAP_MISMATCH"),
    ("prose_ref", "INVALID_PROSE_FACT_REFS"),
    ("placeholder", "UNRESOLVED_PLACEHOLDER"),
])
def test_rejects_changes_to_the_approved_model_and_facts(baseline, change, code):
    edited = deepcopy(baseline)
    summary, definition, examples, _ = (section["blocks"] for section in edited["sections"])
    claim = edited["claims"][1]
    match change:
        case "section":
            del edited["sections"][0]
        case "duplicate_number":
            edited["numbering_map"] = dict.fromkeys(edited["numbering_map"], 1)
        case "boolean_number":
            edited["numbering_map"][next(iter(edited["numbering_map"]))] = True
        case "claim_cycle":
            claim["dependency_ids"] = [claim["id"]]
        case "claim_missing_parent":
            claim["dependency_ids"] = ["claim-42"]
        case "claim_expansion":
            claim["text"] = "Any compound"
        case "definition":
            definition[1]["definition"]["permitted_combinations"] = []
        case "unit":
            examples[-1]["rows"][0]["measurement"]["normalized_unit"] = "nM"
        case "category":
            examples[-1]["rows"][0]["category"]["label"] = "B"
        case "wrong_image":
            examples[1]["image_png"] = examples[2]["image_png"]
        case "wrong_example":
            examples[1]["patent_number"] = 9
        case "evidence":
            edited["evidence"].pop(next(iter(edited["evidence"])))
        case "facts":
            edited["fact_map"]["formula"]["evidence_ids"] = []
        case "prose_ref":
            summary[0]["fact_ids"] = ["missing"]
        case "placeholder":
            summary[0]["text"] = "Compounds of {{formula_ref}}."
    assert any(issue["code"] == code and issue["severity"] == "CRITICAL"
               and issue["remediation_stage"] == "patent_draft"
               for issue in validate_draft(edited, baseline))


@pytest.mark.parametrize(("language", "captions"), [
    ("en", ["Formula (I)", "Compound 1", "Compound 2"]),
    ("ru", ["Формула (I)", "Соединение 1", "Соединение 2"]),
])
def test_docx_reopens_with_editable_claims_tables_and_formula_figures(language, captions):
    baseline = build_draft(**fixture_draft(language=language))
    edited = deepcopy(baseline)
    edited["sections"][0]["blocks"][0].update(text="Reviewed wording.", review_status="REVIEW_REQUIRED")
    assert validate_draft(edited, baseline) == []
    doc = Document(BytesIO(assemble_docx(edited, language)))
    assert [p.text for p in doc.paragraphs if p.style.name == "Heading 1"] == [
        "SUMMARY", "DETAILED DESCRIPTION", "EXAMPLES", "CLAIMS",
    ]
    assert [p.text for p in doc.paragraphs if p.style.name == "Caption"] == captions
    assert len(doc.inline_shapes) == 3
    assert len(doc.tables) == 2
    assert doc.tables[0].cell(2, 1).text == "Procedure S"
    row = doc.tables[1].rows[1]
    assert row.cells[0].text == "1"
    assert row.cells[2].text == row.cells[3].text == "<=10 uM"
    assert any(p.text == "Reviewed wording." for p in doc.paragraphs)
    assert any(p.text == "2. " + edited["claims"][1]["text"] for p in doc.paragraphs)
    assert doc.settings.element.find("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
                                     "documentProtection") is None


def test_builder_rejects_placeholder_in_non_prose_content(baseline):
    baseline["sections"][2]["blocks"][1]["records"][0]["steps"] = "[INSERT PROCEDURE]"
    with pytest.raises(Problem, match="Resolve the placeholder") as error:
        assemble_docx(baseline, "en")
    assert error.value.code == "UNRESOLVED_PLACEHOLDER"


def test_international_template_keeps_source_order_and_protocol_text():
    kwargs = fixture_draft()
    kwargs["settings"] = kwargs["settings"].model_copy(update={
        "title": "Heterocyclic compounds", "include_abstract": True,
        "compound_order": [UUID(key) for key in kwargs["approved_ids"]],
    })
    observation = next(iter(kwargs["manifest"]["observations"].values()))[0]
    observation["assay"]["protocol_description"] = "Assay protocol paragraph."
    synthesis = next(iter(kwargs["synthesis_records"].values()))
    synthesis.update(procedure_text="First step.\n\nSecond step.",
                     analytical_text="Reported characterization.", source_reference="Internal source",
                     procedure_scope="PARTIAL")
    draft = build_draft(**kwargs)
    assert list(draft["numbering_map"]) == list(kwargs["approved_ids"])
    assert draft["numbering_order"] == "configured_order"
    assert draft["sections"][-1]["name"] == "ABSTRACT"
    doc = Document(BytesIO(assemble_docx(draft, "en")))
    assert doc.core_properties.title == "Heterocyclic compounds"
    assert any(p.text == "Assay protocol paragraph." for p in doc.paragraphs)
    assert any(p.text == "Reported characterization." for p in doc.paragraphs)
    assert all(p.text != "Internal source" for p in doc.paragraphs)
    assert [p.text for p in doc.paragraphs if p.paragraph_format.page_break_before] == [
        "CLAIMS", "ABSTRACT",
    ]
    assert doc.styles["Normal"].paragraph_format.line_spacing == 1.5
    footer = doc.sections[0].footer.paragraphs[0]
    assert footer.alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert footer._p.xpath("./w:fldSimple")[0].get(qn("w:instr")) == "PAGE"
    assert {"PARTIAL_PREPARATION", "PREPARATION_NOT_DESCRIBED"} == {
        gap["code"] for gap in disclosure_gaps(draft)
    }
