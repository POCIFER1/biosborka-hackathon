"""Download formats for the same assembled application, without rerunning the AI pipeline."""
import os
from io import BytesIO
from pathlib import Path
from shutil import which
import subprocess
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore
from typing import Literal

from fastapi import Response
from pypdf import PdfReader

from backend.app.domain import Problem
from backend.app.patent_docx import DOCX_MEDIA_TYPE

DocumentFormat = Literal["docx", "pdf"]
PDF_MEDIA_TYPE = "application/pdf"
_conversions = BoundedSemaphore(2)


def libreoffice_path() -> str:
    configured = os.environ.get("CHIMRAR_LIBREOFFICE_PATH")
    candidates = [configured] if configured else [
        which("soffice"), which("libreoffice"),
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
        str(Path(os.environ.get("PROGRAMFILES", "C:/Program Files"))
            / "LibreOffice/program/soffice.exe"),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    raise Problem("PDF_CONVERTER_UNAVAILABLE",
                  "Для PDF установите LibreOffice или укажите CHIMRAR_LIBREOFFICE_PATH в .env.",
                  503, stage="patent_export")


def convert_pdf(docx: bytes) -> bytes:
    executable = libreoffice_path()
    if not _conversions.acquire(blocking=False):
        raise Problem("PDF_CONVERTER_BUSY", "Конвертер PDF занят. Повторите скачивание позже.",
                      503, stage="patent_export")
    try:
        # A private profile allows independent conversions even while LibreOffice is open.
        with TemporaryDirectory(prefix="patentflow-pdf-") as temporary:
            root = Path(temporary)
            source = root / "application.docx"
            source.write_bytes(docx)
            result = subprocess.run([
                executable, f"-env:UserInstallation={(root / 'profile').as_uri()}",
                "--headless", "--convert-to", "pdf:writer_pdf_Export",
                "--outdir", str(root), str(source),
            ], capture_output=True, timeout=180, check=False)
            target = root / "application.pdf"
            if result.returncode or not target.is_file():
                raise ValueError("Conversion produced no document")
            content = target.read_bytes()
            if not content.startswith(b"%PDF-"):
                raise ValueError("Invalid PDF header")
            reader = PdfReader(BytesIO(content))
            if reader.is_encrypted or not reader.pages:
                raise ValueError("PDF has no readable pages")
            return content
    except subprocess.TimeoutExpired as exc:
        raise Problem("PDF_CONVERSION_TIMEOUT", "Формирование PDF заняло слишком много времени. "
                      "Повторите скачивание или выберите DOCX.", 504, stage="patent_export") from exc
    except Exception as exc:
        raise Problem("PDF_CONVERSION_FAILED", "Не удалось сформировать PDF. "
                      "Повторите скачивание или выберите DOCX.", 502, stage="patent_export") from exc
    finally:
        _conversions.release()


def document_response(content: bytes, filename: str, format: DocumentFormat) -> Response:
    return Response(convert_pdf(content) if format == "pdf" else content,
                    media_type=PDF_MEDIA_TYPE if format == "pdf" else DOCX_MEDIA_TYPE,
                    headers={"Content-Disposition": f'attachment; filename="{filename}.{format}"',
                             "Cache-Control": "no-store"})
