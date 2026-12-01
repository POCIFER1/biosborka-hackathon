from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.app.context_review import (
    Citation, DisabledSuggestion, ReviewInput, Suggestion, suggestion_for, verified_citations,
)


def test_quotes_require_a_verbatim_span_in_the_correct_evidence():
    evidence_id = uuid4()
    excerpts = {evidence_id: "начало A-001 конец"}
    citation = Citation(evidence_id=evidence_id, start=7, quote="A-001")
    assert verified_citations([citation], excerpts)
    assert not verified_citations([citation.model_copy(update={"start": 6})], excerpts)
    assert not verified_citations([citation.model_copy(update={"evidence_id": uuid4()})], excerpts)
    assert not verified_citations([citation.model_copy(update={"quote": " "})], excerpts)


@pytest.mark.parametrize("change", [
    {"rationale": " "}, {"citations": []}, {"target_id": None}, {"relation_type": None},
])
def test_approval_requires_reason_target_relation_and_citation(change):
    payload = {
        "expected_version": 0, "reviewer_id": "expert", "rationale": "Document explains alias",
        "status": "CONFIRMED_EXPERT", "target_id": uuid4(), "relation_type": "RESULT_FOR_COMPOUND",
        "citations": [{"evidence_id": uuid4(), "start": 0, "quote": "Reference"}],
    }
    with pytest.raises(ValidationError):
        ReviewInput.model_validate(payload | change)


def test_model_fallback_and_citations():
    target, evidence_id = uuid4(), uuid4()
    proposal = Suggestion(
        candidate_id=target, relation_type="RESULT_FOR_COMPOUND",
        quoted_spans=[Citation(evidence_id=evidence_id, start=0, quote="A is X")],
    )
    data = {
        "algorithmic_status": "AMBIGUOUS", "source": {
            "evidence": {"id": str(evidence_id), "raw_excerpt": "A is X."},
        },
        "candidate_records": [], "identifier_hits": [], "document_hits": [],
    }

    class Fake:
        def suggest(self, **kwargs):
            assert kwargs["version"] == "context-review-v1"
            return proposal.model_dump_json()

    assert suggestion_for(Fake(), data, {target}) == proposal
    assert suggestion_for(Fake(), data, {uuid4()}).candidate_id is None
    assert suggestion_for(Fake(), data | {"algorithmic_status": "CONFLICT"}, {target}) == Suggestion()
    proposal.quoted_spans[0].quote = "Fabricated"
    assert suggestion_for(Fake(), data, {target}).candidate_id is None
    assert suggestion_for(DisabledSuggestion(), data, {target}) == Suggestion()
