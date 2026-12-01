"""Append-only expert clarification history and atomic plan revision enqueue."""
from uuid import UUID, uuid4

from sqlalchemy import select

from backend.app.db import DiscoveryReview, Job
from backend.app.discovery_lineage import current_interpretation, latest_review, root_id
from backend.app.discovery_questions import validate_choice
from backend.app.domain import Problem
from backend.app.intake import require_project


def discovery_run(db, project_id, run_id):
    job = db.scalar(select(Job).filter_by(id=run_id, project_id=project_id, stage="source_discovery"))
    if job is None:
        raise Problem("DISCOVERY_NOT_FOUND", "Discovery run does not exist in this project", 404,
                      stage="source_discovery")
    return job


def questions_for(job):
    result = job.result or {}
    questions = {q["id"]: q for q in result.get("issues", []) if "id" in q}
    for evidence in result.get("evidence", []):
        if evidence.get("question"):
            questions.setdefault(evidence["question"]["id"], evidence["question"])
    return questions


def review_state(db, project_id, run_id):
    job = discovery_run(db, project_id, run_id)
    root = root_id(job)
    head = latest_review(db, root)
    history = list(db.scalars(select(DiscoveryReview).where(
        DiscoveryReview.project_id == project_id, DiscoveryReview.root_run_id == root,
    ).order_by(DiscoveryReview.version)))
    return {"root_run_id": root, "run_id": job.id, "job_status": job.status,
            "current_run_id": head.next_run_id if head else root,
            "version": head.version if head else 0,
            "plan_version": (job.config.get("review") or {}).get("version", 0),
            "current": current_interpretation(db, job.id),
            "interpretation_status": (job.result or {}).get("status"),
            "questions": list(questions_for(job).values()),
            "answers": (job.config.get("review") or {}).get("answers", {}),
            "contexts": (job.result or {}).get("review_contexts", []),
            "history": [{"id": row.id, "version": row.version, "base_run_id": row.base_run_id,
                         "next_run_id": row.next_run_id, "reviewer_id": row.reviewer_id,
                         "rationale": row.rationale, "answers": row.answers,
                         "created_at": row.created_at} for row in history]}


def save_review(db, project_id, run_id, request):
    from backend.app.discovery_jobs import enqueue_discovery
    from backend.app.source_discovery import VERSION

    require_project(db, project_id, lock=True)
    job = discovery_run(db, project_id, run_id)
    root = root_id(job)
    head = latest_review(db, root)
    version = head.version if head else 0
    if (request.expected_version != version or job.id != (head.next_run_id if head else root)
            or not current_interpretation(db, job.id)):
        raise Problem("STALE_DISCOVERY_REVIEW", "Reload the current interpretation before answering",
                      409, stage="source_discovery")
    if job.status != "SUCCEEDED" or not job.result or job.implementation != VERSION:
        raise Problem("DISCOVERY_NOT_REVIEWABLE", "Wait for a current completed discovery run", 409,
                      stage="source_discovery")
    questions = questions_for(job)
    review_id = uuid4()
    answers = dict((job.config.get("review") or {}).get("answers", {}))
    submitted = []
    for item in request.answers:
        answer = item.model_dump(mode="json", exclude_none=True)
        question = questions.get(item.question_id)
        if question is None:
            raise Problem("DISCOVERY_QUESTION_NOT_FOUND", "Question is outside the pinned plan", 422,
                          stage="source_discovery")
        validate_choice(question, answer, job.result.get("review_contexts", []))
        if answers.get(item.question_id, {}).get("option_id") == item.option_id and (
            answers[item.question_id].get("citation") == answer.get("citation")
        ):
            raise Problem("DISCOVERY_ANSWER_UNCHANGED", "Submit only changed answers", 422,
                          stage="source_discovery")
        answer.update(review_id=str(review_id), reviewer_id=request.reviewer_id, rationale=request.rationale)
        answers[item.question_id] = answer
        submitted.append(answer)
    next_job = enqueue_discovery(db, UUID(job.config["intake_id"]), review={
        "root_run_id": str(root), "version": version + 1, "answers": answers,
        "base_run_id": str(job.id), "review_id": str(review_id),
    }, extractor_version=job.config.get("extractor_version"))
    row = DiscoveryReview(id=review_id, project_id=project_id, root_run_id=root, base_run_id=job.id,
                          next_run_id=next_job.id, version=version + 1, reviewer_id=request.reviewer_id,
                          rationale=request.rationale, answers=submitted)
    db.add(row)
    db.flush()
    return {"review_id": row.id, "version": row.version, "run_id": next_job.id,
            "root_run_id": root, "status": next_job.status}
