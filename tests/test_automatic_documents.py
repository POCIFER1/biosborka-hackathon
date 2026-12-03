from base64 import b64decode
from copy import deepcopy
from io import BytesIO
import json

from docx import Document
import pytest

from backend.app.automatic_documents import PROMPT_VERSION, chunks, replay_document
from backend.app.parse_documents import parse_document
from backend.app.parsing import parse_original
from backend.app.parsing_types import FileSettings

FIRST = "At 20 C, SM-1 was treated with 10 mg reagent to give INT-1."
SECOND = "Then INT-1 was converted into LAB-1 in 80% yield."
ROUTE = "Route route-1 starts from material SM-1."
ANALYTICAL = "LC-MS: [M+H]+ 123."
PROTOCOL = "IC50 assay protocol. Cells were incubated for 2 h."
TABLE_REF = "Results are shown in Table 1."
IMAGE = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8"
                  "/x8AAwMCAO+aJ1kAAAAASUVORK5CYII=")


def synthesis_document(*, explicit=False):
    doc = Document()
    doc.add_paragraph("Compound LAB-1")
    doc.add_paragraph(ROUTE)
    for index, text in enumerate([FIRST, SECOND], 1):
        if explicit:
            doc.add_paragraph(f"Stage {index}")
        doc.add_paragraph(text).add_run().add_picture(BytesIO(IMAGE))
    doc.add_paragraph(ANALYTICAL)
    stream = BytesIO()
    doc.save(stream)
    return stream.getvalue()


def biology_document():
    doc = Document()
    doc.add_paragraph(PROTOCOL)
    doc.add_paragraph(TABLE_REF)
    table = doc.add_table(rows=3, cols=2)
    for cells, row in zip(table.rows, [("Compound", "IC50 (nM)"), ("LAB-1", "12"), ("LAB-2", "24")]):
        for cell, text in zip(cells.cells, row):
            cell.text = text
    stream = BytesIO()
    doc.save(stream)
    return stream.getvalue()


class FakeDocumentExtractor:
    version = "fake:automatic-document-test"

    def __init__(self):
        self.calls = 0

    def extract(self, *, text, schema, prompt_version):
        assert prompt_version == PROMPT_VERSION
        self.calls += 1

        def field(value, quote):
            return {"value": value, "quote": quote, "start": text.index(quote)}

        if PROTOCOL in text:
            facts = [{"kind": "assay", "fields": {
                "endpoint": field("IC50", PROTOCOL), "protocol_description": field(PROTOCOL, PROTOCOL),
                "table_reference": field("Table 1", TABLE_REF),
            }}]
        else:
            common = {"compound_id": field("LAB-1", "Compound LAB-1"),
                      "route_id": field("route-1", ROUTE)}
            facts = [{"kind": "synthesis", "fields": {**common,
                "procedure_text": field(FIRST, FIRST), "input_material_id": field("SM-1", FIRST),
                "output_material_id": field("INT-1", FIRST), "starting_material_id": field("SM-1", ROUTE)}},
                {"kind": "synthesis", "fields": {**common,
                 "procedure_text": field(SECOND, SECOND), "input_material_id": field("INT-1", SECOND),
                 "output_material_id": field("LAB-1", SECOND)}},
                {"kind": "characterization", "fields": {
                    "compound_id": common["compound_id"], "analytical_text": field(ANALYTICAL, ANALYTICAL)}}]
        return json.dumps({"facts": facts})


def auto_config(**extra):
    return FileSettings(auto_extract=True, auto_compound_namespace="automatic-compound-ids", **extra)


def test_automatic_stages_reuse_quotes_graph_and_inline_source_images():
    blob = synthesis_document()
    model = FakeDocumentExtractor()
    records = list(parse_original(blob, "arbitrary.docx", auto_config(), model))
    stages = [r for r in records if r.kind == "synthesis_stage"]
    assert len(stages) == 2 and model.calls == 1
    assert all(r.issues == ("AUTO_FACT_REQUIRES_REVIEW",) for r in stages)
    assert [r.normalized["fields"]["procedure_text"] for r in stages] == [FIRST, SECOND]
    assert stages[1].normalized["fields"]["analytical_text"] == ANALYTICAL
    assert all(len(r.raw["schemes"]) == 1 for r in stages)
    assert stages[0].raw["materials"]["outputs"] == stages[1].raw["materials"]["inputs"]
    report = next(r.raw for r in records if r.kind == "document_analysis")
    assert not any(obj["status"] in {"UNRESOLVED", "PARTIAL"} for obj in report["objects"])
    inventory = list(parse_document(blob, ".docx", False, None))
    replay = [r for r in replay_document(inventory, auto_config(), report) if r.kind == "synthesis_stage"]
    assert [r.raw for r in replay] == [r.raw for r in stages]
    tampered = deepcopy(report)
    tampered["responses"][0]["pieces"][0]["text"] = "Forged context"
    with pytest.raises(ValueError, match="differs"):
        replay_document(inventory, auto_config(), tampered)


def test_protocol_and_result_table_are_parsed_together_without_paragraph_configuration():
    config = auto_config(document_result_tables=[{"table": 1, "column_pairs": [[1, 2]],
        "namespace": "automatic-compound-ids", "unit": "nM", "assay": {"endpoint": "IC50"}}])
    records = list(parse_original(biology_document(), "mixed.docx", config, FakeDocumentExtractor()))
    results = [r for r in records if r.kind == "table_row"]
    assert len(results) == 2
    assert all(r.normalized["fields"]["protocol_description"] == PROTOCOL for r in results)
    assert all(r.raw["protocol_evidence"]["spans"] for r in results)
    assert [r.normalized["measurement"]["normalized_value"] for r in results] == ["12", "24"]


def test_missing_model_preserves_inventory_and_measurements_with_explicit_status():
    config = auto_config(document_result_tables=[{"table": 1, "column_pairs": [[1, 2]],
        "namespace": "x", "unit": "nM", "assay": {"endpoint": "IC50"}}])
    records = list(parse_original(biology_document(), "mixed.docx", config))
    assert len([r for r in records if r.kind == "table_row"]) == 2
    report = next(r.raw for r in records if r.kind == "document_analysis")
    assert report["status"] == "NEEDS_REVIEW"
    assert any(r.kind == "diagnostic" and "AUTO_EXTRACTOR_UNAVAILABLE" in r.issues for r in records)


def test_invented_values_are_retried_then_rejected_not_rendered():
    class Inventor:
        version = "fake:invented"
        calls = 0

        def extract(self, **_):
            self.calls += 1
            return json.dumps({"facts": [{"kind": "synthesis", "fields": {
                "procedure_text": {"value": "99 mg", "quote": FIRST}}}]})

    model = Inventor()
    records = list(parse_original(synthesis_document(), "synthesis.docx", auto_config(), model))
    assert model.calls == 2
    assert not any(r.kind == "synthesis_stage" for r in records)
    assert any("AUTO_EXTRACTION_UNVERIFIED" in r.issues for r in records)


def test_explicit_stage_headings_reuse_existing_parser_without_loading_a_model():
    model = FakeDocumentExtractor()
    records = list(parse_original(synthesis_document(explicit=True), "synthesis.docx", auto_config(), model))
    assert model.calls == 0
    stages = [r for r in records if r.kind == "synthesis_stage"]
    assert len(stages) == 2 and all(not r.issues for r in stages)
    assert all(r.raw["schemes"] for r in stages)


def test_verified_extraction_windows_resume_after_interruption():
    model = FakeDocumentExtractor()
    saved = {}
    def artifact(key, context, generate):
        if key not in saved:
            saved[key] = generate()
            raise RuntimeError("Worker interrupted after persisting verified response")
        return saved[key]

    blob = synthesis_document()
    with pytest.raises(RuntimeError, match="interrupted"):
        list(parse_original(blob, "synthesis.docx", auto_config(), model, artifact_store=artifact))
    assert model.calls == 1
    records = list(parse_original(blob, "synthesis.docx", auto_config(), model, artifact_store=artifact))
    assert model.calls == 1
    assert len([r for r in records if r.kind == "synthesis_stage"]) == 2
    assert len([r for r in records if r.kind == "document_image"]) == 2


def test_all_characters_of_a_long_block_are_visited_without_silent_truncation():
    from backend.app.parsing_types import Record
    source = "A" * 130
    inventory = [Record("document_text", {"line": 1}, "Compound LAB-1", {}),
                 Record("document_text", {"line": 2}, source, {})]
    covered = set()
    for pieces in chunks(inventory, limit=40):
        assert len("\n\n".join(p["text"] for p in pieces)) <= 40
        for piece in pieces:
            if piece["index"] == 1:
                covered.update(range(piece["start"], piece["start"] + len(piece["text"])))
    assert covered == set(range(len(source)))


def test_memory_preflight_failure_never_loads_the_model():
    class TooLarge(FakeDocumentExtractor):
        def preflight(self):
            raise ValueError("Insufficient available RAM")

    model = TooLarge()
    records = list(parse_original(synthesis_document(), "synthesis.docx", auto_config(), model))
    assert model.calls == 0
    report = next(r.raw for r in records if r.kind == "document_analysis")
    assert any(problem["code"] == "AUTO_EXTRACTOR_PREFLIGHT_FAILED" for problem in report["issues"])


def test_all_null_candidate_is_retried_and_diagnosed_without_losing_inventory():
    class EmptyCandidate(FakeDocumentExtractor):
        def extract(self, **_):
            self.calls += 1
            return json.dumps({"facts": [{"kind": "assay", "fields": {"endpoint": None}}]})

    model = EmptyCandidate()
    records = list(parse_original(biology_document(), "mixed.docx", auto_config(), model))
    assert model.calls == 2
    assert any(record.kind == "document_text" and record.excerpt == PROTOCOL for record in records)
    assert not any(record.kind == "assay" for record in records)
    report = next(record.raw for record in records if record.kind == "document_analysis")
    assert report["status"] == "NEEDS_REVIEW"
    assert report["issues"][0]["code"] == "AUTO_EXTRACTION_UNVERIFIED"
