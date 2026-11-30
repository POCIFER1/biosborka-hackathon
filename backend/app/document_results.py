"""Explicit repeated-column DOCX adapters with original cell provenance."""
from io import BytesIO

from docx import Document

from backend.app.parsing_types import Record, TableSettings, diagnostic, identifier
from backend.app.parse_tables import measurement


def document_results(blob, tables):
    document = Document(BytesIO(blob))
    for settings in tables:
        if settings.table > len(document.tables):
            yield diagnostic("RESULT_TABLE_NOT_FOUND", {"table": settings.table})
            continue
        table = document.tables[settings.table - 1]
        protocol = []
        for number in settings.protocol_paragraphs:
            if number > len(document.paragraphs):
                yield diagnostic("PROTOCOL_PARAGRAPH_NOT_FOUND", {"paragraph": number})
                return
            protocol.append(document.paragraphs[number - 1].text)
        for number, row in enumerate(table.rows, 1):
            if number <= settings.header_rows:
                continue
            for id_column, value_column in settings.column_pairs:
                location = {"table": settings.table, "row": number, "column": value_column}
                if max(id_column, value_column, settings.compound_column or 0,
                       settings.batch_column or 0) > len(row.cells):
                    yield diagnostic("RESULT_COLUMN_NOT_FOUND", location)
                    continue
                raw_id = row.cells[id_column - 1].text
                raw_value = row.cells[value_column - 1].text
                if not raw_id.strip() and not raw_value.strip():
                    continue
                measured, error = measurement(raw_value, settings.unit, TableSettings(
                    decimal_separator=settings.decimal_separator, target_unit=settings.unit))
                fields = {"id": raw_id, "value": raw_value, "unit": settings.unit,
                          **settings.assay,
                          "protocol_description": "\n\n".join(protocol),
                          "protocol_ref": f"DOCX paragraphs {settings.protocol_paragraphs}"}
                if settings.register_samples:
                    fields["compound_id"] = row.cells[settings.compound_column - 1].text
                    fields["batch"] = row.cells[settings.batch_column - 1].text if settings.batch_column else None
                    yield Record("sample", {"table": settings.table, "row": number,
                                            "column": id_column}, raw_id, {
                        "compound_locator": {**location, "column": settings.compound_column},
                    }, {"identifier": identifier(raw_id, settings.namespace),
                        "fields": {key: fields.get(key) for key in ("id", "compound_id", "batch")}})
                errors = [error] if error else []
                if not raw_id.strip():
                    errors.append("RESULT_COMPOUND_ID_MISSING")
                yield Record("table_row", location, raw_value, {
                    "identifier_locator": {**location, "column": id_column},
                    "identifier_value": raw_id, "value": raw_value,
                    "protocol_paragraphs": settings.protocol_paragraphs,
                }, {"identifier": identifier(raw_id, settings.namespace), "fields": fields,
                    "measurement": measured}, tuple(errors))
