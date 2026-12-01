import hashlib
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from pypdf import PdfWriter

from backend.app.domain import Problem
from backend.app.formats import validate_format
from backend.app.storage import LocalStorage

SDF = b"\n  fixture\n\n  1  0  0  0  0  0  0  0  0  0999 V2000\nM  END\n$$$$\n"
# Intake recognizes the SDF envelope. Record chemistry belongs to the next stage.


@pytest.mark.parametrize(
    ("name", "content", "media"),
    [
        ("data.CSV", b"id;value\n1;2,3\n", "text/csv"),
        ("protocol.txt", "запись\n".encode("utf-16"), "text/plain"),
        ("series.sdf", b"corrupt record\r\n$$$$\r\n" + SDF, "chemical/x-mdl-sdfile"),
    ],
)
def test_recognized_formats(tmp_path, name, content, media):
    file = tmp_path / "staged"
    file.write_bytes(content)
    assert validate_format(name, file) == media


@pytest.mark.parametrize("name", ["fake.pdf", "fake.docx", "fake.xlsx", "fake.sdf", "fake.csv"])
def test_renamed_plain_text_is_rejected(tmp_path, name):
    file = tmp_path / "staged"
    file.write_text("plain text", encoding="utf-8")
    with pytest.raises(Problem, match="Content does not match"):
        validate_format(name, file)


@pytest.mark.parametrize(
    ("suffix", "part", "kind", "tag"),
    [
        ("docx", "word/document.xml", "wordprocessingml.document", "document"),
        ("xlsx", "xl/workbook.xml", "spreadsheetml.sheet", "workbook"),
    ],
)
def test_office_container(tmp_path, suffix, part, kind, tag):
    file = tmp_path / "staged"
    with ZipFile(file, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr(
            "[Content_Types].xml",
            f'<Types><Override PartName="/{part}" '
            f'ContentType="application/vnd.openxmlformats-officedocument.{kind}.main+xml"/></Types>',
        )
        archive.writestr(part, f"<{tag}/>")
    assert validate_format(f"file.{suffix}", file).startswith("application/")
    with ZipFile(file, "a", compression=ZIP_DEFLATED) as archive:
        archive.writestr("oversized.xml", b"x" * (64 * 1024 * 1024))
    with pytest.raises(Problem) as rejected:
        validate_format(f"file.{suffix}", file)
    assert rejected.value.code == "INVALID_FORMAT"


def test_pdf_container(tmp_path):
    file = tmp_path / "staged"
    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    writer.write(file)
    assert validate_format("file.pdf", file) == "application/pdf"


def test_storage_dedup_and_integrity(tmp_path):
    storage = LocalStorage(tmp_path, 8)
    payload = b"original"
    key = hashlib.sha256(payload).hexdigest()
    for _ in range(2):
        with storage.stage(BytesIO(payload)) as staged:
            assert storage.publish(staged) == key
    assert list(tmp_path.iterdir()) == [tmp_path / key]
    storage.verify(key, key, len(payload))
    (tmp_path / key).write_bytes(b"changed!")
    with pytest.raises(Problem) as error:
        storage.verify(key, key, len(payload))
    assert error.value.code == "CHECKSUM_MISMATCH"


@pytest.mark.parametrize(("payload", "code"), [(b"", "EMPTY_FILE"), (b"12345", "FILE_TOO_LARGE")])
def test_rejection_leaves_no_tempfile(tmp_path, payload, code):
    storage = LocalStorage(tmp_path, 4)
    with pytest.raises(Problem) as error, storage.stage(BytesIO(payload)):
        pytest.fail("Invalid upload entered staging")
    assert error.value.code == code
    assert not list(tmp_path.iterdir())
