from base64 import b64decode
from io import BytesIO

from docx import Document
import pytest

from backend.app.full_disclosure import build_full_source_document, full_source_payload
from backend.app.full_disclosure import append_source_documents
from backend.app.full_disclosure import source_sections
from backend.app.patent_generation import build_draft
from test_patent_draft import fixture_draft


def source():
    image = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8"
                      "/x8AAwMCAO+aJ1kAAAAASUVORK5CYII=")
    document = Document()
    document.add_paragraph("General intermediate procedure, 2 h.")
    document.add_paragraph("Соединение 1")
    document.add_paragraph("Early step, 10 mg, then isolation.").add_run().add_picture(BytesIO(image))
    document.add_table(rows=1, cols=1).cell(0, 0).text = "Analytical value 25.4"
    document.add_paragraph("Final step, 30 mg.").add_run().add_picture(BytesIO(image))
    document.add_paragraph("Соединение 2")
    document.add_paragraph("Separate source procedure.")
    stream = BytesIO()
    document.save(stream)
    return stream.getvalue()


def test_full_disclosure_keeps_early_steps_tables_and_reused_images():
    payload = build_draft(**fixture_draft())
    blob, report = build_full_source_document(payload, source(), "source.docx")
    assert report["approved"] is False
    assert report["source_image_occurrences"] == 2
    assert report["source_unique_images"] == 1
    texts = [paragraph.text for paragraph in Document(BytesIO(blob)).paragraphs]
    assert "Early step, 10 mg, then isolation." in texts and "Analytical value 25.4" in texts
    assert texts.index("Early step, 10 mg, then isolation.") < texts.index("Final step, 30 mg.")
    assert "review-disclosure-status" not in [item["id"] for section in payload["sections"]
                                              for item in section["blocks"]]


def test_source_compound_outside_numbering_is_not_silently_dropped():
    payload = build_draft(**fixture_draft())
    payload["sections"][2]["blocks"] = [item for item in payload["sections"][2]["blocks"]
                                         if item.get("patent_number") != 2]
    with pytest.raises(ValueError, match="outside the draft"):
        full_source_payload(payload, source(), "source.docx", heading_pattern=r"Соединение\s+(\d+)")


def test_multiple_originals_preserve_distinct_occurrences_and_candidate_status():
    payload = build_draft(**fixture_draft())
    blob, result, report = append_source_documents(payload, [("first.docx", source()),
                                                            ("second.docx", source())])
    assert report["source_image_occurrences"] == 4
    assert report["approved"] is False
    texts = [p.text for p in Document(BytesIO(blob)).paragraphs]
    assert texts.count("Early step, 10 mg, then isolation.") == 2
    assert len({item["id"] for section in result["sections"] for item in section["blocks"]}) == sum(
        len(section["blocks"]) for section in result["sections"])


def test_english_review_translates_rendered_source_and_keeps_original_payload():
    payload = build_draft(**fixture_draft())

    def english(value):
        return value.replace("Соединение", "Compound")

    blob, result, report = append_source_documents(payload, [("source.docx", source())], english=english)
    texts = [p.text for p in Document(BytesIO(blob)).paragraphs]
    assert "Compound 1" in texts and "Соединение 1" not in texts
    assert any(item.get("text") == "Соединение 1" for section in result["sections"]
               for block in section["blocks"] for item in block.get("items", []))
    assert report["source_image_occurrences"] == 2
    assert report["approved"] is False


def test_source_numbers_are_not_implicitly_used_as_patent_numbers():
    document = Document()
    document.add_paragraph("Соединение 999")
    document.add_paragraph("Source IDs belong to the source namespace.")
    stream = BytesIO()
    document.save(stream)
    sections = source_sections(stream.getvalue(), "unrelated-methods.docx")
    assert len(sections) == 1
    assert sections[0]["compound_number"] is None
    payload = build_draft(**fixture_draft())
    blob, report = build_full_source_document(payload, stream.getvalue(), "unrelated-methods.docx")
    assert report["approved"] is False
    assert "Соединение 999" in [p.text for p in Document(BytesIO(blob)).paragraphs]
