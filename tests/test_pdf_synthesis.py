from hashlib import sha256
from io import BytesIO

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject

from backend.app.parsing import parse_original
from backend.app.parsing_types import FileSettings, ParseSettings
from backend.app.patent_export_types import SynthesisExportIssue
from backend.app.patent_synthesis_export import load_synthesis_export


def pdf_route_fixture():
    writer = PdfWriter()
    page = writer.add_blank_page(200, 200)
    image = DecodedStreamObject()
    image.update({NameObject(key): value for key, value in {
        "/Type": NameObject("/XObject"), "/Subtype": NameObject("/Image"),
        "/Width": NumberObject(1), "/Height": NumberObject(1),
        "/BitsPerComponent": NumberObject(8), "/ColorSpace": NameObject("/DeviceGray"),
    }.items()})
    image.set_data(b"\x80")
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/XObject"): DictionaryObject({NameObject("/Im"): writer._add_object(image)}),
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })}),
    })
    content = DecodedStreamObject()
    content.set_data(b"BT /F1 12 Tf 10 10 Td (React for 2 h.) Tj ET /Im Do")
    page[NameObject("/Contents")] = writer._add_object(content)
    stream = BytesIO()
    writer.write(stream)
    blob = stream.getvalue()
    inventory = list(parse_original(blob, "route.pdf", FileSettings()))
    text = next(item for item in inventory if item.kind == "document_text")
    picture = next(item for item in inventory if item.kind == "document_image")
    annotation = {"source_sha256": sha256(blob).hexdigest(), "compound_namespace": "test",
                  "reviewer_id": "test", "rationale": "Synthetic explicit stage assignment",
                  "stages": [{"stage_id": "s1", "label": "Reaction", "compound_id": "1",
                              "procedure": [text.locator], "schemes": [picture.locator]}]}
    return blob, annotation


def test_annotated_pdf_scheme_survives_to_export_and_rejects_tampering():
    blob, annotation = pdf_route_fixture()
    ParseSettings(files={"route.pdf": FileSettings(synthesis_annotation=annotation)})
    records = list(parse_original(blob, "route.pdf", FileSettings(synthesis_annotation=annotation)))
    stage, = [item for item in records if item.kind == "synthesis_stage"]
    assert stage.raw["schemes"][0]["export_sha256"]
    manifest = {"source_versions": [{"id": "src", "storage_key": "src",
                                     "sha256": sha256(blob).hexdigest(), "size": len(blob)}],
                "links": [{"relation": "SYNTHESIS_OF", "status": "CONFIRMED_EXPERT",
                           "target_id": "1", "source_file_id": "src", "record_id": "r1",
                           "evidence_id": "e1", "synthesis_stage": stage.raw}]}

    class Storage:
        def read(self, *args):
            return blob

    exported = load_synthesis_export(manifest, {"1"}, Storage(), lambda: None)
    png = exported["synthesis:r1"][2][0][1]
    assert png.startswith(b"\x89PNG")
    stage.raw["schemes"][0]["export_sha256"] = "0" * 64
    with pytest.raises(SynthesisExportIssue, match="Verify the scheme"):
        load_synthesis_export(manifest, {"1"}, Storage(), lambda: None)
    annotation["source_sha256"] = "0" * 64
    records = list(parse_original(blob, "route.pdf", FileSettings(synthesis_annotation=annotation)))
    assert any("SYNTHESIS_ANNOTATION_SOURCE_CHANGED" in item.issues for item in records)
