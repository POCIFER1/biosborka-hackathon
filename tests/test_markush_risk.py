from copy import deepcopy

import pytest

from backend.app.markush_risk import CRITERIA, assess_formula_risk, prioritize_validation
from test_markush_validation import published, validate
from test_markush import inputs


def reviewed_formula():
    report = {
        "variant_id": "one", "passed": True, "issues": [],
        "coverage": [{"compound_id": "compound", "status": "MATCH"}],
        "space": {"exact_distinct_structures": 1},
        "support": {"verified_unobserved_structures": 0, "compounds": [{
            "compound_id": "compound", "synthesis_refs": ["synthesis"],
            "comparable_record_ids": ["activity"], "gaps": [], "warnings": [],
        }]},
    }
    review = {"id": "approval", "variant_id": "one", "decision": "APPROVE",
              "rationale": "Reviewed experimental scope", "criteria_reviews": {"one": {
                  "profile": "PCT", "findings": [
                      {"criterion": criterion, "status": "SUPPORTED", "rationale": "Reviewed",
                       "source_references": ["Specific dated document, section 1"]}
                      for criterion in CRITERIA],
              }}}
    return report, {"status": "REVIEW_READY", "issues": [],
                    "active_approval_id": "approval", "reviews": [review]}


def codes(risk):
    return {reason["code"] for reason in risk["reasons"]}


def test_low_risk_requires_current_approval_all_criteria_and_complete_evidence():
    report, state = reviewed_formula()
    risk = assess_formula_risk(report, state)
    assert risk["level"] == "LOW" and risk["recommendation"] == "INCLUDE"
    assert risk["reasons"] == [] and not risk["guarantees_patentability"]
    assert risk["profile"] == "PCT"
    state["reviews"][0]["criteria_reviews"]["one"]["findings"][-1]["status"] = "NOT_SEARCHED"
    assert assess_formula_risk(report, state)["level"] == "MEDIUM"
    state["reviews"][0]["criteria_reviews"] = None
    assert assess_formula_risk(report, state)["level"] == "MEDIUM"


@pytest.mark.parametrize("change,code", [
    ("synthesis", "SYNTHESIS_SUPPORT_MISSING"),
    ("activity", "ACTIVITY_SUPPORT_MISSING"),
    ("scope", "UNOBSERVED_SCOPE"),
    ("weak", "SUPPORT_GAP"),
    ("approval", "CURRENT_APPROVAL_MISSING"),
])
def test_missing_support_cannot_be_green_even_with_positive_expert_criteria(change, code):
    report, state = reviewed_formula()
    row = report["support"]["compounds"][0]
    if change == "synthesis":
        row["synthesis_refs"] = []
    elif change == "activity":
        row["comparable_record_ids"] = []
    elif change == "scope":
        report["support"]["verified_unobserved_structures"] = 2
    elif change == "weak":
        row["warnings"] = [{"code": "WEAK_ACTIVITY"}]
    else:
        state["active_approval_id"] = None
    result = assess_formula_risk(report, state)
    assert result["level"] == "MEDIUM" and code in codes(result)


@pytest.mark.parametrize("change,code", [
    ("stale", "STALE_INPUTS"), ("machine", "VALIDATION_BLOCKED"),
    ("critical", "VALIDATION_ISSUE"), ("criterion", "CRITERION_UNSUPPORTED"),
    ("reject", "EXPERT_REJECTED"), ("coverage", "COVERAGE_UNRESOLVED"),
    ("scope", "SCOPE_UNRESOLVED"),
])
def test_blockers_override_positive_criteria(change, code):
    report, state = reviewed_formula()
    if change == "stale":
        state["status"] = "STALE"
    elif change == "machine":
        report["passed"] = False
    elif change == "critical":
        state["issues"] = [{"code": "INVALID_FACT_EVIDENCE", "severity": "CRITICAL"}]
    elif change == "criterion":
        state["reviews"][0]["criteria_reviews"]["one"]["findings"][0]["status"] = "UNSUPPORTED"
    elif change == "reject":
        state["reviews"][0]["decision"] = "REJECT"
    elif change == "coverage":
        report["coverage"][0]["status"] = "UNKNOWN"
    else:
        report["space"]["exact_distinct_structures"] = None
    result = assess_formula_risk(report, state)
    assert result["level"] == "HIGH" and code in codes(result)


def test_new_findings_replace_old_approval_without_leaking_to_another_variant():
    report, state = reviewed_formula()
    newer = deepcopy(state["reviews"][0])
    newer.update(id="negative", decision="REJECT")
    state["reviews"].insert(0, newer)
    assert assess_formula_risk(report, state)["level"] == "HIGH"
    other = deepcopy(report) | {"variant_id": "two"}
    result = assess_formula_risk(other, state)
    assert result["level"] == "MEDIUM" and "EXPERT_REJECTED" not in codes(result)
    # A missing report must never inherit the primary formula's green classification.
    assert assess_formula_risk(None, state)["level"] == "MEDIUM"


def test_incomplete_preparation_in_the_document_overrides_positive_findings():
    report, state = reviewed_formula()
    state["disclosure_gaps"] = [{"code": "PARTIAL_PREPARATION", "compound_id": "compound"}]
    result = assess_formula_risk(report, state)
    assert result["level"] == "MEDIUM" and "DRAFT_DISCLOSURE_GAP" in codes(result)


def test_real_validation_flags_unobserved_scope_and_missing_experiments():
    data = inputs()
    state = validate(data, published(data)) | {"reviews": [], "active_approval_id": None}
    prioritized = prioritize_validation(state)
    assert len(prioritized["variants"]) == 2
    first, second = [item["risk"] for item in prioritized["variants"]]
    assert first["level"] == second["level"] == "MEDIUM"
    assert "UNOBSERVED_SCOPE" not in codes(first)
    assert "UNOBSERVED_SCOPE" in codes(second)
    assert "SYNTHESIS_SUPPORT_MISSING" in codes(first)
    assert "ACTIVITY_SUPPORT_MISSING" in codes(first)
