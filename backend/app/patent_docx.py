import json
from base64 import b64decode
from dataclasses import dataclass, replace
from io import BytesIO
from itertools import count

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.image.exceptions import (
    InvalidImageStreamError, UnexpectedEndOfFileError, UnrecognizedImageError,
)
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from docx.table import Table
from docx.text.paragraph import Paragraph

from backend.app.domain import Problem
from backend.app.patent_export_types import STAGE, SynthesisExportIssue
from backend.app.patent_final_checks import PLACEHOLDER
from backend.app.patent_generation import CAPTIONS, definition_text

DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
LABELS = {
    "en": ("Patent application draft", "Compound", "Assay", "Source result", "Normalized result",
           "Category", "Field", "Value",
           {"ASSIGNED": "", "NO_PROFILE": "No profile", "INDETERMINATE": "Indeterminate",
            "NO_NUMERIC_RESULT": "No numeric result"}),
    "ru": ("Проект патентной заявки", "Соединение", "Исследование", "Исходный результат",
           "Нормализованный результат", "Категория", "Поле", "Значение",
           {"ASSIGNED": "", "NO_PROFILE": "Без профиля", "INDETERMINATE": "Не определена",
            "NO_NUMERIC_RESULT": "Нет числового результата"}),
}
COMPOUND_PLURAL = {"en": "Compounds", "ru": "Соединения"}
SAMPLE_LABELS = {
    "en": ("Batch", "Form", "Purity", "Replicate"),
    "ru": ("Партия", "Форма", "Чистота", "Повтор"),
}
ASSAY_FIELDS = ("assay_id", "endpoint", "target", "method", "conditions", "species",
                "cell_line", "protocol_ref")


@dataclass(frozen=True)
class Text:
    value: str
    style: str = "Normal"
    source: dict | None = None
    bookmark: int | None = None
    target: int | None = None


@dataclass(frozen=True)
class Grid:
    rows: list[list[str]]
    column_widths_cm: tuple[float, ...] = ()


@dataclass(frozen=True)
class Figure:
    caption: str
    png: bytes
    source: dict | None = None


def scalar(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def join_values(*items) -> str:
    return " · ".join(scalar(item) for item in items if item is not None and item != "")


def assay_text(assay: dict) -> str:
    return join_values(*(assay.get(key) for key in ASSAY_FIELDS))


def activity_cells(row: dict, categories: dict, language: str) -> list[str]:
    measurement = row.get("measurement") or {}
    qualifier = measurement.get("qualifier")
    value = measurement.get("normalized_value")
    if value is None:
        normalized = ""
    elif qualifier == "RANGE":
        normalized = f"{value}–{measurement['normalized_upper']}"
    else:
        normalized = f"{qualifier if qualifier not in (None, '=') else ''}{value}"
    sample_context = [f"{label} {scalar(row[key])}"
                      for label, key in zip(SAMPLE_LABELS[language], (
                          "batch", "sample_form", "sample_purity", "replicate",
                      ), strict=True) if row.get(key) is not None and row[key] != ""]
    return [
        "\n".join([str(row["patent_number"]), *sample_context]),
        assay_text(row["assay"]),
        " ".join(filter(None, (scalar(row.get("raw_value")), scalar(row.get("raw_unit"))))),
        " ".join(filter(None, (normalized, scalar(measurement.get("normalized_unit")))))
        if normalized else "",
        row["category"]["label"] or categories[row["category"]["status"]],
    ]


def document_content(payload: dict, language: str, stages: dict | None = None,
                     dependencies: dict | None = None):
    title, compound, assay, raw, norm, category, field, value, categories = LABELS[language]
    claims = {claim["id"]: claim for claim in payload["claims"]}
    remaining = dict(stages or {})
    dependencies = dependencies or {}
    producers = {producer for refs in dependencies.values() for _, producer in refs}
    targets = {origin["record_id"]: (number, stage["label"])
               for number, (stage, origin, _) in enumerate(remaining.values(), 1)
               if origin["record_id"] in producers}
    scheme_numbers = count(1)
    yield Text(payload.get("document_title", title), "Title")
    for section in payload["sections"]:
        yield Text(section["name"], "Heading 1")
        for block in section["blocks"]:
            match block["kind"]:
                case "source_disclosure":
                    yield Text(block["caption"], "Heading 2")
                    yield Text(f"Source: {block['source_name']}. Original source order is retained.")
                    for item in block["items"]:
                        source = {"source_locator": item["locator"], "block_id": block["id"]}
                        if item["kind"] == "text":
                            yield Text(item["text"], source=source)
                        else:
                            yield Figure(f"Source scheme {next(scheme_numbers)}",
                                         b64decode(item["image_png"], validate=True), source)
                case "prose" | "abstract":
                    yield Text(block["text"], source={"block_id": block["id"]})
                case "formula" | "compound" as kind:
                    caption = (block["definition"]["caption"] if kind == "formula"
                               else block["caption"])
                    yield Figure(caption, b64decode(block["image_png"], validate=True))
                    if kind == "formula":
                        definition = block["definition"]
                        if "group_kinds" in definition:
                            captions = CAPTIONS[language]
                            yield Text(definition_text(definition, captions, list_permitted=False))
                            yield Text(captions["permitted"], "Heading 2")
                            ports = [*definition.get("atom_positions", {}),
                                     *definition["group_ports"]]
                            combinations = (definition["permitted_combinations"]
                                            if definition["permitted_combinations"] is not None
                                            else definition["stereo_reference_combinations"])
                            yield Grid([ports, *[[row[port] for port in ports]
                                                 for row in combinations]])
                        else:
                            yield Text(block["text"])
                    else:
                        yield Text(block["smiles"])
                        for fact_id, record in zip(block["fact_ids"][1:], block["records"], strict=True):
                            if fact_id in remaining:
                                stage, source, schemes = remaining.pop(fact_id)
                                if section["name"] != source["section"] or block["id"] != source["block_id"]:
                                    raise SynthesisExportIssue(
                                        "SYNTHESIS_STAGE_WRONG_BLOCK",
                                        "Place the confirmed stage in its compound example.", source,
                                    )
                                record_id = source["record_id"]
                                target = targets.get(record_id)
                                yield Text(stage["label"], "Heading 3", source,
                                           bookmark=target[0] if target else None)
                                for material, producer in dependencies.get(record_id, ()):
                                    bookmark, producer_label = targets[producer]
                                    message = (f"Получение материала {material} — {producer_label}"
                                               if language == "ru"
                                               else f"Preparation of {material} — {producer_label}")
                                    yield Text(message, source={
                                        **source, "material_id": material,
                                        "producer_record_id": producer,
                                    }, target=bookmark)
                                for item in stage["fragments"]:
                                    yield Text(item["text"], source={
                                        **source, "source_locator": item["locator"],
                                    })
                                if stage["characterization"]:
                                    label = "Характеризация" if language == "ru" else "Characterization"
                                    yield Text(label, "Heading 4", source)
                                    for item in stage["characterization"]:
                                        yield Text(item["text"], source={
                                            **source, "source_locator": item["locator"],
                                        })
                                for location, image in schemes:
                                    label = "Схема" if language == "ru" else "Scheme"
                                    yield Figure(f"{label} {next(scheme_numbers)}", image, location)
                                continue
                            for key, heading in (("procedure_text", "Preparation"),
                                                 ("analytical_text", "Characterization")):
                                if record.get(key):
                                    yield Text(heading, "Heading 2")
                                    for paragraph in record[key].split("\n\n"):
                                        yield Text(paragraph)
                            linked_fields = sorted(set(record) - {
                                "procedure_text", "analytical_text", "source_reference",
                                "procedure_scope",
                            })
                            if linked_fields:
                                yield Grid([[field, value], *[[key, scalar(record[key])]
                                                             for key in linked_fields]])
                case "compound_index":
                    numbers = ", ".join(map(str, block["patent_numbers"]))
                    label = COMPOUND_PLURAL[language] if len(block["patent_numbers"]) > 1 else compound
                    yield Text(f"{label} {numbers}.")
                case "assay_context":
                    yield Text(CAPTIONS[language]["bio"], "Heading 2")
                    for item in block["assays"]:
                        yield Text(assay_text(item))
                case "assay_protocols":
                    yield Text(block["caption"], "Heading 2")
                    for item in block["assays"]:
                        yield Text(item.get("assay_id") or assay_text(item), "Heading 2")
                        for paragraph in item["protocol_description"].split("\n\n"):
                            yield Text(paragraph)
                case "activity_table":
                    yield Text(block["caption"], "Heading 2")
                    yield Grid([[compound, assay, raw, norm, category],
                                *[activity_cells(row, categories, language) for row in block["rows"]]],
                               (2.2, 7.1, 2.4, 2.7, 1.6))
                case "external_quote":
                    citation = block["citation"]
                    yield Text(citation["quote"])
                    yield Text(join_values(*(citation[key] for key in (
                        "document", "version", "locator", "source",
                    ))))
                case "claim":
                    claim = claims[block["claim_id"]]
                    yield Text(f"{claim['number']}. {claim['text']}")
                case _:
                    raise ValueError("Unknown document block type")
    if remaining:
        _, source, _ = next(iter(remaining.values()))
        raise SynthesisExportIssue("SYNTHESIS_STAGE_NOT_PLANNED",
                                   "Include the confirmed stage in the draft example.", source)


def template(language: str, title: str | None = None):
    doc = Document()
    doc.core_properties.title = title or LABELS[language][0]
    doc.core_properties.author = ""
    doc.core_properties.language = language
    page = doc.sections[0]
    page.page_width, page.page_height = Cm(21), Cm(29.7)
    page.top_margin = page.bottom_margin = Cm(2.5)
    page.left_margin = page.right_margin = Cm(2.5)
    page.footer_distance = Cm(2.1)
    footer = page.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    page_number = OxmlElement("w:fldSimple")
    page_number.set(qn("w:instr"), "PAGE")
    footer._p.append(page_number)
    for name, size in (("Normal", 12), ("Title", 19), ("Heading 1", 14),
                       ("Heading 2", 12), ("Heading 3", 12), ("Heading 4", 12),
                       ("Caption", 12), ("Footer", 12)):
        style = doc.styles[name]
        style.paragraph_format.line_spacing = 1.5
        style.font.name = "Times New Roman"
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor(0, 0, 0)
        fonts = style.element.rPr.rFonts
        for theme in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
            fonts.attrib.pop(qn(f"w:{theme}"), None)
    title = doc.styles["Title"].element
    for border in title.xpath("./w:pPr/w:pBdr"):
        border.getparent().remove(border)
    return doc


def bookmark_name(number: int) -> str:
    return f"SynthesisStage_{number}"


def add_content(doc, content):
    for item in content:
        match item:
            case Text():
                paragraph = doc.add_paragraph(style=item.style)
                if item.bookmark is not None:
                    start = OxmlElement("w:bookmarkStart")
                    start.set(qn("w:id"), str(item.bookmark))
                    start.set(qn("w:name"), bookmark_name(item.bookmark))
                    paragraph._p.append(start)
                run = paragraph.add_run(item.value)
                if item.bookmark is not None:
                    end = OxmlElement("w:bookmarkEnd")
                    end.set(qn("w:id"), str(item.bookmark))
                    paragraph._p.append(end)
                if item.target is not None:
                    link = OxmlElement("w:hyperlink")
                    link.set(qn("w:anchor"), bookmark_name(item.target))
                    run.underline = True
                    link.append(run._r)
                    paragraph._p.append(link)
                if item.style == "Heading 1" and item.value in {"CLAIMS", "ABSTRACT"}:
                    paragraph.paragraph_format.page_break_before = True
            case Grid():
                table = doc.add_table(rows=0, cols=len(item.rows[0]), style="Table Grid")
                if item.column_widths_cm:
                    table.autofit = False
                    for column, width in zip(table.columns, item.column_widths_cm, strict=True):
                        column.width = Cm(width)
                for index, values in enumerate(item.rows):
                    row = table.add_row()
                    for cell, value in zip(row.cells, values, strict=True):
                        cell.text = value
                        for run in cell.paragraphs[0].runs:
                            run.bold = index == 0
                    if index == 0:
                        row._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
            case Figure():
                paragraph = doc.add_paragraph()
                paragraph.paragraph_format.keep_with_next = True
                paragraph.paragraph_format.space_before = Pt(7)
                try:
                    image = paragraph.add_run().add_picture(
                        BytesIO(item.png), width=None if item.source else Cm(5.8),
                    )
                except (InvalidImageStreamError, UnexpectedEndOfFileError, UnrecognizedImageError) as exc:
                    if item.source:
                        raise SynthesisExportIssue("SYNTHESIS_SCHEME_UNSUPPORTED",
                                                   "Provide a Word-compatible scheme image.",
                                                   item.source) from exc
                    raise ValueError("Image cannot be embedded") from exc
                if item.source:
                    scale = min(1, Cm(15) / image.width, Cm(17) / image.height)
                    if scale < 1:
                        image.width = int(image.width * scale)
                        image.height = int(image.height * scale)
                image._inline.docPr.set("descr", item.caption)
                caption = doc.add_paragraph(item.caption, style="Caption")
                caption.paragraph_format.keep_with_next = not item.source


def verify_content(doc, expected):
    body = list(doc.iter_inner_content())
    index = 0
    for item in expected:
        match item:
            case Text():
                paragraph = body[index] if index < len(body) else None
                if (not isinstance(paragraph, Paragraph) or paragraph.style.name != item.style
                        or paragraph.text != item.value):
                    if item.source:
                        raise SynthesisExportIssue("DOCX_SYNTHESIS_STAGE_MISMATCH",
                                                   "Restore the confirmed stage content.", item.source)
                    raise ValueError("Paragraph differs")
                if item.target is not None:
                    links = paragraph._p.xpath("./w:hyperlink")
                    if ([link.get(qn("w:anchor")) for link in links] != [bookmark_name(item.target)]
                            or links[0].get(qn("r:id")) is not None):
                        raise SynthesisExportIssue("DOCX_SYNTHESIS_REFERENCE_MISMATCH",
                                                   "Restore the link to the producing stage.",
                                                   item.source)
                if item.bookmark is not None:
                    starts = paragraph._p.xpath("./w:bookmarkStart")
                    ends = paragraph._p.xpath("./w:bookmarkEnd")
                    if ([(node.get(qn("w:id")), node.get(qn("w:name"))) for node in starts]
                            != [(str(item.bookmark), bookmark_name(item.bookmark))]
                            or [node.get(qn("w:id")) for node in ends] != [str(item.bookmark)]):
                        raise SynthesisExportIssue("DOCX_SYNTHESIS_BOOKMARK_MISMATCH",
                                                   "Restore the anchor of the producing stage.",
                                                   item.source)
            case Grid():
                table = body[index]
                if (not isinstance(table, Table)
                        or [[cell.text for cell in row.cells] for row in table.rows] != item.rows):
                    raise ValueError("Table differs")
            case Figure():
                elements = body[index:index + 2]
                paragraph, caption = elements if len(elements) == 2 else (None, None)
                images = paragraph._p.xpath(".//a:blip") if isinstance(paragraph, Paragraph) else []
                part = doc.part.related_parts.get(images[0].get(qn("r:embed"))) if images else None
                if (len(images) != 1
                        or part is None or part.blob != item.png
                        or not isinstance(caption, Paragraph)
                        or caption.style.name != "Caption" or caption.text != item.caption):
                    if item.source:
                        raise SynthesisExportIssue("DOCX_SYNTHESIS_SCHEME_MISMATCH",
                                                   "Restore the confirmed scheme at its stage.",
                                                   item.source)
                    raise ValueError("Figure or caption differs")
                index += 1
        index += 1
    if index != len(body):
        raise ValueError("Unexpected document content")
    if len(doc.inline_shapes) != sum(isinstance(item, Figure) for item in expected):
        raise ValueError("Image count differs")


def assemble_docx(payload: dict, language: str, *, stages: dict | None = None,
                  dependencies: dict | None = None, text_transform=None) -> bytes:
    content = list(document_content(payload, language, stages, dependencies))
    if text_transform is not None:
        content = [replace(item, value=text_transform(item.value)) if isinstance(item, Text)
                   else replace(item, rows=[[text_transform(value) for value in row] for row in item.rows])
                   if isinstance(item, Grid) else replace(item, caption=text_transform(item.caption))
                   for item in content]
    for item in content:
        if isinstance(item, Grid):
            strings = (value for row in item.rows for value in row)
        else:
            strings = (item.value if isinstance(item, Text) else item.caption,)
        if any(PLACEHOLDER.search(value) for value in strings):
            raise Problem("UNRESOLVED_PLACEHOLDER", "Resolve the placeholder in the draft content",
                          422, stage=STAGE)
    try:
        title = payload.get("document_title")
        doc = template(language, text_transform(title) if text_transform and title else title)
        add_content(doc, content)
        stream = BytesIO()
        doc.save(stream)
        verify_content(Document(BytesIO(stream.getvalue())), content)
        return stream.getvalue()
    except (AttributeError, IndexError, KeyError, ValueError) as exc:
        raise Problem("DOCX_VERIFICATION_FAILED", "Could not assemble and reopen the draft document",
                      422, stage=STAGE) from exc
