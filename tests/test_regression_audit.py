from io import BytesIO
import json

from docx import Document

from backend.app.regression_audit import document_inventory, write_review_queue
from backend.app.regression_audit import audit


def test_independent_inventory_includes_text_and_images_inside_tables(tmp_path):
    from base64 import b64decode
    image = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8"
                      "/x8AAwMCAO+aJ1kAAAAASUVORK5CYII=")
    document = Document()
    document.add_paragraph("A source paragraph")
    cell = document.add_table(rows=1, cols=1).cell(0, 0)
    cell.text = "An analytical record inside a table"
    cell.paragraphs[0].add_run().add_picture(BytesIO(image))
    cell.paragraphs[0].add_run().add_picture(BytesIO(image))
    path = tmp_path / "source.docx"
    document.save(path)
    inventory = document_inventory(path)
    assert len(inventory["paragraphs"]) == 2
    assert inventory["image_occurrences"] == 2 and inventory["unique_images"] == 1
    assert inventory["tables"] == 1
    review_path = tmp_path / "review.json"
    write_review_queue(path, review_path)
    review = json.loads(review_path.read_text(encoding="utf-8"))
    assert review["reviewer_id"] is None
    assert review["status"] == "PROPOSED_NOT_EXPERT_GROUND_TRUTH"
    assert all(fragment["stage_id"] is None and fragment["status"] == "REVIEW_REQUIRED"
               for fragment in review["fragments"])
    assert sum(fragment["image_occurrences"] for fragment in review["fragments"]) == 2


def test_audit_uses_all_sources_without_dataset_names_or_assay_columns(tmp_path):
    from openpyxl import Workbook
    from rdkit import Chem

    source = tmp_path / "inputs"
    source.mkdir()
    for name in ("method-alpha.docx", "protocol-beta.docx"):
        document = Document()
        document.add_paragraph("Material ZX-7")
        document.add_paragraph("React for 3 h.")
        document.save(source / name)
    for name in ("measurements.xlsx", "another-assay.xlsx"):
        book = Workbook()
        book.active.append(["Unrelated heading"])
        sheet = book.create_sheet("Custom results")
        sheet.append(["Batch", "EC50", "Units"])
        sheet.append(["ZX-7", 0.25, "uM"])
        book.save(source / name)
    writer = Chem.SDWriter(str(source / "arbitrary-structures.sdf"))
    writer.write(Chem.MolFromSmiles("CCO"))
    writer.close()
    (source / "notes.txt").write_text("source text", encoding="utf-8")

    report = audit(source, tmp_path / "absent.docx", tmp_path / "audit.json")
    assert set(report["source"]) == {path.name for path in source.iterdir()}
    assert report["unique_source_graphs"] == 1
    assert len(report["expert_review_queues"]) == 2
    for name in ("measurements.xlsx", "another-assay.xlsx"):
        inventory = report["source"][name]
        assert inventory["sheets"]["Custom results"]["populated_cells"] == 6
        assert inventory["measurement_interpretation"].startswith("NOT_PERFORMED")
    assert report["source"]["notes.txt"]["status"] == "UNSUPPORTED_INVENTORY_FORMAT"


def test_heading_context_is_explicit_configuration(tmp_path):
    document = Document()
    document.add_paragraph("Material ZX-7")
    document.add_paragraph("React for 3 h.")
    path, output = tmp_path / "methods.docx", tmp_path / "queue.json"
    document.save(path)
    write_review_queue(path, output)
    assert all(row["compound_heading_context"] is None
               for row in json.loads(output.read_text(encoding="utf-8"))["fragments"])
    write_review_queue(path, output, heading_pattern=r"Material (\S+)")
    assert all(row["compound_heading_context"] == "ZX-7"
               for row in json.loads(output.read_text(encoding="utf-8"))["fragments"])
