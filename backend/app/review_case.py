"""Local review CLI: real intake/matching/analysis, without impersonating an expert."""
import argparse
import json
import os
from collections import Counter
from pathlib import Path
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from backend.app.api import create_app
from backend.app.chemical_analysis import AnalysisWorker
from backend.app.db import DatasetRevision, Job, Evidence, ExtractedRecord, SourceFile
from backend.app.draft_checkpoints import disclosure_plan
from backend.app.full_disclosure import append_source_documents
from backend.app.intake import digest
from backend.app.markush import MarkushWorker
from backend.app.markush_engine import RDKitMarkushEngine
from backend.app.markush_types import MarkushModel, MarkushSettings
from backend.app.markush_validation import MarkushValidationWorker
from backend.app.matching import MatchWorker
from backend.app.parsing import ParseWorker
from backend.app.patent_generation import build_draft
from backend.app.patent_types import DraftRequest
from backend.app.storage import LocalStorage
from backend.app.source_discovery import infer_plan
from backend.app.worker import Worker
from backend.app.local_llm import configured_extractor
from backend.app.patent_drafts import pinned_synthesis
from backend.app.candidate_disclosure import append_extraction_candidates
from backend.app.discovery_jobs import DiscoveryWorker
from backend.app.document_translation import EnglishReviewTranslator


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def runtime(output):
    url = make_url(os.environ["CHIMRAR_DATABASE_URL"])
    if url.host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("Review cases require a local PostgreSQL database")
    schema = "chimrar_review_" + uuid4().hex[:12]
    with create_engine(url).begin() as db:
        db.execute(text(f"CREATE SCHEMA {schema}"))
    target = url.update_query_dict({"options": f"-csearch_path={schema}"})
    os.environ["CHIMRAR_DATABASE_URL"] = target.render_as_string(hide_password=False)
    command.upgrade(Config("alembic.ini"), "head")
    return schema, sessionmaker(create_engine(target), expire_on_commit=False), LocalStorage(
        output / "originals", 50 * 1024 * 1024)


def run_review(config, output):
    output.mkdir(parents=True, exist_ok=True)
    schema, sessions, storage = runtime(output)
    token = uuid4().hex
    extractor = configured_extractor()
    with TestClient(create_app(sessions, storage, token,
                              extractor_version=extractor.version if extractor else None)) as client:
        client.headers["Authorization"] = "Bearer " + token

        def request(method, path, **kwargs):
            response = client.request(method, path, **kwargs)
            if not response.is_success:
                raise ValueError(f"{method} {path}: {response.status_code} {response.text}")
            return response.json()

        def run(label, path, body, worker):
            queued = request("POST", path, **({"json": body} if body is not None else {}))
            worker(sessions, storage).run_once()
            job = request("GET", "/runs/" + queued["id"])
            save(output / f"{label}.json", job)
            if job["status"] != "SUCCEEDED":
                raise ValueError(f"{label} failed: {job.get('error')}")
            print(label + " complete", flush=True)
            return job["id"]

        def consume(label, run_id, worker):
            worker(sessions, storage).run_once()
            job = request("GET", "/runs/" + run_id)
            save(output / f"{label}.json", job)
            if job["status"] != "SUCCEEDED":
                raise ValueError(f"{label} failed: {job.get('error')}")
            print(label + " complete", flush=True)
            return job

        pid = request("POST", "/projects", json={"name": config["name"], "config": {}})["id"]
        project = "/projects/" + pid
        paths = [Path(row["path"]) for row in config["files"]]
        if len({path.name for path in paths}) != len(paths):
            raise ValueError("Source filenames must be distinct")
        for path in paths:
            request("POST", project + "/files", files={"file": (path.name, path.read_bytes())})
        intake = run("intake", project + "/runs", {}, Worker)
        if config.get("automatic_inputs"):
            discovery_id = run("discovery", f"/runs/{intake}/prepare", None,
                               lambda sessions, storage: DiscoveryWorker(sessions, storage, llm=extractor))
            interpretation = request("GET", f"/runs/{discovery_id}")["result"]
            save(output / "interpretation-plan.json", interpretation)
            parsed = interpretation["parse_run_id"]
            consume("parse", parsed, lambda sessions, storage: ParseWorker(sessions, storage, llm=extractor))
        else:
            parsed = run("parse", f"/runs/{intake}/parse", {"files": {
                Path(row["path"]).name: row.get("settings", {}) for row in config["files"]}},
                lambda sessions, storage: ParseWorker(sessions, storage, llm=extractor))
        parse_result = request("GET", f"/runs/{parsed}")["result"]
        save(output / "document-analysis.json", parse_result.get("document_analysis", []))
        if config.get("inspection_only"):
            with sessions() as db:
                records = list(db.scalars(select(ExtractedRecord).where(ExtractedRecord.run_id == UUID(parsed))))
            report = {"project_id": pid, "schema": schema, "parse_run_id": parsed,
                      "records": dict(Counter(record.record_type for record in records)),
                      "document_analysis": parse_result.get("document_analysis", []),
                      "extraction_status": "NEEDS_REVIEW" if any(item["report"]["status"] == "NEEDS_REVIEW"
                        for item in parse_result.get("document_analysis", [])) else "CANDIDATES_EXTRACTED",
                      "approved": False, "generated_docx": False}
            save(output / "input-inspection.json", report)
            print("Input inspection saved; no expert approvals or DOCX were created.", flush=True)
            return report
        if config.get("automatic_inputs"):
            matched = parse_result.get("match_run_id")
            if not matched:
                raise ValueError("Input interpretation needs review; see interpretation-plan.json")
            consume("match", matched, MatchWorker)
        else:
            matched = run("match", f"/runs/{parsed}/match", {"files": {
                Path(row["path"]).name: row["match"] for row in config["files"] if row.get("match")}}, MatchWorker)
        aid = run("analysis", f"{project}/match-runs/{matched}/analyze", {
            "unified_series_name": "Input series", "max_core_candidates": 10,
            "large_r_group_fraction": 0.65, "mcs_timeout_seconds": 30,
        }, AnalysisWorker)
        analysis = request("GET", f"{project}/analyses/{aid}")
        save(output / "chemical-analysis.json", analysis)
        series, = analysis["series"]
        with sessions() as db:
            revision = db.get(DatasetRevision, UUID(analysis["dataset_revision_id"]))
            manifest = revision.manifest
            sources = {str(row.id): {"source_file_id": str(row.source_file_id), "locator": row.locator}
                       for row in db.scalars(select(Evidence).where(Evidence.project_id == UUID(pid)))}
            synthesis = pinned_synthesis(db, revision, {row["compound_id"] for row in manifest["compounds"]})
            extracted_records = list(db.scalars(select(ExtractedRecord).where(
                ExtractedRecord.run_id == UUID(parsed), ExtractedRecord.project_id == UUID(pid))))
            source_names = {str(row.id): row.original_name for row in db.scalars(select(SourceFile).where(
                SourceFile.project_id == UUID(pid)))}
        save(output / "dataset-revision.json", {"id": revision.id, "manifest": manifest})
        trials, candidates = [], []
        options = [{"scaffold_source": "variable_scaffold"},
                   {"scaffold_source": "fragment_scaffold"}]
        options.extend({"core_candidate_id": key} for key in series["comparison_order"])
        for options_row in options:
            settings = MarkushSettings(series_name=series["name"], **options_row)
            result = RDKitMarkushEngine().generate(series, manifest, settings, lambda: None)
            trials.append({"settings": settings.model_dump(mode="json"), "result": result})
            viable = [row for row in result["variants"] if row["level"] == "A"
                      and row["full_target_coverage"] and row["space"]["exact_distinct_structures"]]
            if viable:
                candidates.append((settings, viable[0]))
        save(output / "core-trials.json", trials)
        if not candidates:
            raise ValueError("No verified formula covers all structures; source data remain in the project")
        settings, candidate = candidates[0]
        markush = run("markush", f"{project}/analyses/{aid}/markush",
                      settings.model_dump(mode="json"), MarkushWorker)
        run("markush-validation", f"{project}/markush-runs/{markush}/validation", None,
            MarkushValidationWorker)
        report = request("GET", f"{project}/markush-runs/{markush}/validation")
        save(output / "markush-validation.json", report)
        approved_coverage = next(row for row in report["variants"] if row["level"] == "A")
        if not approved_coverage["passed"]:
            raise ValueError("Candidate failed formal validation; expert review required")
        # Ordering is anchored to original SDF positions, never arbitrary UUID order.
        sdf_positions = {key: value["locator"]["sdf_index"] for key, value in sources.items()
                         if "sdf_index" in value["locator"]}
        ordered = sorted(manifest["compounds"], key=lambda row: min(
            sdf_positions[ref["evidence_id"]] for ref in row["sources"]
            if ref["evidence_id"] in sdf_positions))
        ids = [row["compound_id"] for row in ordered]
        payload = build_draft(
            MarkushModel.model_validate(candidate["model"]), tuple(ids), "UNAPPROVED_REVIEW",
            manifest, candidate["coverage"], sources, synthesis, DraftRequest(
                approval_id=uuid4(), title=config["title"], compound_order=ids,
                activity_profiles=config.get("activity_profiles", [])), {}, lambda: None)
        payload["fact_map"]["formula"].update(kind="candidate_markush", approved=False)
        by_name = {path.name: path.read_bytes() for path in paths}
        payload, extraction_counts = append_extraction_candidates(payload, extracted_records,
            {identifier: (name, by_name[name]) for identifier, name in source_names.items()})
        originals = [(path.name, path.read_bytes()) for path in paths if path.suffix.lower() == ".docx"]
        english = EnglishReviewTranslator(output, extractor)
        content, payload, preservation = append_source_documents(payload, originals, english=english)
        translation = english.report()
        save(output / "translation-report.json", translation)
        payload["render_translation"] = translation
        payload["disclosure_plan"] = disclosure_plan(payload)
        save(output / "draft.json", payload)
        document = output / "Patent application review draft.docx"
        document.write_bytes(content)
        report = {"project_id": pid, "schema": schema, "approved": False,
                  "input_config_hash": digest(config), "dataset_revision_id": str(revision.id),
                  "structures": len(ids), "results": sum(len(rows) for rows in manifest["observations"].values()),
                  "facts_by_kind": dict(Counter(row["kind"] for row in payload["fact_map"].values())),
                  "claims": len(payload["claims"]), "preservation": preservation,
                  "translation": translation,
                  "extracted_candidates": extraction_counts,
                  "document_analysis": parse_result.get("document_analysis", []),
                  "scientific_acceptance": "EXPERT_REVIEW_REQUIRED", "legal_compliance": "NOT_DETERMINED"}
        save(output / "validation-and-provenance.json", report)
        with sessions.begin() as db:
            db.add(Job(project_id=UUID(pid), stage="review_document", implementation="review-document-v1",
                       input_hash=digest(manifest), config_hash=digest(config), config={"approved": False},
                       inputs=manifest["source_versions"], status="SUCCEEDED", result=report))
        print(f"Review draft: {len(ids)} structures; {report['results']} results; {document}", flush=True)
        return report


def main():
    parser = argparse.ArgumentParser()
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--config", type=Path)
    inputs.add_argument("--files", type=Path, nargs="+")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--inspect-only", action="store_true",
                        help="Read and extract inputs; save the report without chemical analysis or DOCX")
    args = parser.parse_args()
    if Path(".env").exists():
        environment = dict(line.split("=", 1) for line in Path(".env").read_text().splitlines()
                           if line and not line.startswith("#") and "=" in line)
        for key in ("CHIMRAR_OLLAMA_MODEL", "CHIMRAR_OLLAMA_PORT", "CHIMRAR_LLM_MEMORY_RESERVE_MIB"):
            if key in environment:
                os.environ.setdefault(key, environment[key].strip().strip('"'))
    if args.files:
        plan = infer_plan([(path.name, path.read_bytes()) for path in args.files])
        args.output.mkdir(parents=True, exist_ok=True)
        save(args.output / "interpretation-plan.json", plan)
        if plan["status"] != "READY_FOR_EXTRACTION" and not args.inspect_only:
            parser.error("Input interpretation needs review; see interpretation-plan.json")
        config = {"name": "Automatic input review", "title": "Patent application review draft",
                  "automatic_inputs": True,
                  "files": [{"path": str(path), "settings": plan["parsing"]["files"][path.name],
                             "match": plan["matching"]["files"].get(path.name)} for path in args.files]}
    else:
        config = json.loads(args.config.read_text(encoding="utf-8"))
    config["inspection_only"] = args.inspect_only
    if "CHIMRAR_DATABASE_URL" not in os.environ:
        values = dict(line.split("=", 1) for line in Path(".env").read_text().splitlines()
                      if line and not line.startswith("#") and "=" in line)
        os.environ["CHIMRAR_DATABASE_URL"] = values["CHIMRAR_DATABASE_URL"].strip().strip('"')
    run_review(config, args.output)


if __name__ == "__main__":
    main()
