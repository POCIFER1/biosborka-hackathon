from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints, model_validator

from backend.app.markush_types import Label, Reason
from backend.app.parsing_types import Settings

STAGE = "patent_draft"
IMPLEMENTATION = "patent-draft-v1"
TEMPLATE_VERSION = "patent-sections-v3"
Language = Literal["en", "ru"]
ExternalSection = Literal["TECHNICAL FIELD", "BACKGROUND"]
FiniteDecimal = Annotated[Decimal, Field(allow_inf_nan=False)]


class ActivityBand(Settings):
    label: Label
    lower: FiniteDecimal | None = None
    upper: FiniteDecimal | None = None
    lower_inclusive: bool = False
    upper_inclusive: bool = False

    @model_validator(mode="after")
    def valid_interval(self):
        if ((self.lower is None and self.lower_inclusive)
                or (self.upper is None and self.upper_inclusive)):
            raise ValueError("An unbounded endpoint cannot be inclusive")
        if self.lower is not None and self.upper is not None and (
            self.lower > self.upper or (
                self.lower == self.upper and not (self.lower_inclusive and self.upper_inclusive)
            )
        ):
            raise ValueError("Empty activity interval")
        return self

    def contains(self, other: "ActivityBand") -> bool:
        left = self.lower is None or (other.lower is not None and (
            self.lower < other.lower or (
                self.lower == other.lower and (self.lower_inclusive or not other.lower_inclusive)
            )
        ))
        right = self.upper is None or (other.upper is not None and (
            self.upper > other.upper or (
                self.upper == other.upper and (self.upper_inclusive or not other.upper_inclusive)
            )
        ))
        return left and right


class ActivityProfile(Settings):
    assay_id: Label
    endpoint: Label
    unit: Label
    bands: list[ActivityBand] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def disjoint_bands(self):
        if len({band.label for band in self.bands}) != len(self.bands):
            raise ValueError("Duplicate category label")
        ordered = sorted(self.bands, key=lambda band: (
            band.lower is not None, band.lower, not band.lower_inclusive,
        ))
        for left, right in zip(ordered, ordered[1:]):
            if (left.upper is None or right.lower is None or left.upper > right.lower or (
                left.upper == right.lower and left.upper_inclusive and right.lower_inclusive
            )):
                raise ValueError("Activity intervals overlap")
        return self


class DraftRequest(Settings):
    approval_id: UUID
    language: Language = "en"
    title: Label | None = None
    include_abstract: bool = True
    compound_order: list[UUID] | None = Field(default=None, min_length=1, max_length=2000)
    activity_profiles: list[ActivityProfile] = Field(default_factory=list, max_length=30)
    external_sections: dict[ExternalSection, UUID] = Field(default_factory=dict)
    drafting_context_ids: list[UUID] = Field(default_factory=list, max_length=20)
    suggest_prose: bool = False
    request_revision: UUID | None = None

    @model_validator(mode="after")
    def distinct_profiles(self):
        keys = {(p.assay_id, p.endpoint, p.unit) for p in self.activity_profiles}
        if len(keys) != len(self.activity_profiles):
            raise ValueError("Duplicate activity profile")
        return self

    @model_validator(mode="after")
    def distinct_drafting_contexts(self):
        if len(set(self.drafting_context_ids)) != len(self.drafting_context_ids):
            raise ValueError("Duplicate drafting context ID")
        return self


Prose = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class ProseEdit(Settings):
    text: Prose
    fact_ids: list[Label] = Field(min_length=1, max_length=100)


class DraftEdit(Settings):
    expected_version: int = Field(ge=1)
    editor_id: Label
    rationale: Reason
    blocks: dict[Label, ProseEdit] = Field(min_length=1, max_length=20)


class BlockRegenerate(Settings):
    expected_version: int = Field(ge=1)
    editor_id: Label
    rationale: Reason
