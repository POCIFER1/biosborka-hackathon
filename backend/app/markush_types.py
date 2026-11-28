from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Literal, Protocol
from uuid import UUID

from pydantic import Field, StringConstraints, model_validator

from backend.app.parsing_types import Settings

Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Site = Annotated[str, StringConstraints(pattern=r"^R[1-9][0-9]{0,8}$")]
Fragment = Annotated[str, StringConstraints(min_length=1, max_length=2000)]
Assignment = dict[Site, Fragment]
Level = Literal["A", "B", "C"]
MAX_ENUMERATION = 5000


class RuleApproval(Settings):
    reviewer_id: Label
    rationale: Reason
    evidence_ids: list[UUID] = Field(default_factory=list, max_length=100)


class GroupClass(Settings):
    name: Label
    site: Site
    smarts: Fragment
    members: list[Fragment] = Field(min_length=1, max_length=100)
    approval: RuleApproval


class Exclusion(Settings):
    groups: Assignment = Field(min_length=1, max_length=100)
    approval: RuleApproval


class ActivityRule(Settings):
    assay_id: Label
    endpoint: Label
    unit: Label
    weak_when: Literal["at_or_above", "at_or_below"]
    threshold: Decimal = Field(allow_inf_nan=False)


class MarkushSettings(Settings):
    series_name: Label
    rule_version: Label = "default-v1"
    enumeration_limit: int = Field(default=1000, ge=1, le=MAX_ENUMERATION)
    exclusions: list[Exclusion] = Field(default_factory=list, max_length=50)
    classes: list[GroupClass] = Field(default_factory=list, max_length=30)
    activity_rules: list[ActivityRule] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def unique_rules(self):
        for values in (
            [(rule.site, rule.name) for rule in self.classes],
            [(rule.assay_id, rule.endpoint, rule.unit) for rule in self.activity_rules],
        ):
            if len(set(values)) != len(values):
                raise ValueError("Duplicate Markush rules")
        return self


class AttachmentSite(Settings):
    core_atom_index: int
    dummy_atom_index: int
    bond: Literal["SINGLE", "DOUBLE", "TRIPLE"]


class MarkushModel(Settings):
    level: Level
    source_core_smarts: str
    mapped_core_smiles: str
    sites: dict[Site, AttachmentSite]
    group_definitions: dict[Site, list[Fragment]]
    observed_combinations: list[Assignment]
    exclusions: list[Exclusion]
    classes: list[GroupClass]
    stereo_policy: Literal["EXACT_OBSERVED_NO_NEW_UNASSIGNED"] = "EXACT_OBSERVED_NO_NEW_UNASSIGNED"
    rule_version: str


@dataclass(frozen=True)
class CoverageDecision:
    status: Literal["MATCH", "NO_MATCH", "UNKNOWN"]
    matching_combinations: list[Assignment]


class MarkushPort(Protocol):
    version: str

    def generate(
        self, series: dict, manifest: dict, settings: MarkushSettings,
        checkpoint: Callable[[], None],
    ) -> dict: ...

    def match(
        self, model: MarkushModel, compound_graph: str, *, limit: int = MAX_ENUMERATION,
    ) -> CoverageDecision: ...
