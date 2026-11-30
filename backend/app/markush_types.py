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
GroupPosition = Annotated[str, StringConstraints(
    pattern=r"^(R[1-9][0-9]{0,8}(\+R[1-9][0-9]{0,8})?|X[1-9][0-9]{0,8})$")]
Fragment = Annotated[str, StringConstraints(min_length=1, max_length=2000)]
Assignment = dict[GroupPosition, Fragment]
Level = Literal["A", "B", "C"]
PairedGroupKind = Literal["RING", "LINKER"]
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
    chemical_class: Literal["HALOGEN", "ALKYL", "ARYL", "HETEROARYL"] | None = None
    carbon_bounds: tuple[int, int] = (1, 6)
    ontology_version: Literal["chemical-classes-v1"] = "chemical-classes-v1"

    @model_validator(mode="after")
    def bounded_domain(self):
        if not 1 <= self.carbon_bounds[0] <= self.carbon_bounds[1] <= 30:
            raise ValueError("Invalid finite carbon bounds")
        return self


class Exclusion(Settings):
    groups: dict[GroupPosition, Fragment] = Field(min_length=1, max_length=100)
    approval: RuleApproval


class ActivityRule(Settings):
    assay_id: Label
    endpoint: Label
    unit: Label
    weak_when: Literal["at_or_above", "at_or_below"]
    threshold: Decimal = Field(allow_inf_nan=False)


class MarkushSettings(Settings):
    series_name: Label
    core_candidate_id: Label | None = None
    scaffold_source: Literal["selected_core", "fragment_scaffold", "variable_scaffold"] = "selected_core"
    expand_paired_groups: bool = False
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
    bond: Literal["SINGLE", "DOUBLE", "TRIPLE", "AROMATIC"]


class MarkushModel(Settings):
    level: Level
    source_core_smarts: str
    mapped_core_smiles: str
    sites: dict[Site, AttachmentSite]
    group_definitions: dict[GroupPosition, list[Fragment]]
    observed_combinations: list[Assignment]
    exclusions: list[Exclusion]
    classes: list[GroupClass]
    stereo_policy: Literal["EXACT_OBSERVED_NO_NEW_UNASSIGNED"] = "EXACT_OBSERVED_NO_NEW_UNASSIGNED"
    rule_version: str
    group_ports: dict[GroupPosition, list[Site]] | None = None
    group_kinds: dict[GroupPosition, PairedGroupKind] | None = None
    paired_expansion: Literal[True] | None = None
    atom_positions: dict[str, int] | None = None
    core_mol_block: str | None = None

    @model_validator(mode="after")
    def check_group_ports(self):
        atom_keys = {key for key in self.group_definitions if key.startswith("X")}
        if atom_keys:
            if (not self.atom_positions or set(self.atom_positions) != atom_keys
                    or not self.core_mol_block
                    or any(index < 0 for index in self.atom_positions.values())
                    or len(set(self.atom_positions.values())) != len(self.atom_positions)
                    or any(not set(self.group_definitions[key]) <= {"aromatic_CH", "aromatic_N"}
                           for key in atom_keys)):
                raise ValueError("ATOM positions require a pinned core and supported finite states")
        elif self.atom_positions is not None or self.core_mol_block is not None:
            raise ValueError("ATOM metadata requires typed X positions")
        if self.group_ports is None:
            if self.paired_expansion is not None:
                raise ValueError("Paired expansion requires explicit ports")
            if self.group_kinds is not None:
                raise ValueError("Typed fragments require paired ports")
            if (any("+" in key for key in self.group_definitions)
                    or any(site.bond == "AROMATIC" for site in self.sites.values())):
                raise ValueError("Paired ports or aromatic attachments require explicit group ports")
            return self
        if self.level != "A" and not self.paired_expansion:
            raise ValueError("Two-point expansion requires explicit opt-in")
        if self.level == "A" and self.paired_expansion:
            raise ValueError("Observed models do not expand paired groups")
        if not valid_group_ports(self.group_ports, self.sites):
            raise ValueError("Group ports must partition the attachment sites in numeric order")
        if self.group_ports.keys() != self.group_definitions.keys() - atom_keys:
            raise ValueError("Group definitions must match the declared port groups")
        if self.group_kinds is not None:
            variable_pairs = {key for key, ports in self.group_ports.items()
                              if len(ports) == 2 and len(set(self.group_definitions[key])) > 1}
            if not variable_pairs or self.group_kinds.keys() != variable_pairs:
                raise ValueError("Every variable paired group must have a declared kind")
        observed = {key: set() for key in self.group_ports}
        for assignment in self.observed_combinations:
            if assignment.keys() != self.group_definitions.keys():
                raise ValueError("Every observed assignment must define each port group")
            for key, fragment in assignment.items():
                if key in observed:
                    observed[key].add(fragment)
        if not self.observed_combinations or any(
            (values != set(self.group_definitions[key]) if self.level != "C"
             else not values <= set(self.group_definitions[key])) for key, values in observed.items()
        ):
            raise ValueError("Two-point group domains must be exactly the observed values")
        return self


def valid_group_ports(groups: dict[str, list[str]], sites: dict[str, AttachmentSite]) -> bool:
    if not any(len(ports) == 2 for ports in groups.values()):
        return False
    all_ports = []
    for key, ports in groups.items():
        if not 1 <= len(ports) <= 2 or any(port not in sites for port in ports):
            return False
        if key != "+".join(ports) or ports != sorted(ports, key=lambda port: int(port[1:])):
            return False
        all_ports.extend(ports)
    return len(all_ports) == len(sites) and set(all_ports) == sites.keys()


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
