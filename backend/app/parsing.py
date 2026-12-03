from collections.abc import Iterator
from dataclasses import replace
from hashlib import sha256
from pathlib import PurePosixPath
from time import monotonic
from uuid import UUID, uuid4

from pydantic import JsonValue, ValidationError
from sqlalchemy import and_, insert, select, update
from sqlalchemy.orm import Session

from backend.app.db import Evidence, ExtractedRecord, Job, SourceFile
from backend.app.domain import Problem
from backend.app.intake import STAGE as INTAKE_STAGE
from backend.app.intake import digest, require_project
from backend.app.llm import LLMPort
from backend.app.parse_documents import PROMPT_VERSION, decode, parse_document
from backend.app.parse_structures import parse_sdf
from backend.app.document_results import document_results
from backend.app.parse_synthesis import annotated_stages, synthesis_stages
from backend.app.parse_tables import parse_csv, parse_xlsx
from backend.app.parsing_types import FileSettings, ParseSettings, Record, diagnostic
from backend.app.worker import Worker

STAGE = "parse"
IMPLEMENTATION = "parse-v8"


def parse_original(
    blob: bytes, name: str, config: FileSettings, llm: LLMPort | None = None,
    *, checkpoint=lambda: None, artifact_store=None,
) -> Iterator[Record]:
    suffix = PurePosixPath(name).suffix.lower()
    try:
        if config.auto_extract and suffix in {".txt", ".docx", ".pdf"}:
            from backend.app.automatic_documents import automatic_document, bind_protocols
            inventory = list(parse_document(blob, suffix, False, None))
            yield from inventory
            facts = list(automatic_document(inventory, config, llm, checkpoint, artifact_store=artifact_store))
            protocols = bind_protocols(inventory, facts, config.document_result_tables)
            if suffix == ".docx" and config.document_result_tables:
                for record in document_results(blob, config.document_result_tables):
                    endpoint = record.normalized.get("fields", {}).get("endpoint", "").upper()
                    protocol = protocols.get((record.locator.get("table"), endpoint))
                    if protocol and record.kind == "table_row":
                        fields = dict(record.normalized["fields"])
                        fields.update(protocol_description=protocol["text"],
                                      protocol_ref=f"{sha256(blob).hexdigest()}:table-{record.locator['table']}")
                        for key, value in protocol["fields"].items():
                            if not fields.get(key):
                                fields[key] = value
                        record = replace(record, normalized={**record.normalized, "fields": fields},
                                         raw={**record.raw, "protocol_evidence": protocol})
                    yield record
            yield from facts
        elif suffix == ".csv":
            yield from parse_csv(decode(blob), config.table)
        elif suffix == ".sdf":
            yield from parse_sdf(decode(blob), config)
        elif suffix == ".xlsx":
            yield from parse_xlsx(blob, config)
        elif suffix in {".docx", ".pdf"} and (config.synthesis is not None
                                   or config.synthesis_annotation is not None):
            inventory = list(parse_document(blob, suffix, False, None))
            yield from inventory
            if config.synthesis_annotation is not None:
                yield from annotated_stages(inventory, config.synthesis_annotation,
                                            sha256(blob).hexdigest())
            elif config.synthesis is not None:
                yield from synthesis_stages(inventory, config.synthesis)
        elif suffix == ".docx" and config.document_result_tables:
            yield from parse_document(blob, suffix, False, None)
            yield from document_results(blob, config.document_result_tables)
        elif suffix in {".txt", ".docx", ".pdf"}:
            yield from parse_document(blob, suffix, config.extract_facts, llm)
        else:
            yield diagnostic("UNSUPPORTED_PARSE_FORMAT", {})
    except UnicodeError:
        yield diagnostic("INVALID_TEXT_ENCODING", {})


def require_parse_run(db: Session, run_id: UUID) -> Job:
    job = db.get(Job, run_id)
    if job is None or job.stage != STAGE:
        raise Problem("PARSE_RUN_NOT_FOUND", "Parse run does not exist", 404, stage=STAGE)
    return job


def enqueue_parse(
    db: Session, intake_id: UUID, config: ParseSettings | None, extractor_version: str | None,
    *, automatic: dict | None = None,
) -> Job:
    intake = db.get(Job, intake_id)
    if intake is None or intake.stage != INTAKE_STAGE:
        raise Problem("INTAKE_RUN_NOT_FOUND", "Intake run does not exist", 404, stage=STAGE)
    require_project(db, intake.project_id, lock=True)
    if intake.status != "SUCCEEDED":
        raise Problem("INTAKE_NOT_VERIFIED", "Intake must succeed before parsing", 409, stage=STAGE)
    try:
        if config is None:
            config = ParseSettings.model_validate(intake.config.get("parsing", {}))
    except ValidationError:
        raise Problem(
            "INVALID_PARSE_CONFIG", "Invalid project parsing settings", stage=STAGE,
        ) from None
    annotations = {name: settings.synthesis_annotation for name, settings in config.files.items()
                   if settings.synthesis_annotation is not None}
    if annotations:
        sources = db.execute(select(SourceFile.original_name, SourceFile.sha256).where(
            SourceFile.project_id == intake.project_id,
            SourceFile.id.in_([UUID(item["id"]) for item in intake.inputs]),
            SourceFile.original_name.in_(annotations),
        )).all()
        for name, annotation in annotations.items():
            hashes = [source_hash for source_name, source_hash in sources if source_name == name]
            if hashes != [annotation.source_sha256]:
                raise Problem(
                    "SYNTHESIS_ANNOTATION_SOURCE_CHANGED",
                    f"Select exactly one pinned document version matching the annotation hash: {name}",
                    409, stage=STAGE,
                )
    using_auto = config.defaults.auto_extract or any(settings.auto_extract for settings in config.files.values())
    using_extractor = config.defaults.extract_facts or using_auto or any(
        settings.extract_facts for settings in config.files.values()
    )
    settings = {"settings": config.model_dump(mode="json"),
                "extractor_version": extractor_version if using_extractor else None,
                "prompt_version": PROMPT_VERSION if using_extractor else None}
    if using_auto:
        from backend.app.automatic_documents import PROMPT_VERSION as AUTO_PROMPT, VERSION as AUTO_VERSION
        settings.update(automatic_document_version=AUTO_VERSION, automatic_prompt_version=AUTO_PROMPT)
    if automatic is not None:
        settings["automatic"] = automatic
    key = dict(project_id=intake.project_id, stage=STAGE, implementation=IMPLEMENTATION,
               input_hash=intake.input_hash, config_hash=digest(settings))
    job = db.scalar(select(Job).filter_by(**key))
    if job is None:
        job = Job(**key, inputs=intake.inputs, config=settings)
        db.add(job)
        db.flush()
    return job


class ParseWorker(Worker):
    stage = STAGE
    implementation = IMPLEMENTATION

    def __init__(self, sessions, storage, *, llm: LLMPort | None = None, **options):
        super().__init__(sessions, storage, **options)
        self.llm = llm

    def run_once(self) -> bool:
        attempt = self.claim()
        if attempt is None:
            return False
        parsed = []
        try:
            config = ParseSettings.model_validate(attempt.config["settings"])
            expected = attempt.config["extractor_version"]
            llm = self.llm if expected is not None else None
            automatic = attempt.config.get("automatic", {})
            # Unresolved discovery inputs cannot be matched yet. Preserve their
            # complete inventory, but leave candidate extraction to the reviewed
            # interpretation instead of blocking the source-backed document.
            if automatic.get("discovery_run_id") and automatic.get("matching") is None:
                llm = None
                expected = None
            if expected is not None and (llm is None or llm.version != expected):
                if config.defaults.extract_facts or any(s.extract_facts for s in config.files.values()):
                    raise Problem("EXTRACTOR_VERSION_UNAVAILABLE", "Requested extractor is unavailable",
                                  503, stage=STAGE)
                llm = None
            with self.sessions() as db:
                ids = [UUID(item["id"]) for item in attempt.inputs]
                names = dict(db.execute(select(SourceFile.id, SourceFile.original_name).where(
                    SourceFile.project_id == attempt.project_id, SourceFile.id.in_(ids),
                )).all())
            if len(names) != len(ids):
                raise Problem("SOURCE_NOT_FOUND", "Verified source unavailable", 500, stage=STAGE)
            from backend.app.draft_checkpoints import CheckpointStore
            cache = CheckpointStore(self, attempt)
            for source_number, (original, source_id) in enumerate(zip(attempt.inputs, ids, strict=True)):
                if not self.renew(attempt):
                    return True
                name = names[source_id]
                content = self.storage.read(original["storage_key"], original["sha256"],
                                            original["size"])
                records = []
                renew_at = monotonic() + self.lease.total_seconds() / 4
                def checkpoint():
                    if not self.renew(attempt):
                        raise Problem("PARSE_LEASE_LOST", "Parse attempt expired", 409, stage=STAGE)
                for record in parse_original(
                    content, name, config.files.get(name, config.defaults), llm, checkpoint=checkpoint,
                    artifact_store=lambda key, context, generate: cache.artifact(
                        f"parse:{source_id}:{key}", context, generate),
                ):
                    records.append(record)
                    if monotonic() >= renew_at:
                        if not self.renew(attempt):
                            return True
                        renew_at = monotonic() + self.lease.total_seconds() / 4
                parsed.append((source_id, records))
                with self.sessions.begin() as db:
                    db.execute(update(Job).where(*self.active(attempt)).values(result={"progress": {
                        "unit": "files", "total": len(ids), "processed": source_number + 1,
                        "included": source_number + 1,
                    }}))
        except Problem as exc:
            self.finish(attempt, None, Problem(exc.code, str(exc), exc.status, stage=STAGE))
            return True
        except Exception:
            # Avoid copying document contents from parser or provider exceptions into logs.
            self.finish(attempt, None, Problem("PARSER_FAILURE", "Parser failed", 503, stage=STAGE))
            return True
        if not self.renew(attempt):
            return True
        sources = []
        for source_id, records in parsed:
            count = sum(bool(record.issues) for record in records)
            valid = sum(record.kind != "diagnostic" for record in records)
            status = "FAILED" if not valid else ("PARTIAL" if count else "PARSED")
            sources.append({"source_id": str(source_id), "status": status,
                            "record_count": len(records), "records_with_issues": count})

        result = {"sources": sources}
        analyses = [{"source_id": str(source_id), "report": record.raw}
                    for source_id, records in parsed for record in records if record.kind == "document_analysis"]
        if analyses:
            result["document_analysis"] = analyses

        def publish(db):
            for (source_id, records), source in zip(parsed, sources, strict=True):
                evidence = []
                extracted = []
                for ordinal, record in enumerate(records, 1):
                    ref = uuid4()
                    scope = {"project_id": attempt.project_id, "source_file_id": source_id}
                    evidence.append(dict(**scope, id=ref, locator=record.locator,
                                         raw_excerpt=record.excerpt.replace("\0", "\u2400"),
                                         extractor_version=IMPLEMENTATION))
                    extracted.append(dict(
                        **scope, run_id=attempt.job_id, evidence_id=ref, ordinal=ordinal,
                        record_type=record.kind, status=record.status, issues=list(record.issues),
                        raw_payload=record.raw, normalized_payload=record.normalized,
                    ))
                if evidence:
                    db.execute(insert(Evidence), evidence)
                    db.execute(insert(ExtractedRecord), extracted)
                db.execute(update(SourceFile).where(
                    SourceFile.id == source_id, SourceFile.project_id == attempt.project_id,
                ).values(parse_status=source["status"]))
            automatic = attempt.config.get("automatic", {})
            if automatic.get("matching") is not None:
                from backend.app.matching import MatchSettings, enqueue_match
                from backend.app.discovery_lineage import current_interpretation
                if current_interpretation(db, automatic["discovery_run_id"]):
                    matched = enqueue_match(db, attempt.job_id,
                                            MatchSettings.model_validate(automatic["matching"]))
                    result["match_run_id"] = str(matched.id)
                else:
                    result["interpretation_status"] = "STALE"
                db.execute(update(Job).where(Job.id == attempt.job_id).values(result=result))

        # Lock/update the fenced job first. Results, evidence and statuses commit together.
        self.finish(attempt, result, publish=publish)
        return True


def record_query():
    return select(ExtractedRecord, Evidence).join(Evidence, and_(
        Evidence.id == ExtractedRecord.evidence_id,
        Evidence.project_id == ExtractedRecord.project_id,
        Evidence.source_file_id == ExtractedRecord.source_file_id,
    ))


def record_output(record: ExtractedRecord, evidence: Evidence) -> dict[str, JsonValue]:
    return {
        "id": str(record.id), "source_id": str(record.source_file_id), "ordinal": record.ordinal,
        "record_type": record.record_type, "status": record.status, "issues": record.issues,
        "raw_payload": record.raw_payload, "normalized_payload": record.normalized_payload,
        "evidence": {"id": str(evidence.id), "locator": evidence.locator,
                     "raw_excerpt": evidence.raw_excerpt,
                     "extractor_version": evidence.extractor_version},
    }

