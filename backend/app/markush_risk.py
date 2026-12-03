"""Conservative prioritisation from verified evidence and current expert findings.

This is a review aid, never a probability of grant or a legal guarantee. Missing
information cannot produce a low-risk classification. Results are derived at read
time so changes to sources or expert decisions invalidate old green badges.
"""

VERSION = "markush-risk-v1"
CRITERIA = ("common_structure_and_use", "written_description", "enablement", "novelty")
ORDER = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}


def review_members(review):
    return {str(review["variant_id"]),
            *(str(item["variant_id"]) for item in review.get("formula_members") or []),
            *(review.get("criteria_reviews") or {})}


def assess_formula_risk(report, state):
    reasons = []

    def add(code, level="MEDIUM", **details):
        reasons.append({"code": code, "level": level, **details})

    key = report["variant_id"] if report else None
    reviews = state.get("reviews", [])
    review = next((item for item in reviews if key in review_members(item)), None)
    approved = bool(review and str(review["id"]) == str(state.get("active_approval_id"))
                    and review["decision"] == "APPROVE")
    if state.get("status") == "STALE":
        add("STALE_INPUTS", "HIGH")
    if report is None:
        add("VALIDATION_MISSING")
    elif not report.get("passed"):
        add("VALIDATION_BLOCKED", "HIGH")
    for item in [*state.get("issues", []), *(report or {}).get("issues", [])]:
        if item.get("severity") in {"CRITICAL", "ERROR"}:
            add("VALIDATION_ISSUE", "HIGH", issue_code=item["code"])
        elif item.get("severity") == "WARNING":
            add("VALIDATION_WARNING", issue_code=item["code"])

    support = (report or {}).get("support", {})
    compounds = support.get("compounds", [])
    if not compounds:
        add("EXPERIMENTAL_SUPPORT_MISSING")
    missing_synthesis = [row["compound_id"] for row in compounds if not row.get("synthesis_refs")]
    missing_activity = [row["compound_id"] for row in compounds
                        if not row.get("comparable_record_ids")]
    if missing_synthesis:
        add("SYNTHESIS_SUPPORT_MISSING", compound_ids=missing_synthesis)
    if missing_activity:
        add("ACTIVITY_SUPPORT_MISSING", compound_ids=missing_activity)
    for row in compounds:
        for item in [*row.get("gaps", []), *row.get("warnings", [])]:
            if item["code"] in {"NO_CONFIRMED_SYNTHESIS", "NO_CONFIRMED_ACTIVITY",
                                "NO_COMPARABLE_ACTIVITY"}:
                continue  # These gaps are already aggregated above.
            add("SUPPORT_GAP", issue_code=item["code"], compound_ids=[row["compound_id"]])
    unobserved = support.get("verified_unobserved_structures")
    if unobserved is None:
        add("SCOPE_SUPPORT_UNKNOWN")
    elif unobserved > 0:
        add("UNOBSERVED_SCOPE", count=unobserved)
    coverage = (report or {}).get("coverage", [])
    if not coverage or any(row.get("status") != "MATCH" for row in coverage):
        add("COVERAGE_UNRESOLVED", "HIGH" if report else "MEDIUM")
    if report and report.get("space", {}).get("exact_distinct_structures") is None:
        add("SCOPE_UNRESOLVED", "HIGH")

    if review and review["decision"] == "REJECT":
        add("EXPERT_REJECTED", "HIGH", rationale=review["rationale"])
    elif review and review["decision"] == "REQUEST_CHANGES":
        add("EXPERT_CHANGES_REQUESTED", rationale=review["rationale"])
    if not approved:
        add("CURRENT_APPROVAL_MISSING")
    criteria = (review or {}).get("criteria_reviews") or {}
    findings = {item["criterion"]: item for item in criteria.get(key, {}).get("findings", [])}
    for criterion in CRITERIA:
        finding = findings.get(criterion)
        if finding and finding["status"] == "UNSUPPORTED":
            add("CRITERION_UNSUPPORTED", "HIGH", criterion=criterion,
                rationale=finding["rationale"])
        elif not finding or finding["status"] != "SUPPORTED":
            add("CRITERION_UNRESOLVED", criterion=criterion)
    for gap in state.get("disclosure_gaps", []):
        if not gap.get("compound_id") or gap["compound_id"] in {
                row["compound_id"] for row in compounds}:
            add("DRAFT_DISCLOSURE_GAP", issue_code=gap["code"])
    # Keep one entry for repeated global/variant diagnostics, preserving their order.
    reasons = [item for index, item in enumerate(reasons) if item not in reasons[:index]]
    level = max((item["level"] for item in reasons), key=ORDER.get, default="LOW")
    return {"version": VERSION, "level": level, "reasons": reasons,
            "recommendation": {"LOW": "INCLUDE", "MEDIUM": "REVIEW", "HIGH": "RESOLVE"}[level],
            "expert_review_id": review["id"] if review else None,
            "profile": criteria.get(key, {}).get("profile"),
            "guarantees_patentability": False}


def prioritize_validation(state):
    """Use newest decisions only, including negative decisions for a formula."""
    reviews = [item.model_dump(mode="json") if hasattr(item, "model_dump") else item
               for item in state.get("reviews", [])]
    context = {**state, "reviews": reviews}
    return {**state, "variants": [
        {**item, "risk": assess_formula_risk(item, context)} for item in state["variants"]
    ]}


def draft_formula_priorities(db, draft, status):
    """Return every disclosed formula, including Description-only and legacy sets."""
    from sqlalchemy import select

    from backend.app.db import MarkushReview, MarkushVariant
    from backend.app.domain import Problem
    from backend.app.markush_review import review_state
    from backend.app.patent_final_checks import disclosure_gaps

    origin = db.scalar(select(MarkushReview).filter_by(
        project_id=draft.project_id, id=draft.approval_id,
    ))
    state = {"reviews": [], "variants": [], "status": "STALE"}
    if origin is not None:
        try:
            state = review_state(db, draft.project_id, origin.run_id)
        except Problem as error:
            if error.status not in {404, 409}:
                raise
    if status["status"] == "STALE":
        state = {**state, "status": "STALE"}
    context = {**state, "reviews": [
        item.model_dump(mode="json") if hasattr(item, "model_dump") else item
        for item in state.get("reviews", [])
    ], "disclosure_gaps": disclosure_gaps(draft.payload)}
    models = {str(item.id): item.payload["model"] for item in db.scalars(
        select(MarkushVariant).filter_by(project_id=draft.project_id, run_id=origin.run_id),
    )} if origin else {}
    result = []
    for fact_id, fact in draft.payload.get("fact_map", {}).items():
        if fact.get("kind") != "approved_markush":
            continue
        key = fact.get("variant_id") or (str(origin.variant_id) if origin else None)
        report = next((item for item in state["variants"] if item["variant_id"] == key), None)
        formula_context = context
        if key not in models or fact.get("model") != models[key]:
            formula_context = {**context, "issues": [*context.get("issues", []), {
                "code": "FORMULA_MODEL_MISMATCH", "severity": "CRITICAL",
            }]}
        result.append({"fact_id": fact_id, "variant_id": key,
                       "evidence_ids": fact.get("evidence_ids", []),
                       "uses": fact.get("permitted_uses", ["DESCRIPTION", "CLAIMS"]),
                       "risk": assess_formula_risk(report, formula_context)})
    return sorted(result, key=lambda item: ORDER[item["risk"]["level"]])


def automatic_formula_priorities(db, application, payload):
    """Keep candidate risk current without turning a draft into an approval."""
    from uuid import UUID
    from sqlalchemy import select

    from backend.app.db import MarkushVariant
    from backend.app.domain import Problem
    from backend.app.markush_review import review_state
    from backend.app.markush_types import MarkushModel
    from backend.app.patent_final_checks import disclosure_gaps

    states, result = {}, []
    for saved in payload.get("formula_priorities", []):
        variant = db.scalar(select(MarkushVariant).filter_by(
            project_id=application.project_id, id=UUID(saved["variant_id"])))
        state = {"reviews": [], "variants": []}
        if variant is not None:
            if variant.run_id not in states:
                try:
                    states[variant.run_id] = review_state(db, application.project_id, variant.run_id)
                except Problem as error:
                    if error.status not in {404, 409}:
                        raise
                    states[variant.run_id] = state
            state = states[variant.run_id]
        context = {**state, "reviews": [
            item.model_dump(mode="json") if hasattr(item, "model_dump") else item
            for item in state.get("reviews", [])
        ], "disclosure_gaps": disclosure_gaps(payload)}
        if application.status == "SUPERSEDED":
            context["status"] = "STALE"
        fact = payload["fact_map"].get(saved["fact_id"], {})
        model = MarkushModel.model_validate(variant.payload["model"]).model_dump(mode="json", exclude_none=True) if variant else None
        if fact.get("model") != model:
            context["issues"] = [*context.get("issues", []), {
                "code": "FORMULA_MODEL_MISMATCH", "severity": "CRITICAL",
            }]
        report = next((item for item in state["variants"] if item["variant_id"] == saved["variant_id"]), None)
        result.append({**saved, "risk": assess_formula_risk(report, context)})
    return sorted(result, key=lambda item: ORDER[item["risk"]["level"]])
