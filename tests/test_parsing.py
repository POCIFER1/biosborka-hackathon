import io
import json
from base64 import b64decode
from decimal import Decimal
from hashlib import sha256
from zipfile import ZipFile

import pytest
from docx import Document
from openpyxl import Workbook
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from pydantic import ValidationError
from rdkit import Chem

from backend.app.local_llm import OllamaExtractor
from backend.app.parse_documents import PROMPT_VERSION, Extraction
from backend.app.parsing import parse_original
from backend.app.parsing_types import FileSettings, TableSettings


def parse(data, name, config=None, llm=None):
    return list(parse_original(data, name, config or FileSettings(), llm))


def test_sdf_recovers_after_invalid_record_and_preserves_exact_form():
    mol = Chem.MolFromSmiles("[13CH3][C@H](F)C(=O)[O-].[Na+]")
    mol.SetProp("_Name", "Original name")
    mol.SetProp("Local ID", "0007-a")
    stream = io.StringIO()
    with Chem.SDWriter(stream) as writer:
        writer.write(mol)
        writer.flush()
        valid = stream.getvalue()
    records = parse(
        (valid + "unreadable\n$$$$\n" + valid + "incomplete").encode(), "sample.sdf",
        FileSettings(sdf_id_property="Local ID", sdf_namespace="chem"),
    )
    assert [r.locator["sdf_index"] for r in records] == [1, 2, 3, 4]
    assert [r.status for r in records] == ["EXTRACTED", "MISSING", "EXTRACTED", "MISSING"]
    assert records[1].issues == ("INVALID_SDF_RECORD",)
    assert records[3].issues == ("SDF_RECORD_UNTERMINATED",)
    exact = records[0].normalized
    assert exact["canonical_isomeric_smiles"] == Chem.MolToSmiles(mol)
    assert exact["inchi"] and exact["inchikey"] and exact["rdkit_version"]
    assert "." not in exact["parent_isomeric_smiles"]
    assert exact["stereo_state"] == "SPECIFIED"
    assert exact["identifier"] == {"raw": "0007-a", "value": "0007-a", "namespace": "chem"}
    assert records[0].raw["title"] == "Original name"
    assert "M  END" in records[0].raw["mol_block"]


@pytest.fixture
def table_config():
    return TableSettings(
        namespace="bio", delimiter=";", decimal_separator=",", target_unit="nM",
        columns={"id": "Sample", "value": "Observed", "unit": "Units", "endpoint": "Endpoint"},
    )


def test_csv_preserves_censoring_ranges_and_namespaces(table_config):
    data = (
        "Sample;Observed;Units;Endpoint\n0007-a;<0,025;µM;IC50\n"
        "0007-a;0,01–0,05;µM;EC50\n0008;ND;nM;IC50\n0009;;nM;IC50\n"
        "0010;>2;mg/L;IC50\n"
    )
    records = parse(data.encode(), "assay.csv", FileSettings(table=table_config))
    measurements = [record.normalized["measurement"] for record in records]
    assert [item["qualifier"] for item in measurements] == ["<", "RANGE", "ND", "MISSING", ">"]
    assert Decimal(measurements[0]["normalized_value"]) == 25
    assert Decimal(measurements[1]["normalized_value"]) == 10
    assert Decimal(measurements[1]["normalized_upper"]) == 50
    assert measurements[2]["value"] is None and measurements[3]["value"] is None
    assert measurements[4]["normalized_value"] is None
    assert records[4].issues == ("INCOMPATIBLE_OR_UNKNOWN_UNIT",)
    assert [r.normalized["fields"]["endpoint"] for r in records[:2]] == ["IC50", "EC50"]
    assert records[0].raw["cells"][1] == {"cell": "B2", "header": "Observed", "value": "<0,025"}
    assert records[0].normalized["identifier"]["value"] == "0007-a"


def test_csv_duplicate_header_and_multiline_locator():
    config = FileSettings(table=TableSettings(columns={"id": "code"}))
    records = parse(b'code,code\n"a\nb",c\n', "input.csv", config)
    assert records[0].issues == ("UNRESOLVED_COLUMN",)
    assert records[1].locator == {"row": 2, "line_start": 2, "line_end": 3}
    assert records[1].raw["cells"][0]["value"] == "a\nb"
    assert records[1].excerpt == '"a\nb",c\n'
    assert "identifier" not in records[1].normalized


def test_xlsx_sheet_mapping_preserves_blank_formula_cache(table_config):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Assay 1"
    sheet.append(["Sample", "Observed", "Units", "Endpoint"])
    sheet.append(["001", "=2+2", "nM", "IC50"])
    sheet.append(["002", 0, "nM", "EC50"])
    sheet.append(["003", 0.025, "µM", "IC50"])
    sheet.append([4, "=2+2", "nM", "IC50"])
    sheet["A5"].number_format = "000"
    blob = io.BytesIO()
    workbook.save(blob)
    with_cache = io.BytesIO()
    with ZipFile(blob) as source, ZipFile(with_cache, "w") as destination:
        for name in source.namelist():
            content = source.read(name)
            if name == "xl/worksheets/sheet1.xml":
                content = content.replace(b'<c r="B5"><f>2+2</f><v></v>',
                                          b'<c r="B5"><f>2+2</f><v>4</v>')
            destination.writestr(name, content)
    records = parse(with_cache.getvalue(), "values.xlsx",
                    FileSettings(sheets={"Assay 1": table_config}))
    assert records[0].locator == {"sheet": "Assay 1", "row": 2}
    assert records[0].raw["cells"][1] == {
        "cell": "B2", "header": "Observed", "formula": "=2+2", "value": None,
    }
    assert records[0].issues == ("FORMULA_CACHE_MISSING",)
    assert records[0].normalized["measurement"]["normalized_value"] is None
    assert Decimal(records[1].normalized["measurement"]["normalized_value"]) == 0
    assert Decimal(records[2].normalized["measurement"]["normalized_value"]) == 25
    assert records[3].raw["cells"][1]["formula"] == "=2+2"
    assert records[3].raw["cells"][1]["value"] == 4
    assert records[3].normalized["identifier"]["value"] == "004"
    assert records[3].issues == ()


def test_document_locations_and_scan_diagnostics():
    txt = parse("Header\r\n\r\nExample 04\r\n".encode("utf-16"), "notes.txt")
    assert txt[1].locator == {"line": 3, "start": 10, "end": 22}
    document = Document()
    document.add_paragraph("Example 04")
    document.add_table(rows=1, cols=1).cell(0, 0).text = "Value"
    blob = io.BytesIO()
    document.save(blob)
    docx = parse(blob.getvalue(), "notes.docx")
    assert [(item.locator, item.excerpt) for item in docx] == [
        ({"paragraph": 1}, "Example 04"), ({"table": 1, "row": 1, "column": 1}, "Value"),
    ]
    writer = PdfWriter()
    writer.add_blank_page(200, 200)
    text_page = writer.add_blank_page(200, 200)
    text_page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({
            NameObject("/F1"): DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }),
        }),
    })
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 30 30 Td (Example 04) Tj ET")
    text_page[NameObject("/Contents")] = writer._add_object(stream)
    pdf = io.BytesIO()
    writer.write(pdf)
    pages = parse(pdf.getvalue(), "notes.pdf")
    assert pages[0].issues == ("PDF_NO_TEXT_LAYER",)
    assert pages[0].locator == {"page": 1}
    assert pages[1].locator == {"page": 2, "start": 0, "end": len(pages[1].excerpt)}
    assert "Example 04" in pages[1].excerpt


def test_docx_keeps_every_embedded_image_occurrence():
    png = b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8"
        "/x8AAwMCAO+aJ1kAAAAASUVORK5CYII="
    )
    document = Document()
    document.add_paragraph("Route B-17")
    paragraph = document.add_paragraph()
    for _ in range(2):
        paragraph.add_run().add_picture(io.BytesIO(png))
    table = document.add_table(rows=2, cols=1)
    cell = table.cell(0, 0).merge(table.cell(1, 0))
    cell.paragraphs[0].add_run().add_picture(io.BytesIO(png))
    document.add_paragraph("Analytical record")
    stream = io.BytesIO()
    document.save(stream)

    records = parse(stream.getvalue(), "routes.docx")
    images = [record for record in records if record.kind == "document_image"]

    assert [record.kind for record in records if record.kind != "document_text"] == [
        "document_image", "document_image", "document_image",
    ]
    assert [record.locator for record in images] == [
        {"paragraph": 2, "image": 1},
        {"paragraph": 2, "image": 2},
        {"table": 1, "row": 1, "column": 1, "image": 1},
    ]
    assert {record.raw["sha256"] for record in images} == {sha256(png).hexdigest()}
    assert {record.raw["media_type"] for record in images} == {"image/png"}
    assert len({record.raw["relationship_id"] for record in images}) == 1
    with ZipFile(stream) as archive:
        for image in images:
            assert archive.read(image.raw["package_path"]) == png


def test_pdf_keeps_image_occurrences_through_reused_forms_and_scan_pages():
    writer = PdfWriter()
    page = writer.add_blank_page(200, 200)
    name = NameObject
    image = DecodedStreamObject()
    image.update({
        name("/Type"): name("/XObject"), name("/Subtype"): name("/Image"),
    })
    image.set_data(b"\x80")
    image_ref = writer._add_object(image)
    form = DecodedStreamObject()
    form.update({
        name("/Type"): name("/XObject"), name("/Subtype"): name("/Form"),
        name("/Resources"): DictionaryObject({
            name("/XObject"): DictionaryObject({name("/Im"): image_ref}),
        }),
    })
    form.set_data(b"/Im Do")
    page[name("/Resources")] = DictionaryObject({
        name("/XObject"): DictionaryObject({name("/Fm"): writer._add_object(form)}),
    })
    stream = DecodedStreamObject()
    stream.set_data(b"/Fm Do /Fm Do /Missing Do BI /W 1 /H 1 /BPC 8 /CS /G ID \x80 EI")
    page[name("/Contents")] = writer._add_object(stream)
    pdf = io.BytesIO()
    writer.write(pdf)

    records = parse(pdf.getvalue(), "routes.pdf")
    images = [record for record in records if record.kind == "document_image"]
    assert [record.locator for record in images] == [
        {"page": 1, "image": 1, "operators": [1, 1]},
        {"page": 1, "image": 2, "operators": [2, 1]},
        {"page": 1, "image": 3, "operators": [4]},
    ]
    assert images[0].raw == images[1].raw
    assert images[0].raw["object_number"] == image_ref.idnum
    assert images[0].raw["sha256"] == sha256(b"\x80").hexdigest()
    assert images[2].raw["storage"] == "inline"
    assert any(record.issues == ("PDF_NO_TEXT_LAYER",) for record in records)
    assert any(record.issues == ("PDF_IMAGE_XOBJECT_UNREADABLE",)
               and record.locator == {"page": 1, "operators": [3]} for record in records)


def test_docx_synthesis_preserves_unscoped_stages_and_reports_missing_markers():
    document = Document()
    document.add_paragraph("Work item: final cleanup")
    document.add_paragraph("Original procedure without a product heading.")
    document.add_paragraph("Product: 0007-Q")
    document.add_paragraph("Source paragraph without a stage heading.")
    stream = io.BytesIO()
    document.save(stream)
    config = {
        "compound_prefix": "Product:", "stage_prefix": "Work item:",
        "compound_namespace": "project-compounds",
    }
    records = parse(stream.getvalue(), "notes.docx", FileSettings(synthesis=config))
    stage, = [record for record in records if record.kind == "synthesis_stage"]
    assert stage.locator == {"paragraph": 1}
    assert stage.issues == ("SYNTHESIS_COMPOUND_UNRESOLVED",)
    assert stage.raw["fragments"] == [{
        "locator": {"paragraph": 2}, "text": "Original procedure without a product heading.",
    }]
    assert [record.locator for record in records if record.kind == "diagnostic"] == [
        {"paragraph": 4},
    ]
    config["stage_prefix"] = "Unrecognized heading:"
    records = parse(stream.getvalue(), "notes.docx", FileSettings(synthesis=config))
    assert any("SYNTHESIS_STAGE_MARKER_NOT_FOUND" in record.issues for record in records)
    assert not any(record.kind == "synthesis_stage" for record in records)


def test_docx_annotation_rejects_stale_invalid_and_duplicate_assignments():
    document = Document()
    document.add_paragraph("Source text without a heading.")
    document.add_paragraph("Other source text.")
    stream = io.BytesIO()
    document.save(stream)
    blob = stream.getvalue()
    stage = {"stage_id": "one", "label": "Preparation", "compound_id": "C-04",
             "procedure": [{"paragraph": 1}]}
    annotation = {
        "source_sha256": "0" * 64, "compound_namespace": "sdf",
        "reviewer_id": "reviewer", "rationale": "Reviewed source passages",
        "stages": [stage],
    }
    records = parse(blob, "notes.docx", FileSettings(synthesis_annotation=annotation))
    assert [record.issues for record in records if record.issues] == [
        ("SYNTHESIS_ANNOTATION_SOURCE_CHANGED",),
    ]
    assert not any(record.kind == "synthesis_stage" for record in records)

    annotation["source_sha256"] = sha256(blob).hexdigest()
    other = {**stage, "stage_id": "two", "procedure": [{"paragraph": 2}],
             "schemes": [{"paragraph": 2, "image": 1}]}
    annotation["stages"].append(other)
    records = parse(blob, "notes.docx", FileSettings(synthesis_annotation=annotation))
    unavailable, = [record for record in records if record.issues]
    assert unavailable.issues == ("SYNTHESIS_ANNOTATION_LOCATOR_UNAVAILABLE",)
    assert unavailable.locator == {"paragraph": 2, "image": 1}
    assert not any(record.kind == "synthesis_stage" for record in records)

    other["procedure"] = [{"paragraph": 1}]
    with pytest.raises(ValidationError, match="only be assigned once"):
        FileSettings(synthesis_annotation=annotation)


class StubExtractor:
    version = "test"

    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = 0

    def extract(self, *, text, schema, prompt_version):
        assert text == "Example 04" and schema["properties"]["facts"]
        assert prompt_version == "document-facts-v1"
        self.calls += 1
        return next(self.responses)


def test_structured_extraction_checks_quotes_and_only_retries_once():
    def response(value, start):
        return json.dumps({"facts": [{"kind": "cross_reference", "fields": {
            "id": {"value": value, "quote": "Example 04", "start": start}, "batch": None,
        }}]})

    config = FileSettings(extract_facts=True)
    llm = StubExtractor([response("4", 0), response("04", None)])
    records = parse(b"Example 04", "notes.txt", config, llm)
    assert llm.calls == 2
    assert records[1].normalized["fields"] == {"id": "04", "batch": None}
    assert records[1].raw["fields"]["id"]["start"] == 0
    wrong = StubExtractor([response("04", 1), "bad JSON"])
    records = parse(b"Example 04", "notes.txt", config, wrong)
    assert wrong.calls == 2 and records[-1].issues == ("UNVERIFIED_TEXT_EXTRACTION",)
    assert parse(b"Example 04", "notes.txt", config)[0].issues == (
        "TEXT_EXTRACTOR_UNAVAILABLE",
    )


def test_ollama_adapter_sends_schema_to_loopback(monkeypatch):
    requests = []

    class Response(io.BytesIO):
        status = 200

    class Connection:
        def __init__(self, host, port, *, timeout):
            assert (host, port, timeout) == ("127.0.0.1", 11434, 25)

        def request(self, method, path, body, headers):
            assert (method, path) == ("POST", "/api/chat")
            assert headers["Content-Type"] == "application/json"
            requests.append(json.loads(body))

        def getresponse(self):
            return Response(b'{"done":true,"done_reason":"stop",'
                            b'"message":{"content":"{\\"facts\\":[]}"}}')

        def close(self):
            pass

    monkeypatch.setattr("backend.app.local_llm.HTTPConnection", Connection)
    schema = Extraction.model_json_schema()
    response = OllamaExtractor("local:test").extract(
        text="Fixture only", schema=schema, prompt_version=PROMPT_VERSION,
    )
    assert Extraction.model_validate_json(response).facts == []
    assert requests[0]["format"] == schema
    assert requests[0]["stream"] is False
    assert requests[0]["messages"][1] == {"role": "user", "content": "Fixture only"}

