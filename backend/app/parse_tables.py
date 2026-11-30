import csv
import io
import re
from datetime import date, time, timedelta
from decimal import Decimal, DecimalException, localcontext
from math import isfinite
from zipfile import BadZipFile

import pint
from defusedxml.common import DefusedXmlException
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException

from backend.app.parsing_types import FileSettings, Record, TableSettings, diagnostic, identifier

UNITS = pint.UnitRegistry(non_int_type=Decimal)
NUMBER = r"[+-]?(?:\d+(?:[.,]\d+)?|[.,]\d+)(?:[eE][+-]?\d+)?"
VALUE = re.compile(rf"\s*(<=|>=|[<>=≤≥])?\s*({NUMBER})(?:\s*(?:[-–—]|\.\.)\s*({NUMBER}))?\s*")
UNIT = re.compile(r"[a-zA-Zµμ%][a-zA-Zµμ%0-9 /^*·-]{0,79}")


def measurement(value, unit, config: TableSettings):
    unit = unit if unit is not None and str(unit).strip() else config.default_unit
    result = {"qualifier": "MISSING", "value": None, "upper": None, "unit": unit,
              "normalized_value": None, "normalized_upper": None, "normalized_unit": None}
    if value is None or not str(value).strip():
        return result, None
    if str(value).strip().casefold() in {"nd", "n.d."}:
        return {**result, "qualifier": "ND"}, None
    match = VALUE.fullmatch(str(value))
    if not match:
        return result, "INVALID_VALUE"
    qualifier, lower, upper = match.groups()
    separator = config.decimal_separator if isinstance(value, str) else "."
    unexpected = "," if separator == "." else "."
    if any(unexpected in token for token in (lower, upper or "")):
        return result, "INVALID_VALUE"
    try:
        first = Decimal(lower.replace(separator, "."))
        last = Decimal(upper.replace(separator, ".")) if upper is not None else None
        if last is not None and (last < first or qualifier):
            return result, "INVALID_RANGE"
    except DecimalException:
        return result, "INVALID_VALUE"
    qualifier = {"≤": "<=", "≥": ">="}.get(qualifier, qualifier)
    result.update(value=str(first), upper=str(last) if last is not None else None,
                  qualifier="RANGE" if last is not None else qualifier or "=")
    target = config.target_unit
    if target is None:
        return {**result, "normalized_value": result["value"],
                "normalized_upper": result["upper"], "normalized_unit": unit}, None
    if unit is None:
        return result, "MISSING_UNIT"
    source, target = str(unit).strip(), target.strip()
    if not UNIT.fullmatch(source) or not UNIT.fullmatch(target):
        return result, "INVALID_UNIT"
    try:
        with localcontext() as context:
            context.prec = max(34, len(lower), len(upper or "")) + 16
            origin, destination = UNITS.Unit(source), UNITS.Unit(target)
            first = UNITS.Quantity(first, origin).to(destination).magnitude
            if last is not None:
                last = UNITS.Quantity(last, origin).to(destination).magnitude
    except (pint.PintError, ValueError, TypeError, DecimalException, ZeroDivisionError):
        return result, "INCOMPATIBLE_OR_UNKNOWN_UNIT"
    return {**result, "normalized_value": str(first), "normalized_unit": target,
            "normalized_upper": str(last) if last is not None else None}, None


def table_records(rows, config, location):
    header = None
    indices = {}
    count = 0
    for number, cells, extra in rows:
        locator = {**location, "row": number, **{
            key: value for key, value in extra.items() if key != "raw_excerpt"
        }}
        if number < config.header_row:
            continue
        if number == config.header_row:
            header = ["" if cell["value"] is None else str(cell["value"]) for cell in cells]
            if not any(name.strip() for name in header):
                yield diagnostic("EMPTY_HEADER", locator)
                return
            for logical, source in config.columns.items():
                matches = [index for index, name in enumerate(header) if name == source]
                if len(matches) != 1:
                    yield diagnostic("UNRESOLVED_COLUMN", {**locator, "column": source}, source)
                else:
                    indices[logical] = matches[0]
            continue
        if not any(cell["value"] not in (None, "") or cell.get("formula") for cell in cells):
            continue
        issues = []
        if len(cells) != len(header) and "sheet" not in location:
            issues.append("ROW_WIDTH_MISMATCH")
        if any(cell.get("formula") and cell["value"] is None for cell in cells):
            issues.append("FORMULA_CACHE_MISSING")
        if any(cell.get("error") for cell in cells):
            issues.append("EXCEL_CELL_ERROR")
        if len(indices) != len(config.columns):
            issues.append("UNRESOLVED_COLUMN")
        for column, cell in enumerate(cells):
            cell["header"] = header[column] if column < len(header) else None
        values = {**config.assay, **{key: cells[index]["value"]
                  if index < len(cells) and not cells[index].get("error") else None
                  for key, index in indices.items()}}
        normalized = {"fields": values}
        if config.register_samples:
            # Numeric spreadsheet codes use their stored display format, never float coercion.
            for logical in ("compound_id", "batch"):
                value = values.get(logical)
                if type(value) is int:
                    number_format = cells[indices[logical]].get("number_format", "")
                    values[logical] = str(value).zfill(len(number_format) + (value < 0)) \
                        if re.fullmatch(r"0{2,}", number_format) else str(value)
        if "id" in values:
            value = values["id"]
            identity = identifier(value, config.namespace)
            if isinstance(value, int) and not isinstance(value, bool):
                number_format = cells[indices["id"]].get("number_format", "")
                if re.fullmatch(r"0{2,}", number_format):
                    width = len(number_format) + (value < 0)
                    identity["value"] = str(value).zfill(width)
            normalized["identifier"] = identity
        if "value" in values:
            measured, issue = measurement(values["value"], values.get("unit"), config)
            normalized["measurement"] = measured
            if issue:
                issues.append(issue)
        count += 1
        excerpt = extra.get("raw_excerpt")
        if excerpt is None:
            excerpt = "\t".join(str(cell.get("formula") or
                                    ("" if cell["value"] is None else cell["value"]))
                                for cell in cells)
        if config.register_samples:
            yield Record("sample", locator, excerpt, {"cells": cells}, {
                "identifier": normalized.get("identifier"),
                "fields": {key: values.get(key) for key in ("id", "compound_id", "batch")},
            }, tuple(code for code in issues if code in {
                "FORMULA_CACHE_MISSING", "EXCEL_CELL_ERROR", "UNRESOLVED_COLUMN", "ROW_WIDTH_MISMATCH"}))
        yield Record("table_row", locator, excerpt, {"cells": cells}, normalized, tuple(issues))
    if header is None:
        yield diagnostic("HEADER_NOT_FOUND", {**location, "row": config.header_row})
    elif not count:
        yield diagnostic("NO_DATA_ROWS", location)


def csv_rows(text, delimiter):
    stream = io.StringIO(text, newline="")
    reader = csv.reader(stream, delimiter=delimiter, strict=True)
    previous = offset = 0
    for number, row in enumerate(reader, 1):
        cells = [{"cell": f"{get_column_letter(index)}{number}", "value": value}
                 for index, value in enumerate(row, 1)]
        end = stream.tell()
        yield number, cells, {"line_start": previous + 1, "line_end": reader.line_num,
                              "raw_excerpt": text[offset:end]}
        previous, offset = reader.line_num, end


def parse_csv(text, config):
    candidates = []
    for delimiter in [config.delimiter] if config.delimiter else [",", ";", "\t"]:
        try:
            row = next((cells for number, cells, _ in csv_rows(text, delimiter)
                        if number == config.header_row), [])
        except (csv.Error, ValueError):
            continue
        if len(row) >= 2 or (config.delimiter and row):
            headers = [cell["value"] for cell in row]
            matches = sum(name in headers for name in config.columns.values())
            candidates.append((matches, len(row), delimiter))
    candidates.sort(reverse=True)
    if not candidates or (len(candidates) > 1 and candidates[0][:2] == candidates[1][:2]):
        yield diagnostic("CSV_DIALECT_UNRESOLVED", {"row": config.header_row})
        return
    try:
        yield from table_records(csv_rows(text, candidates[0][2]), config, {})
    except (csv.Error, ValueError):
        yield diagnostic("INVALID_CSV_ROW", {})


def excel_rows(formulas, cached):
    formulas.reset_dimensions()
    cached.reset_dimensions()
    for number, (left, right) in enumerate(zip(formulas.rows, cached.rows, strict=True), 1):
        if number > 1048576 or len(left) > 16384:
            raise ValueError("Invalid worksheet dimensions")
        cells = []
        for index, (cell, evaluated) in enumerate(zip(left, right, strict=True), 1):
            formula = getattr(cell, "data_type", None) == "f"
            selected = evaluated if formula else cell
            value = selected.value
            if isinstance(value, (date, time)):
                value = value.isoformat()
            elif isinstance(value, timedelta):
                value = str(value)
            item = {"cell": f"{get_column_letter(index)}{number}", "value": value}
            if getattr(selected, "data_type", None) == "e":
                item["error"] = True
            if isinstance(value, float) and not isfinite(value):
                item.update(value=str(value), error=True)
            number_format = getattr(cell, "number_format", None)
            if number_format not in (None, "General"):
                item["number_format"] = number_format
            if formula:
                expression = cell.value
                item["formula"] = expression if isinstance(expression, str) else {
                    "type": type(expression).__name__, **dict(expression),
                    "text": getattr(expression, "text", None),
                }
            cells.append(item)
        yield number, cells, {}


def parse_xlsx(blob: bytes, config: FileSettings):
    options = {"read_only": True, "keep_links": False}
    formulas = cached = None
    try:
        formulas = load_workbook(io.BytesIO(blob), data_only=False, **options)
        cached = load_workbook(io.BytesIO(blob), data_only=True, **options)
        if not formulas.worksheets:
            yield diagnostic("NO_WORKSHEETS", {})
        for missing in sorted(config.sheets.keys() - set(formulas.sheetnames)):
            yield diagnostic("SHEET_NOT_FOUND", {"sheet": missing})
        for sheet in formulas.worksheets:
            rows = excel_rows(sheet, cached[sheet.title])
            try:
                yield from table_records(rows, config.sheets.get(sheet.title, config.table),
                                         {"sheet": sheet.title})
            except (ValueError, TypeError, DefusedXmlException):
                yield diagnostic("INVALID_WORKSHEET", {"sheet": sheet.title})
    except (ValueError, KeyError, OSError, BadZipFile, InvalidFileException, DefusedXmlException):
        yield diagnostic("INVALID_WORKBOOK", {})
    finally:
        if formulas is not None:
            formulas.close()
        if cached is not None:
            cached.close()

