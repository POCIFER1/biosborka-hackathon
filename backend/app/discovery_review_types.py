"""Subject-matter answers, never arbitrary parser configuration."""
from typing import Annotated

from pydantic import Field, StringConstraints, model_validator

from backend.app.parsing_types import Settings

Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class AnswerCitation(Settings):
    context_id: Label
    quote: str = Field(min_length=1, max_length=4000)


class DiscoveryAnswer(Settings):
    question_id: Label
    option_id: Label
    citation: AnswerCitation | None = None


class DiscoveryReviewInput(Settings):
    expected_version: int = Field(ge=0)
    reviewer_id: Label
    rationale: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    answers: list[DiscoveryAnswer] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def unique_answers(self):
        if len({answer.question_id for answer in self.answers}) != len(self.answers):
            raise ValueError("Answer a question only once per revision")
        return self
