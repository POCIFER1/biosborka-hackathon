import pytest
from pydantic import ValidationError

from backend.app.patent_review_types import FormulaCriteriaReview, filing_criteria_gaps


def findings():
    return {"profile": "PCT", "findings": [
        {"criterion": criterion, "status": "SUPPORTED", "rationale": "Synthetic expert finding",
         "source_references": ["Synthetic disclosure, paragraphs 1–4"]}
        for criterion in ("common_structure_and_use", "written_description", "enablement")
    ]}


def test_findings_require_support_for_the_full_claim_scope():
    raw = findings()
    assert FormulaCriteriaReview.model_validate(raw).supports_claims()
    assert filing_criteria_gaps({"one": raw}, ["one"], "PCT") == []
    assert filing_criteria_gaps({"one": raw}, ["one"], "US")[0]["code"] == (
        "FORMULA_CRITERIA_NOT_SUPPORTED")
    assert filing_criteria_gaps({}, ["one"], "PCT")[0]["code"] == "FORMULA_CRITERIA_REVIEW_MISSING"
    raw["findings"][1]["status"] = "UNKNOWN"
    assert not FormulaCriteriaReview.model_validate(raw).supports_claims()


def test_finding_cannot_assert_support_without_a_basis_or_repeat_criteria():
    raw = findings()
    raw["findings"][0]["source_references"] = []
    with pytest.raises(ValidationError):
        FormulaCriteriaReview.model_validate(raw)
    raw = findings()
    raw["findings"].append(raw["findings"][0])
    with pytest.raises(ValidationError):
        FormulaCriteriaReview.model_validate(raw)
