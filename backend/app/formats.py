import csv
import io
import re
from pathlib import Path
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from backend.app.domain import Problem

FORMATS = {
    ".sdf": "chemical/x-mdl-sdfile",
    ".csv": "text/csv",
    ".txt": "text/plain",
    ".pdf": "application/pdf",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
OFFICE_PARTS = {
    ".xlsx": ("xl/workbook.xml", "spreadsheetml.sheet", "workbook"),
    ".docx": ("word/document.xml", "wordprocessingml.document", "document"),
}


def check_office(path: Path, suffix: str) -> None:
    part, document_type, root_name = OFFICE_PARTS[suffix]
    with ZipFile(path) as archive:
        members = archive.infolist()
        names = [member.filename for member in members]
        if (
            len(names) > 2000
            or len(names) != len(set(names))
            or sum(member.file_size for member in members) > 64 * 1024 * 1024
            or any(member.flag_bits & 1 for member in members)
            or any("vbaproject" in name.lower() for name in names)
        ):
            raise ValueError("Unsupported archive")
        if archive.testzip() is not None:
            raise ValueError("Invalid CRC")
        types_data = archive.read("[Content_Types].xml")
        part_data = archive.read(part)
    for data in (types_data, part_data):
        if b"<!DOCTYPE" in data.replace(b"\x00", b"").upper():
            raise ValueError("Unsupported XML declaration")
    expected = f"application/vnd.openxmlformats-officedocument.{document_type}.main+xml"
    if not any(
        item.get("PartName") == f"/{part}" and item.get("ContentType") == expected
        for item in ElementTree.fromstring(types_data)
    ):
        raise ValueError("Incorrect office format")
    if ElementTree.fromstring(part_data).tag.rsplit("}", 1)[-1] != root_name:
        raise ValueError("Incorrect office format")


def check_csv(document: str) -> None:
    for delimiter in (",", ";", "\t"):
        try:
            rows = csv.reader(io.StringIO(document, newline=""), delimiter=delimiter, strict=True)
            header = next((row for row in rows if any(value.strip() for value in row)), [])
            if len(header) >= 2:
                for _ in rows:
                    pass
                return
        except csv.Error:
            continue
    raise ValueError("Missing or unreadable tabular header")


def check_sdf(document: str) -> None:
    records = re.split(r"(?m)^\$\$\$\$[ \t]*\r?$", document)
    for index, record in enumerate(records[:-1]):
        if index:
            record = record.removeprefix("\r\n").removeprefix("\n")
        lines = record.splitlines()
        if (
            len(lines) >= 5
            and re.fullmatch(r"[ 0-9]{6}.*V(2000|3000)\s*", lines[3])
            and any(line.rstrip() == "M  END" for line in lines[4:])
        ):
            return
    raise ValueError("No recognizable SDF records")


def check_text(path: Path, suffix: str) -> None:
    raw = path.read_bytes()
    encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    document = raw.decode(encoding)
    if not document.strip() or any(ord(c) < 32 and c not in "\t\r\n\f" for c in document):
        raise ValueError("Invalid text")
    if document.lstrip().startswith("%PDF-"):
        raise ValueError("PDF content in text file")
    if suffix == ".csv":
        check_csv(document)
    elif suffix == ".sdf":
        check_sdf(document)


def validate_format(filename: str, path: Path) -> str:
    suffix = Path(filename).suffix.lower()
    if suffix not in FORMATS:
        raise Problem("UNSUPPORTED_FORMAT", "Supported types: SDF, CSV, TXT, XLSX, DOCX, PDF", 415)
    try:
        if suffix in OFFICE_PARTS:
            check_office(path, suffix)
        elif suffix == ".pdf":
            with path.open("rb") as content:
                reader = PdfReader(content, strict=True)
                if reader.is_encrypted or not len(reader.pages):
                    raise ValueError("Encrypted or empty PDF")
        else:
            check_text(path, suffix)
    except (
        BadZipFile, ElementTree.ParseError, PdfReadError, ValueError, KeyError, RuntimeError
    ):
        raise Problem("INVALID_FORMAT", "Content does not match the declared format") from None
    return FORMATS[suffix]
