"""Version-pinned expert findings; algorithms do not manufacture legal findings."""
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from backend.app.markush_types import Reason
from backend.app.parsing_types import Settings

Criterion = Literal["common_structure_and_use", "written_description", "enablement", "novelty"]
Profile = Literal["PCT", "EPO", "US"]
REQUIRED = {"common_structure_and_use", "written_description", "enablement"}


class CriterionFinding(Settings):
    criterion: Criterion
    status: Literal["SUPPORTED", "UNSUPPORTED", "UNKNOWN", "NOT_SEARCHED"]
    rationale: Reason
    evidence_ids: list[UUID] = Field(default_factory=list, max_length=100)
    source_references: list[Reason] = Field(default_factory=list, max_length=30)

    @model_validator(mode="after")
    def supported_needs_evidence(self):
        if self.status == "SUPPORTED" and not (self.evidence_ids or self.source_references):
            raise ValueError("Supported findings require evidence or a specific source reference")
        if self.status == "NOT_SEARCHED" and self.criterion != "novelty":
            raise ValueError("NOT_SEARCHED applies only to novelty")
        return self


class FormulaCriteriaReview(Settings):
    profile: Profile
    findings: list[CriterionFinding] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def unique_criteria(self):
        if len({item.criterion for item in self.findings}) != len(self.findings):
            raise ValueError("Duplicate criterion finding")
        return self

    def supports_claims(self):
        return REQUIRED <= {item.criterion for item in self.findings if item.status == "SUPPORTED"}


def filing_criteria_gaps(reviews, formula_ids, profile):
    gaps = []
    for key in formula_ids:
        review = reviews.get(key)
        if review is None:
            gaps.append({"code": "FORMULA_CRITERIA_REVIEW_MISSING", "variant_id": key})
        else:
            parsed = FormulaCriteriaReview.model_validate(review)
            if parsed.profile != profile or not parsed.supports_claims():
                gaps.append({"code": "FORMULA_CRITERIA_NOT_SUPPORTED", "variant_id": key,
                             "requested_profile": profile, "review": review})
    return gaps
