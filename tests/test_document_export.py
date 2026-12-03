from io import BytesIO
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest
from pypdf import PdfReader

from backend.app import document_export as exports
from backend.app.domain import Problem
from backend.app.patent_docx import assemble_docx
from backend.app.patent_generation import build_draft
from test_patent_draft import fixture_draft


def test_docx_download_does_not_require_a_pdf_converter(monkeypatch):
    monkeypatch.setattr(exports, "libreoffice_path", lambda: pytest.fail("DOCX needs no converter"))
    response = exports.document_response(b"original", "application-v3", "docx")
    assert response.body == b"original"
    assert response.headers["content-disposition"].endswith('application-v3.docx"')


def test_missing_converter_has_an_actionable_error(monkeypatch):
    monkeypatch.setenv("CHIMRAR_LIBREOFFICE_PATH", "/missing/patentflow-soffice")
    with pytest.raises(Problem) as failure:
        exports.convert_pdf(b"docx")
    assert failure.value.code == "PDF_CONVERTER_UNAVAILABLE"
    assert failure.value.status == 503


@pytest.mark.parametrize("mode,code", [
    ("timeout", "PDF_CONVERSION_TIMEOUT"), ("empty", "PDF_CONVERSION_FAILED"),
    ("invalid", "PDF_CONVERSION_FAILED"), ("exit", "PDF_CONVERSION_FAILED"),
])
def test_conversion_failures_clean_temporary_files_and_release_capacity(monkeypatch, mode, code):
    roots = []
    monkeypatch.setattr(exports, "libreoffice_path", lambda: "soffice")

    def run(command, **kwargs):
        root = Path(command[-1]).parent
        roots.append(root)
        assert (root / "application.docx").read_bytes() == b"docx"
        if mode == "timeout":
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        if mode == "invalid":
            (root / "application.pdf").write_bytes(b"not a PDF")
        return SimpleNamespace(returncode=1 if mode == "exit" else 0)

    monkeypatch.setattr(exports.subprocess, "run", run)
    # More requests than the capacity must still receive the original error, never BUSY.
    for _ in range(3):
        with pytest.raises(Problem) as failure:
            exports.convert_pdf(b"docx")
        assert failure.value.code == code
    assert all(not root.exists() for root in roots)


def test_real_pdf_preserves_patent_sections_table_values_and_chemical_images(tmp_path):
    try:
        exports.libreoffice_path()
    except Problem:
        pytest.skip("LibreOffice is required for the real PDF conversion check")
    content = assemble_docx(build_draft(**fixture_draft()), "en")
    response = exports.document_response(content, "application-v1", "pdf")
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-disposition"].endswith('application-v1.pdf"')
    reader = PdfReader(BytesIO(response.body))
    text = "\n".join(page.extract_text() for page in reader.pages)
    for heading in ("DESCRIPTION", "EXAMPLES", "CLAIMS"):
        assert heading in text
    assert text.count("<=10 uM") == 2  # Source and normalized values in the result table.
    assert "Procedure S" in text
    assert any(page.images for page in reader.pages)
    (tmp_path / "application.pdf").write_bytes(response.body)
