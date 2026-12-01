"""Evidence-backed input interpretation; no dataset names or scientific defaults."""
import csv
from collections import Counter
from io import BytesIO, StringIO
from pathlib import Path
import re
import unicodedata
from hashlib import sha256

from docx import Document
from openpyxl import load_workbook

from backend.app.parse_documents import decode, parse_document
from backend.app.parse_structures import parse_sdf
from backend.app.parsing_types import FileSettings, ParseSettings
from backend.app.matching import MatchSettings
from backend.app.discovery_questions import key as context_key, option, question_id, validate_choice

VERSION = "source-discovery-v3"
NAMESPACE = "automatic-compound-ids"
ID_HEADERS = {"compound", "compoundid", "compoundno", "compoundnumber", "compoundcode",
              "соединение", "номерсоединения", "кодсоединения", "nсоединения"}
PROPERTY_IDS = ID_HEADERS | {"id", "labcode"}
UNITS = {"nm": "nM", "нм": "nM", "um": "uM", "µm": "uM", "μm": "uM", "мкм": "uM",
         "mm": "mM", "мм": "mM", "pm": "pM", "пм": "pM"}
ORDER_BASIS = re.compile(
    r"нумераци\w*.*соответств\w*.*порядк|number\w*.*correspond\w*.*order", re.I)
UNCERTAIN_ORDER = re.compile(
    r"\bне\b|\bnot\b|\bunknown\b|\bpossibly\b|\bmight\b|\bmay\b|неизвест|предполож", re.I)
SAMPLE_HEADERS = {"sample", "sampleid", "samplecode", "batch", "batchid", "lot",
                  "образец", "кодобразца", "партия", "номерпартии"}
QUESTIONS = {
    "STRUCTURE_IDENTIFIERS_UNRESOLVED": "Как обозначены соединения в файле структур и где указано соответствие результатам?",
    "AMBIGUOUS_STRUCTURE_ID_PROPERTIES": "Какой ряд обозначений соответствует соединениям в ваших результатах?",
    "CONFLICTING_STRUCTURE_IDENTIFIERS": "Один код обозначает разные структуры. Как разделить их обозначения?",
    "MEASUREMENT_UNIT_UNRESOLVED": "В каких единицах представлены результаты этой таблицы?",
    "AMBIGUOUS_TABLE_HEADER": "Какие подписи описывают результаты этого эксперимента?",
    "RESULT_IDENTIFIERS_UNRESOLVED": "Не все обозначения найдены среди структур. Передать их на проверку связей?",
    "DOCUMENT_FACTS_REQUIRE_REVIEW": "Текстовые методики и протоколы требуют проверки фактов.",
    "AMBIGUOUS_DECIMAL_SEPARATOR": "Как записана дробная часть чисел в этих результатах?",
    "SAMPLE_SPECIFICITY_REQUIRES_REVIEW": "Эти результаты относятся к соединению или к конкретному образцу/партии?",
    "CONFLICTING_MEASUREMENT_UNITS": "Единицы в заголовке и строках различаются. Какие единицы применимы к каждому результату?",
    "CONFLICTING_ENDPOINTS": "Показатель в заголовке отличается от показателя в строках. Какой показатель измерен?",
}


def normalized(value):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", str(value or "")).casefold())


def endpoint_header(value):
    text = unicodedata.normalize("NFKC", str(value or ""))
    match = re.search(r"\b(IC50|EC50|GI50|Ki|Kd)\b", text, re.I)
    if not match:
        return None
    endpoint = {"ki": "Ki", "kd": "Kd"}.get(match[1].lower(), match[1].upper())
    tokens = re.findall(r"[a-zA-Zа-яА-Яµμ]+", text[match.end():])
    units = {UNITS[token.casefold()] for token in tokens if token.casefold() in UNITS}
    return endpoint, next(iter(units)) if len(units) == 1 else None


def spreadsheet_rows(sheet):
    rows = []
    for row in sheet.iter_rows():
        values = []
        for cell in row:
            value = cell.value
            if type(value) is int and re.fullmatch(r"0{2,}", cell.number_format):
                value = str(value).zfill(len(cell.number_format) + (value < 0))
            values.append(value)
        rows.append(values)
    return rows


def infer_plan(sources, checkpoint=lambda: None, *, answers=None):
    """sources: explicit name/blob pairs from a pinned, verified input manifest."""
    sources = list(sources)
    if len({name for name, _ in sources}) != len(sources):
        raise ValueError("Select one version per original filename")
    files, matching, evidence, issues, inventory = {}, {}, [], [], []
    documents, structures, registry = {}, {}, {}
    answers = answers or {}
    contexts = []
    hashes = {name: sha256(blob).hexdigest() for name, blob in sources}

    def issue(name, code, locator=None, *, blocking=True, options=(), excerpt=""):
        locator = locator or {}
        identifier = question_id(hashes.get(name), code, locator)
        question = {"id": identifier, "source": name, "source_sha256": hashes.get(name),
                       "code": code, "locator": locator, "excerpt": excerpt,
                       "options": list(options),
                       "blocking": blocking, "status": "REVIEW_REQUIRED",
                       "question": QUESTIONS.get(code, "Проверьте интерпретацию указанного фрагмента источника.")}
        if identifier in answers:
            answer = answers[identifier]
            choice = validate_choice(question, answer, contexts)
            evidence.append({"source": name, "locator": locator, "source_sha256": hashes.get(name),
                             "question_id": identifier, "question": question,
                             "answer": answer, "rule": "expert_interpretation"})
            if choice.get("defer"):
                question.update(blocking=False, status="DEFERRED_TO_MATCH_REVIEW")
                issues.append(question)
            return choice
        if not any(item["id"] == identifier for item in issues):
            issues.append(question)
        return None

    def context(name, locator, excerpt):
        if excerpt.strip():
            contexts.append({"id": context_key([hashes[name], locator, excerpt]), "source": name,
                             "source_sha256": hashes[name], "locator": locator, "excerpt": excerpt})

    for name, blob in sources:
        checkpoint()
        suffix = Path(name).suffix.lower()
        inventory.append({"name": name, "sha256": sha256(blob).hexdigest(), "size": len(blob)})
        files[name] = {}
        if suffix == ".docx":
            documents[name] = Document(BytesIO(blob))
            for number, paragraph in enumerate(documents[name].paragraphs, 1):
                context(name, {"paragraph": number}, paragraph.text)
        elif suffix == ".sdf":
            records = list(parse_sdf(decode(blob), FileSettings()))
            structures[name] = records
            if any(record.kind != "structure" or record.issues for record in records):
                issue(name, "INVALID_STRUCTURE_RECORDS")
        elif suffix in {".txt", ".pdf"}:
            records = list(parse_document(blob, suffix, False, None))
            for record in records:
                context(name, record.locator, record.excerpt)
                if record.issues:
                    for code in record.issues:
                        issue(name, code, record.locator)
            issue(name, "UNSTRUCTURED_FACTS_REQUIRE_REVIEW", blocking=False)

    for name, records in structures.items():
        checkpoint()
        valid = [record for record in records if record.kind == "structure"]
        all_properties = sorted({key for record in valid for key in record.raw["properties"]})
        properties = [key for key in all_properties if normalized(key) in PROPERTY_IDS]
        candidates = []
        for key in properties:
            ids = [record.raw["properties"].get(key, "").strip() for record in valid]
            if ids and all(ids) and len(ids) == len(set(ids)):
                candidates.append((key, ids))
        vectors = {tuple(ids) for _, ids in candidates}
        ids = []
        selected = None
        if len(vectors) == 1:
            key, ids = candidates[0]
            files[name] = {"sdf_id_property": key, "sdf_namespace": NAMESPACE}
            evidence.append({"source": name, "locator": {"sdf_property": key},
                             "rule": "unique_explicit_compound_property"})
        elif len(vectors) > 1:
            selected = issue(name, "AMBIGUOUS_STRUCTURE_ID_PROPERTIES", options=[
                option(f"property:{prop}", f"Обозначения {', '.join(values[:3])}", property=prop)
                for prop, values in candidates], excerpt="\n".join(
                    f"{prop}: {', '.join(values[:5])}" for prop, values in candidates))
        elif properties:
            issue(name, "INCOMPLETE_OR_NONUNIQUE_STRUCTURE_IDS")
        else:
            statements = [(doc_name, i, p.text) for doc_name, doc in documents.items()
                     for i, p in enumerate(doc.paragraphs, 1)
                     if name in p.text and ORDER_BASIS.search(p.text)]
            if statements and not any(UNCERTAIN_ORDER.search(text) for _, _, text in statements):
                doc_name, index, quote = statements[0]
                files[name] = {"sdf_namespace": NAMESPACE, "sdf_record_index_basis": quote}
                ids = [str(record.locator["sdf_index"]) for record in valid]
                evidence.append({"source": doc_name, "locator": {"paragraph": index},
                                 "quote": quote, "applies_to": name, "rule": "explicit_source_order"})
            else:
                alternatives = [(prop, [record.raw["properties"].get(prop, "").strip() for record in valid])
                                for prop in all_properties]
                selected = issue(name, "STRUCTURE_IDENTIFIERS_UNRESOLVED", options=[
                    option(f"property:{prop}", f"Обозначения {', '.join(values[:3])}", property=prop)
                    for prop, values in alternatives if all(values) and len(values) == len(set(values))])
        if selected:
            prop = selected["property"]
            ids = [record.raw["properties"][prop].strip() for record in valid]
            files[name] = {"sdf_id_property": prop, "sdf_namespace": NAMESPACE}
        for code, record in zip(ids, valid):
            graph = record.normalized["canonical_isomeric_smiles"]
            if code in registry and registry[code] != graph:
                issue(name, "CONFLICTING_STRUCTURE_IDENTIFIERS", record.locator)
            registry[code] = graph

    def table_plan(name, rows, locator, *, repeated=False):
        candidates = []
        for number, row in enumerate(rows[:100], 1):
            id_columns = [i for i, cell in enumerate(row) if normalized(cell) in ID_HEADERS]
            endpoints = [(i, endpoint_header(cell)) for i, cell in enumerate(row)
                         if endpoint_header(cell)]
            if id_columns and endpoints:
                candidates.append((number, row, id_columns, endpoints))
        if len(candidates) != 1:
            selected = issue(name, "AMBIGUOUS_TABLE_HEADER" if candidates else "TABLE_MAPPING_UNRESOLVED",
                             locator, options=[option(f"header:{row[0]}", " | ".join(map(str, row[1])),
                                                      header_row=row[0]) for row in candidates],
                             excerpt="\n".join(" | ".join(map(str, row)) for row in rows[:6]))
            if not selected:
                return None
            candidate = next(row for row in candidates if row[0] == selected["header_row"])
        else:
            candidate = candidates[0]
        header_row, header, id_columns, endpoints = candidate
        sample_scope = {}
        if any(normalized(cell) in SAMPLE_HEADERS for cell in header):
            sample_columns = [i for i, cell in enumerate(header) if normalized(cell) in {
                "sample", "sampleid", "samplecode", "образец", "кодобразца"}]
            batch_columns = [i for i, cell in enumerate(header) if normalized(cell) in {
                "batch", "batchid", "lot", "партия", "номерпартии"}]
            supported = len(sample_columns) == len(id_columns) == 1 and len(batch_columns) <= 1
            selected = issue(name, "SAMPLE_SPECIFICITY_REQUIRES_REVIEW", locator,
                             options=[option("samples", "Результаты относятся к указанным образцам и партиям")]
                             if supported else [], excerpt=" | ".join(map(str, header)))
            if not selected:
                return None
            sample_scope = {"compound_column": id_columns[0],
                            "sample_column": sample_columns[0],
                            "batch_column": batch_columns[0] if batch_columns else None}
            id_columns = sample_columns
        pairs = []
        if repeated:
            for column, details in endpoints:
                previous = [i for i in id_columns if i < column]
                if not previous:
                    issue(name, "AMBIGUOUS_RESULT_COLUMNS", locator)
                    return None
                pairs.append((previous[-1], column, details))
            if len({i for i, _, _ in pairs}) != len(pairs) or len(pairs) != len(id_columns):
                issue(name, "AMBIGUOUS_RESULT_COLUMNS", locator)
                return None
        elif len(id_columns) == 1 and len(endpoints) == 1:
            column, details = endpoints[0]
            pairs = [(id_columns[0], column, details)]
        else:
            issue(name, "MULTIPLE_RESULT_COLUMNS_REQUIRE_REVIEW", locator)
            return None
        values = [str(row[value]) for row in rows[header_row:] for _, value, _ in pairs
                  if value < len(row) and row[value] not in (None, "")]
        separators = {separator for text in values for separator in (",", ".") if separator in text}
        if len(separators) > 1:
            selected = issue(name, "AMBIGUOUS_DECIMAL_SEPARATOR", locator,
                             options=[option("comma", "Десятичная запятая", separator=","),
                                      option("point", "Десятичная точка", separator=".")],
                             excerpt="; ".join(values[:10]))
            if not selected:
                return None
            decimal = selected["separator"]
        else:
            decimal = "," if "," in separators else "."
        resolved_pairs = []
        for id_column, value_column, (endpoint, unit) in pairs:
            if unit is None:
                selected = issue(name, "MEASUREMENT_UNIT_UNRESOLVED", {**locator, "column": value_column + 1},
                                 options=[option(unit, unit, unit=unit, requires_citation=True)
                                          for unit in ("nM", "uM", "mM", "pM")],
                                 excerpt=str(header[value_column]))
                if not selected:
                    return None
                unit = selected["unit"]
            resolved_pairs.append((id_column, value_column, (endpoint, unit)))
        pairs = resolved_pairs
        unit_columns = [i for i, cell in enumerate(header)
                        if normalized(cell) in {"unit", "units", "единица", "единицы"}]
        endpoint_columns = [i for i, cell in enumerate(header)
                            if normalized(cell) in {"endpoint", "показатель"}]
        for _, _, (endpoint, unit) in pairs:
            for row in rows[header_row:]:
                if any(i < len(row) and row[i] not in (None, "")
                       and UNITS.get(str(row[i]).strip().casefold()) != unit for i in unit_columns):
                    issue(name, "CONFLICTING_MEASUREMENT_UNITS", locator)
                    return None
                if any(i < len(row) and row[i] not in (None, "")
                       and normalized(row[i]) != normalized(endpoint) for i in endpoint_columns):
                    issue(name, "CONFLICTING_ENDPOINTS", locator)
                    return None
        for id_column, _, (_, unit) in pairs:
            if unit is None:
                issue(name, "MEASUREMENT_UNIT_UNRESOLVED", locator)
                return None
            compound_column = sample_scope.get("compound_column", id_column)
            codes = {str(row[compound_column]).strip() for row in rows[header_row:]
                     if compound_column < len(row) and row[compound_column] not in (None, "")}
            if not codes or codes - registry.keys():
                issue(name, "RESULT_IDENTIFIERS_UNRESOLVED", locator,
                      options=[option("match_review", "Передать неизвестные обозначения на проверку связей", defer=True)]
                      if registry and not sample_scope else [], excerpt=", ".join(sorted(codes - registry.keys())))
        evidence.append({"source": name, "locator": {**locator, "row": header_row},
                         "header": [str(cell or "") for cell in header], "rule": "explicit_result_header"})
        return header_row, header, pairs, decimal, sample_scope

    for name, blob in sources:
        checkpoint()
        suffix = Path(name).suffix.lower()
        if suffix == ".docx":
            doc = documents[name]
            tables, table_roles = [], {}
            for number, table in enumerate(doc.tables, 1):
                rows = [[cell.text for cell in row.cells] for row in table.rows]
                found = table_plan(name, rows, {"table": number}, repeated=True)
                if found is None:
                    continue
                header_row, _, pairs, decimal, scope = found
                table_roles[number] = "result_for_sample" if scope else "result_for_compound"
                for endpoint, unit in sorted({details for _, _, details in pairs}):
                    tables.append({"table": number, "header_rows": header_row,
                                   "column_pairs": [[i + 1, j + 1] for i, j, details in pairs
                                                    if details == (endpoint, unit)],
                                   "namespace": f"samples:{hashes[name][:16]}" if scope else NAMESPACE,
                                   "unit": unit, "decimal_separator": decimal,
                                   "register_samples": bool(scope),
                                   "compound_column": scope["compound_column"] + 1 if scope else None,
                                   "batch_column": scope["batch_column"] + 1
                                   if scope and scope["batch_column"] is not None else None,
                                   "assay": {"endpoint": endpoint, "assay_id":
                                             f"{sha256(blob).hexdigest()[:16]}:table-{number}:{endpoint}"},
                                   # A document's paragraphs may describe several assays or synthesis.
                                   # Inventory preserves them; protocol linkage needs separate evidence.
                                   "protocol_paragraphs": []})
            if tables:
                files[name] = {"document_result_tables": tables}
                matching[name] = {"tables": table_roles, "compound_namespace": NAMESPACE,
                                  "role": next(iter(set(table_roles.values())))
                                  if len(set(table_roles.values())) == 1 else None}
            issue(name, "DOCUMENT_FACTS_REQUIRE_REVIEW", blocking=False)
        elif suffix in {".xlsx", ".csv"}:
            if suffix == ".xlsx":
                book = load_workbook(BytesIO(blob), read_only=True, data_only=False)
                try:
                    sheets = {sheet.title: spreadsheet_rows(sheet) for sheet in book}
                finally:
                    book.close()
            else:
                text = decode(blob)
                alternatives = []
                for delimiter in (",", ";", "\t"):
                    rows = list(csv.reader(StringIO(text), delimiter=delimiter))
                    if any(len(row) > 1 and any(normalized(cell) in ID_HEADERS for cell in row)
                           for row in rows[:100]):
                        alternatives.append((delimiter, rows))
                if len(alternatives) != 1:
                    issue(name, "CSV_DELIMITER_UNRESOLVED")
                    continue
                delimiter, rows = alternatives[0]
                sheets = {None: rows}
            settings, roles = {}, {}
            for sheet, rows in sheets.items():
                location = {"sheet": sheet} if sheet is not None else {}
                found = table_plan(name, rows, location)
                if found is None:
                    continue
                number, header, pairs, decimal, scope = found
                i, j, (endpoint, unit) = pairs[0]
                if len(set(map(str, header))) != len(header):
                    issue(name, "DUPLICATE_TABLE_HEADERS", location)
                    continue
                columns = {"id": str(header[i]), "value": str(header[j])}
                if scope:
                    columns["compound_id"] = str(header[scope["compound_column"]])
                    if scope["batch_column"] is not None:
                        columns["batch"] = str(header[scope["batch_column"]])
                for field in ("target", "method", "species", "cell_line", "assay_id"):
                    indices = [k for k, cell in enumerate(header) if normalized(cell) == normalized(field)]
                    if len(indices) == 1:
                        columns[field] = str(header[indices[0]])
                config = {"header_row": number, "columns": columns,
                          "namespace": f"samples:{hashes[name][:16]}" if scope else NAMESPACE,
                          "register_samples": bool(scope),
                          "default_unit": unit, "target_unit": unit, "decimal_separator": decimal,
                          "assay": {"endpoint": endpoint,
                                    "assay_id": f"{sha256(blob).hexdigest()[:16]}:{sheet or 'csv'}:{endpoint}"}}
                if sheet is None:
                    config["delimiter"] = delimiter
                    files[name] = {"table": config}
                    roles[None] = "result_for_sample" if scope else "result_for_compound"
                else:
                    settings[sheet] = config
                    roles[sheet] = "result_for_sample" if scope else "result_for_compound"
            if suffix == ".xlsx":
                files[name] = {"sheets": settings}
                matching[name] = {"sheets": roles, "compound_namespace": NAMESPACE}
            else:
                matching[name] = {"role": roles.get(None, "result_for_compound"), "compound_namespace": NAMESPACE}
        elif suffix not in {".sdf", ".txt", ".pdf"}:
            issue(name, "UNSUPPORTED_SOURCE_FORMAT")
    if not structures:
        issue("", "NO_STRUCTURES")
    for name, _ in sources:
        if Path(name).suffix.lower() in {".txt", ".docx", ".pdf"}:
            files[name].update(auto_extract=True, auto_compound_namespace=NAMESPACE)
    parsing = ParseSettings.model_validate({"files": files}).model_dump(mode="json")
    matching = MatchSettings.model_validate({"files": matching}).model_dump(mode="json")
    return {"version": VERSION, "status": "NEEDS_REVIEW" if any(i["blocking"] for i in issues)
            else "READY_FOR_EXTRACTION", "inputs": inventory, "parsing": parsing,
            "matching": matching, "evidence": evidence, "issues": issues,
            "review_contexts": contexts,
            "inventory_counts": dict(Counter(Path(name).suffix.lower() for name, _ in sources))}
