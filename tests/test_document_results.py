from io import BytesIO

from docx import Document

from backend.app.document_results import document_results
from backend.app.parsing_types import DocumentResultTable, FileSettings
from backend.app.parse_structures import parse_sdf
from rdkit import Chem


def test_repeated_docx_column_headers_keep_cell_provenance_and_qualifiers():
    document = Document()
    document.add_paragraph("Protocol in the original language")
    table = document.add_table(rows=3, cols=4)
    for cells, values in zip(table.rows, [
        ["ID", "IC50", "ID", "IC50"], ["1", "3,0", "2", ">10"], ["3", "", "4", "ND"],
    ], strict=True):
        for cell, value in zip(cells.cells, values, strict=True):
            cell.text = value
    stream = BytesIO()
    document.save(stream)
    records = list(document_results(stream.getvalue(), [DocumentResultTable(
        table=1, column_pairs=[(1, 2), (3, 4)], namespace="fixture", unit="nM",
        decimal_separator=",", assay={"assay_id": "one", "endpoint": "IC50"},
        protocol_paragraphs=[1],
    )]))
    assert len(records) == 4
    assert [row.normalized["measurement"]["qualifier"] for row in records] == ["=", ">", "MISSING", "ND"]
    assert records[0].normalized["measurement"]["normalized_value"] == "3.0"
    assert records[1].locator == {"table": 1, "row": 2, "column": 4}
    assert records[1].raw["identifier_locator"]["column"] == 3


def test_sdf_sequence_identity_requires_explicit_configuration():
    text = Chem.MolToMolBlock(Chem.MolFromSmiles("CCO")) + "\n$$$$\n"
    assert list(parse_sdf(text, FileSettings()))[0].normalized["identifier"] is None
    config = FileSettings(sdf_namespace="fixture", sdf_record_index_basis="Source paragraph 9")
    row, = parse_sdf(text, config)
    assert row.normalized["identifier"]["value"] == "1"
    assert row.normalized["identifier_basis"] == "Source paragraph 9"
