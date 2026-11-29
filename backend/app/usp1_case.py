"""Import and export the five-file USP1 case through the application pipeline."""

import argparse
import csv
import json
import os
import re
from collections import Counter
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from rdkit import Chem
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from backend.app.api import create_app
from backend.app.chemical_analysis import AnalysisWorker
from backend.app.markush import MarkushWorker
from backend.app.markush_validation import MarkushValidationWorker
from backend.app.match_structures import exact_graph
from backend.app.matching import MatchWorker
from backend.app.parse_documents import document_blocks
from backend.app.parsing import ParseWorker, parse_original
from backend.app.parsing_types import FileSettings
from backend.app.patent_drafts import DraftWorker
from backend.app.patent_exports import ExportWorker
from backend.app.storage import LocalStorage
from backend.app.usp1_translation import RUSSIAN, numbers
from backend.app.worker import Worker

SDF = "ISM mols (2).sdf"
ANNOTATED = "ISM_mols_with_activity (2).sdf"
BIOLOGY = "Записка Биолога (2).docx"
SYNTHESIS = "Записка Синтетика (2).docx"
WORKBOOK = "Insilico_USP1_structures_activities.xlsx"
SOURCES = (SDF, ANNOTATED, BIOLOGY, SYNTHESIS, WORKBOOK)
ASSAYS = (
    ("USP1/UAF1", "USP1/UAF1 deubiquitinase activity", "Kinetic fluorimetry",
     "USP1_IC50", (2, 3), "C", ""),
    ("MDA-MB-436", "MDA-MB-436 cell viability", "Luminescent cell viability assay",
     "MDA_MB_436_IC50", (4, 5, 6), "D", "MDA-MB-436"),
)
NAMESPACE = "usp1-compound"
TITLE = "Heterocyclic compounds and their evaluation against ubiquitin specific protease 1"
BANDS = [
    {"label": "A", "upper": "50"},
    {"label": "B", "lower": "50", "lower_inclusive": True, "upper": "1000"},
    {"label": "C", "lower": "1000", "lower_inclusive": True, "upper": "10000"},
    {"label": "D", "lower": "10000", "lower_inclusive": True},
]


def save_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def save_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return path


def structures(path):
    records = list(parse_original(path.read_bytes(), path.name, FileSettings()))
    if not records or any(row.kind != "structure" or row.issues for row in records):
        raise ValueError(f"Structures could not be verified in {path.name}")
    return records


def molecule_graph(record):
    return exact_graph(mol_block=record.raw["mol_block"])


def decimal(raw):
    return None if raw in (None, "") else Decimal(str(raw))


def category(value):
    return "A" if value < 50 else "B" if value < 1000 else "C" if value < 10000 else "D"


def paragraphs(path):
    return {
        ref["paragraph"]: content.strip()
        for ref, content in document_blocks(path.read_bytes(), ".docx")
        if isinstance(content, str) and content.strip()
    }


def validated_translation(source, folder):
    path = folder / (source.stem + ".translation.json")
    cached = json.loads(path.read_text(encoding="utf-8"))
    if cached["sha256"] != sha256(source.read_bytes()).hexdigest():
        raise ValueError(f"Translation source changed: {source.name}")
    translations = {int(key): value for key, value in cached["paragraphs"].items()}
    original = paragraphs(source)
    for locator, translated in translations.items():
        if (locator not in original or not translated.strip() or RUSSIAN.search(translated)
                or numbers(original[locator]) != numbers(translated)):
            raise ValueError(f"Unverified translation for {source.name} paragraph {locator}")
    return translations, cached["model"]


def input_tables(source, output):
    numbered = structures(source / ANNOTATED)
    original = structures(source / SDF)
    ids = [int(item.raw["properties"]["Compound_No"]) for item in numbered]
    graphs = {number: molecule_graph(item) for number, item in zip(ids, numbered, strict=True)}
    if (ids != list(range(1, 16)) or len(set(graphs.values())) != len(ids) or None in graphs.values()
            or list(graphs.values()) != list(map(molecule_graph, original))):
        raise ValueError("The exact graphs and order of the two SDF inputs do not match")
    biology, bio_model = validated_translation(source / BIOLOGY, output)
    synthesis, syn_model = validated_translation(source / SYNTHESIS, output)
    if not set(range(1, 7)) <= biology.keys():
        raise ValueError("The two biological protocols have missing translated paragraphs")
    workbook = load_workbook(source / WORKBOOK, read_only=True, data_only=True)
    activity = []
    missing = []
    sheet = workbook.active
    if sheet is None or sheet["A3"].value != "№ соединения":
        raise ValueError("Unexpected workbook schema")
    for number, item in zip(ids, numbered, strict=True):
        row_number = number + 3
        if sheet[f"A{row_number}"].value != number:
            raise ValueError(f"Workbook compound number mismatch at row {row_number}")
        for assay, target, method, prefix, refs, column, cell_line in ASSAYS:
            cell = f"{column}{row_number}"
            raw = sheet[cell].value
            props = item.raw["properties"]
            value, annotated = decimal(raw), decimal(props[f"{prefix}_nM"])
            source_category = props[f"{prefix}_Category"]
            if value != annotated or (value is not None and category(value) != source_category):
                raise ValueError(f"Conflicting data for compound {number}, assay {assay}")
            if value is None:
                if source_category:
                    raise ValueError("An activity category is present without a measurement")
                missing.append({"compound": number, "assay": assay, "cell": cell})
                continue
            activity.append({
                "id": number, "smiles": graphs[number], "assay_id": assay, "endpoint": "IC50",
                "target": target, "method": method, "unit": "nM", "value": str(value),
                "cell_line": cell_line, "conditions": "As described in the biological evaluation",
                "protocol_description": "\n\n".join(biology[n] for n in refs),
                "source_reference": (
                    f"{WORKBOOK}, {sheet.title}!{cell}; {ANNOTATED} record {number}, "
                    f"{prefix}_nM; {BIOLOGY} paragraphs {', '.join(map(str, refs))}"
                ),
            })
    workbook.close()
    note = paragraphs(source / SYNTHESIS)
    groups = {}
    current = None
    for locator, value in note.items():
        header = re.fullmatch(r"Соединение\s+(\d+)", value, re.IGNORECASE)
        if header:
            current = int(header[1])
            groups[current] = []
        elif current:
            groups[current].append(locator)
    if list(groups) != list(range(1, 13)):
        raise ValueError("Unexpected synthesis document numbering")
    procedures = []
    scope = []
    for number, locators in groups.items():
        last = locators[-1]
        ion = re.search(r"\[M\s*\+\s*H\][⁺+]?\s*[:=]?\s*(\d+(?:[.,]\d+)?)", note[last])
        calc = numbered[number - 1].normalized["exact_mass"] + 1.007276466621
        if not ion or abs(calc - float(ion[1].replace(",", "."))) > 0.25:
            raise ValueError(f"Mass of final product {number} does not align with its SDF number")
        translated = [index for index in locators[:-1] if index in synthesis]
        if not translated or last not in synthesis:
            raise ValueError(f"No verified English procedure and characterization for compound {number}")
        untranslated = [index for index in locators[:-1] if index not in synthesis]
        scope.append({"compound": number, "translated": [*translated, last],
                      "untranslated": untranslated})
        procedures.append({
            "id": number, "smiles": graphs[number],
            "procedure_text": "\n\n".join(synthesis[index] for index in translated),
            "analytical_text": synthesis[last],
            "procedure_scope": "PARTIAL" if untranslated else "COMPLETE_SOURCE",
            "source_reference": f"{SYNTHESIS}, paragraphs {', '.join(map(str, [*translated, last]))}; "
                                f"{ANNOTATED} record {number}, Compound_No",
        })
    return (
        save_csv(output / "USP1 assay import.csv", activity),
        save_csv(output / "USP1 synthesis import.csv", procedures),
        {"graphs": graphs, "activity": activity, "missing_activity": missing,
         "data_sources": {name: sha256((source / name).read_bytes()).hexdigest() for name in SOURCES},
         "synthesis_translation_scope": scope, "translation_adapters": [bio_model, syn_model]},
    )


def case_runtime(output):
    url = make_url(os.environ["CHIMRAR_DATABASE_URL"])
    if url.host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("Use a loopback PostgreSQL connection for this case")
    schema = "chimrar_usp1_" + uuid4().hex[:12]
    with create_engine(url).begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))
    target = url.update_query_dict({"options": f"-csearch_path={schema}"})
    os.environ["CHIMRAR_DATABASE_URL"] = target.render_as_string(hide_password=False)
    command.upgrade(Config("alembic.ini"), "head")
    return schema, sessionmaker(create_engine(target), expire_on_commit=False), LocalStorage(
        output / "originals", 20 * 1024 * 1024,
    )


def run_case(source, output, core, reviewer_id):
    if Chem.MolFromSmarts(core) is None:
        raise ValueError("The selected core SMARTS is invalid")
    activity, synthesis, audit = input_tables(source, output)
    schema, sessions, storage = case_runtime(output)
    token = uuid4().hex
    with TestClient(create_app(sessions, storage, token)) as client:
        client.headers["Authorization"] = f"Bearer {token}"

        def request(method, path, **kwargs):
            response = client.request(method, path, **kwargs)
            if not response.is_success:
                detail = response.json().get("detail", {})
                raise RuntimeError(f"{method} {path}: {response.status_code} {detail}")
            return response.json()

        stages = {}

        def run(label, path, body, worker):
            created = request("POST", path, json=body)
            job = f"/runs/{created['id']}"
            worker(sessions, storage).run_once()
            result = request("GET", job)
            stages[label] = result["id"]
            save_json(output / "pipeline.json", {"schema": schema, "project": project,
                                                  "stages": stages, "latest": result})
            print(label, result["status"], result["id"], flush=True)
            if result["status"] != "SUCCEEDED":
                raise RuntimeError(f"{label} failed: {result['error']}")
            return result["id"]

        project_id = request("POST", "/projects", json={"name": "USP1 international draft"})["id"]
        project = f"/projects/{project_id}"
        for path in (*(source / name for name in SOURCES), activity, synthesis):
            with path.open("rb") as stream:
                request("POST", f"{project}/files", files={"file": (path.name, stream)})
        intake = run("intake", f"{project}/runs", {}, Worker)
        parse_config = {"files": {
            ANNOTATED: {"sdf_id_property": "Compound_No", "sdf_namespace": NAMESPACE},
            WORKBOOK: {"table": {"header_row": 3}},
        }}
        for path, rows in ((activity, audit["activity"]), (synthesis, None)):
            columns = (list(rows[0]) if rows else
                       ["id", "smiles", "procedure_text", "analytical_text", "procedure_scope",
                        "source_reference"])
            parse_config["files"][path.name] = {"table": {
                "namespace": NAMESPACE, "columns": {key: key for key in columns},
            }}
        parsed = run("parse", f"/runs/{intake}/parse", parse_config, ParseWorker)
        matched = run("match", f"/runs/{parsed}/match", {"files": {
            activity.name: {"role": "result_for_compound", "compound_namespace": NAMESPACE},
            synthesis.name: {"role": "synthesis", "compound_namespace": NAMESPACE},
        }}, MatchWorker)
        decisions = request("GET", f"{project}/matches", params={"run_id": matched, "limit": 500})
        confirmed = [row for row in decisions if row["status"] == "CONFIRMED_ALGORITHMIC"]
        relation_counts = Counter(row["relation"] for row in confirmed)
        if (relation_counts["SYNTHESIS_OF"] != 12
                or relation_counts["RESULT_FOR_COMPOUND"] != len(audit["activity"])):
            raise ValueError(f"Confirmed links differ from normalized input counts: {relation_counts}")
        ids_by_graph = {row["exact_graph"]: row["target"]["id"] for row in confirmed
                        if row["relation"] == "SAME_STRUCTURE"}
        ordered = [ids_by_graph[graph] for graph in audit["graphs"].values()]
        series = "USP1 numbered experimental series"
        analysis = run("analysis", f"{project}/match-runs/{matched}/analyze", {"series": [{
            "name": series, "compound_ids": ordered, "core_smarts": core, "reviewer_id": reviewer_id,
            "rationale": "Selected a connected core from the common substructure with exact "
                         "round-trip decomposition across all 15 observed structures.",
        }]}, AnalysisWorker)
        markush = run("markush", f"{project}/analyses/{analysis}/markush",
                      {"series_name": series}, MarkushWorker)
        report_path = f"{project}/markush-runs/{markush}/validation"
        validation = run("markush_validation", report_path, None, MarkushValidationWorker)
        markush_report = request("GET", report_path)
        save_json(output / "markush-validation.json", markush_report)
        variant, = [row for row in markush_report["variants"]
                    if row["level"] == "A" and row["passed"]]
        if len(variant["coverage"]) != len(ordered):
            raise ValueError("The selected formula must cover every included compound")
        approval = request("POST", f"{project}/markush-variants/{variant['variant_id']}/decision",
                           json={"decision": "APPROVE", "expected_version": 0,
                                 "validation_id": validation, "reviewer_id": reviewer_id,
                                 "rationale": "Observed combinations only. The exact structures, "
                                              "assay data and available examples were checked. "
                                              "No additional combinations or therapeutic use claim."})
        profiles = [{"assay_id": assay[0], "endpoint": "IC50", "unit": "nM", "bands": BANDS}
                    for assay in ASSAYS]
        draft = run("draft", f"{project}/drafts", {
            "approval_id": approval["id"], "language": "en", "title": TITLE,
            "include_abstract": True, "compound_order": ordered, "activity_profiles": profiles,
        }, DraftWorker)
        draft_path = f"{project}/drafts/{draft}"
        detail = request("GET", draft_path)
        save_json(output / "draft.json", detail)
        expected = {(row["id"], row["assay_id"], Decimal(row["value"])) for row in audit["activity"]}
        actual = {(fact["observation"]["patent_number"], fact["observation"]["assay"]["assay_id"],
                   Decimal(fact["observation"]["measurement"]["normalized_value"]))
                  for fact in detail["fact_map"].values() if fact["kind"] == "assay_result"}
        if actual != expected:
            raise ValueError("Generated activity observations differ from the verified data")
        export = run("export", f"{draft_path}/exports", {"expected_version": detail["version"]},
                     ExportWorker)
        export_path = f"{draft_path}/exports/{export}"
        accepted = request("POST", f"{export_path}/acceptance", json={
            "reviewer_id": reviewer_id,
            "rationale": "Reviewed the exact compound order, activity values, source limitations "
                         "and narrow structure claims. Accepted as an international drafting project.",
        })
        doc = client.get(f"{export_path}/document")
        doc.raise_for_status()
        if sha256(doc.content).hexdigest() != accepted["acceptance"]["docx_sha256"]:
            raise ValueError("Downloaded document hash differs from acceptance")
        (output / "USP1 International Patent Application Draft.docx").write_bytes(doc.content)
        accepted["input_crosscheck"] = {key: value for key, value in audit.items()
                                        if key not in {"graphs", "activity"}}
        accepted["input_crosscheck"]["activity_band_basis"] = (
            "Review configuration reproduces all source categories. The source does not "
            "explicitly define the thresholds."
        )
        save_json(output / "USP1 validation and provenance.json", accepted)
        print("Export complete", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--reviewer-id", required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--core")
    group.add_argument("--core-report", type=Path)
    args = parser.parse_args()
    if "CHIMRAR_DATABASE_URL" not in os.environ:
        settings = dict(line.split("=", 1) for line in Path(".env").read_text().splitlines()
                        if line and not line.startswith("#") and "=" in line)
        os.environ["CHIMRAR_DATABASE_URL"] = settings["CHIMRAR_DATABASE_URL"].strip().strip('"')
    args.output.mkdir(exist_ok=True, parents=True)
    if args.core_report:
        candidates = json.loads(args.core_report.read_text(encoding="utf-8"))
        series = next(item for item in candidates["series"] if item["name"] == "All SDF structures")
        core = next(item["core_smarts"] for item in series["candidates"]
                    if item["validation"]["status"] == "REVIEW_READY")
    else:
        core = args.core
    run_case(args.source, args.output, core, args.reviewer_id)


if __name__ == "__main__":
    main()
