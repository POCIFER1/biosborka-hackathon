import io
import re
from hashlib import sha256
from typing import Literal
from zipfile import BadZipFile

from docx import Document
from docx.oxml.ns import qn
from docx.opc.exceptions import OpcError
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.text.paragraph import Paragraph
from lxml.etree import XMLSyntaxError
from pydantic import Field, ValidationError
from pypdf import PdfReader
from pypdf.errors import PyPdfError
from pypdf.generic import ContentStream, StreamObject

from backend.app.llm import LLMPort
from backend.app.parsing_types import Record, Settings, diagnostic

PROMPT_VERSION = "document-facts-v1"


class QuotedField(Settings):
    value: str = Field(min_length=1)
    quote: str = Field(min_length=1)
    start: int | None = Field(default=None, ge=0)


class Candidate(Settings):
    kind: Literal["synthesis", "characterization", "assay", "cross_reference"]
    fields: dict[str, QuotedField | None] = Field(min_length=1)


class Extraction(Settings):
    facts: list[Candidate] = Field(max_length=100)


def decode(blob: bytes) -> str:
    encoding = "utf-16" if blob.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    return blob.decode(encoding)


def docx_images(element, location, part, assets):
    for index, image in enumerate(element.iter(qn("a:blip")), 1):
        locator = {**location, "image": index}
        relationship_id = image.get(qn("r:embed"))
        if relationship_id is None:
            yield locator, diagnostic("DOCX_IMAGE_NOT_EMBEDDED", locator)
            continue
        if relationship_id not in assets:
            relationship = part.rels.get(relationship_id)
            asset = None
            if (relationship is not None and not relationship.is_external
                    and relationship.reltype == RELATIONSHIP_TYPE.IMAGE):
                target = relationship.target_part
                asset = {
                    "relationship_id": relationship_id,
                    "package_path": str(target.partname).lstrip("/"),
                    "media_type": target.content_type,
                    "sha256": sha256(target.blob).hexdigest(),
                }
            assets[relationship_id] = asset
        asset = assets[relationship_id]
        if asset is None:
            yield locator, diagnostic("DOCX_IMAGE_RELATIONSHIP_INVALID", locator)
            continue
        yield locator, Record("document_image", locator, "", asset)


PDF_CONTENT_ERRORS = (PyPdfError, ValueError, KeyError, TypeError, NotImplementedError,
                      AttributeError, RecursionError)


def pdf_image_operators(stream, resources, reader, prefix=(), ancestors=()):
    if stream is None:
        return
    if id(stream) in ancestors or len(ancestors) >= 32:
        yield prefix, "PDF_IMAGE_FORM_RECURSION", None
        return
    try:
        operations = ContentStream(stream, reader).operations
    except PDF_CONTENT_ERRORS:
        yield prefix, "PDF_IMAGE_CONTENT_UNREADABLE", None
        return

    xobjects = resources.get("/XObject", {})
    if hasattr(xobjects, "get_object"):
        xobjects = xobjects.get_object()
    for index, (operands, operator) in enumerate(operations, 1):
        path = (*prefix, index)
        try:
            if operator == b"INLINE IMAGE":
                yield path, None, {"storage": "inline", "data": operands["data"]}
            elif operator == b"Do":
                name = operands[0]
                target = xobjects[name]
                if not isinstance(target, StreamObject):
                    raise ValueError("Invalid XObject stream")
                if target.get("/Subtype") == "/Image":
                    reference = target.indirect_reference
                    yield path, None, {
                        "storage": "xobject", "resource_name": str(name),
                        "object_number": reference.idnum if reference else None,
                        "object_generation": reference.generation if reference else None,
                        "data": target.get_data(),
                    }
                elif target.get("/Subtype") == "/Form":
                    form_resources = target["/Resources"] if "/Resources" in target else resources
                    yield from pdf_image_operators(target, form_resources, reader, path,
                                                   (*ancestors, id(stream)))
        except (*PDF_CONTENT_ERRORS, IndexError):
            yield path, "PDF_IMAGE_XOBJECT_UNREADABLE", None


def pdf_images(page, reader, location):
    try:
        content = page.get_contents()
        resources = page["/Resources"] if "/Resources" in page else {}
        index = 0
        for path, issue, asset in pdf_image_operators(content, resources, reader):
            locator = {**location, "operators": list(path)}
            if issue:
                yield locator, diagnostic(issue, locator)
                continue
            index += 1
            locator["image"] = index
            asset["sha256"] = sha256(asset.pop("data")).hexdigest()
            if asset["storage"] == "xobject" and asset["object_number"] is not None:
                try:
                    decoded = next(image.data for image in page.images
                                   if image.indirect_reference is not None
                                   and image.indirect_reference.idnum == asset["object_number"]
                                   and image.indirect_reference.generation
                                   == asset["object_generation"])
                    asset["export_sha256"] = sha256(decoded).hexdigest()
                except (StopIteration, *PDF_CONTENT_ERRORS, OSError):
                    pass
            yield locator, Record("document_image", locator, "", asset)
    except PDF_CONTENT_ERRORS:
        yield location, diagnostic("PDF_IMAGE_CONTENT_UNREADABLE", location)


def document_blocks(blob: bytes, suffix: str, *, include_images: bool = False):
    if suffix == ".txt":
        offset = 0
        for index, line in enumerate(decode(blob).splitlines(keepends=True), 1):
            if line.strip():
                yield {"line": index, "start": offset, "end": offset + len(line)}, line
            offset += len(line)
    elif suffix == ".pdf":
        reader = PdfReader(io.BytesIO(blob), strict=True)
        for index, page in enumerate(reader.pages, 1):
            location = {"page": index}
            try:
                text = page.extract_text()
            except PDF_CONTENT_ERRORS:
                yield location, diagnostic("PDF_PAGE_UNREADABLE", location)
            else:
                if not text.strip():
                    yield location, diagnostic("PDF_NO_TEXT_LAYER", location)
                else:
                    yield {**location, "start": 0, "end": len(text)}, text
            if include_images:
                yield from pdf_images(page, reader, location)
    else:
        document = Document(io.BytesIO(blob))
        paragraph = table = 0
        assets = {}
        for block in document.iter_inner_content():
            if isinstance(block, Paragraph):
                paragraph += 1
                locator = {"paragraph": paragraph}
                yield locator, block.text
                if include_images:
                    yield from docx_images(block._p, locator, document.part, assets)
            else:
                table += 1
                inventoried_cells = set()
                for row, cells in enumerate(block.rows, 1):
                    seen = set()
                    for col, cell in enumerate(cells.cells, 1):
                        if cell._tc in seen:
                            continue
                        seen.add(cell._tc)
                        locator = {"table": table, "row": row, "column": col}
                        yield locator, cell.text
                        if include_images and cell._tc not in inventoried_cells:
                            inventoried_cells.add(cell._tc)
                            yield from docx_images(cell._tc, locator, document.part, assets)


def validate_field(text: str, item: QuotedField) -> None:
    literal = re.escape(item.value)
    if (not item.value.strip()
            or not re.search(rf"(?<!\w)(?<!\d[.,]){literal}(?!\w|[.,]\d)", item.quote)):
        raise ValueError("Unverified field value")
    if item.start is None:
        start = text.find(item.quote)
        if start < 0 or text.find(item.quote, start + 1) >= 0:
            raise ValueError("Quote has no unique span")
        item.start = start
    elif not text.startswith(item.quote, item.start):
        raise ValueError("Unverified quote")


def candidates(text: str, locator: dict, llm: LLMPort, *, prompt_version=PROMPT_VERSION):
    for _ in range(2):
        try:
            response = llm.extract(text=text, schema=Extraction.model_json_schema(),
                                   prompt_version=prompt_version)
            extraction = Extraction.model_validate_json(response)
            for fact in extraction.facts:
                fields = [item for item in fact.fields.values() if item is not None]
                if not fields:
                    raise ValueError("Missing field evidence")
                for item in fields:
                    validate_field(text, item)
        except (ValidationError, ValueError, TypeError, TimeoutError, ConnectionError):
            continue
        for fact in extraction.facts:
            yield Record(
                fact.kind, locator, text,
                {"fields": fact.model_dump()["fields"], "provider_version": llm.version,
                 "prompt_version": prompt_version},
                {"fields": {key: item.value if item else None for key, item in fact.fields.items()}},
            )
        return
    yield diagnostic("UNVERIFIED_TEXT_EXTRACTION", locator, text)


def parse_document(blob: bytes, suffix: str, extract: bool, llm: LLMPort | None):
    if extract and llm is None:
        yield diagnostic("TEXT_EXTRACTOR_UNAVAILABLE", {})
    found = False
    try:
        for locator, block in document_blocks(blob, suffix, include_images=True):
            if isinstance(block, Record):
                found = True
                yield block
            elif block.strip():
                found = True
                yield Record("document_text", locator, block, {"text": block})
                if extract and llm is not None:
                    yield from candidates(block, locator, llm)
    except (PyPdfError, OpcError, BadZipFile, ValueError, XMLSyntaxError, KeyError, OSError):
        yield diagnostic("INVALID_DOCUMENT", {})
        return
    if not found:
        yield diagnostic("DOCUMENT_NO_TEXT", {})

