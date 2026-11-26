import io
import json
from decimal import Decimal
from zipfile import ZipFile

import pytest
from docx import Document
from openpyxl import Workbook
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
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

