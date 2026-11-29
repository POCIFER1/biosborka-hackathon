from dataclasses import dataclass, field
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TableSettings(Settings):
    header_row: int = Field(default=1, ge=1, le=10000)
    delimiter: str | None = Field(default=None, pattern=r"^[,;\t]$")
    columns: dict[str, str] = Field(default_factory=dict)
    namespace: str | None = None
    default_unit: str | None = None
    target_unit: str | None = None
    decimal_separator: str = Field(default=".", pattern=r"^[.,]$")


class SynthesisSettings(Settings):
    compound_prefix: str = Field(min_length=1, max_length=100)
    stage_prefix: str = Field(min_length=1, max_length=100)
    characterization_prefix: str | None = Field(default=None, min_length=1, max_length=100)
    scheme_prefix: str | None = Field(default=None, min_length=1, max_length=100)
    route_prefix: str | None = Field(default=None, min_length=1, max_length=100)
    compound_namespace: str = Field(min_length=1)

    @model_validator(mode="after")
    def check_markers(self):
        markers = [value for key, value in self.model_dump().items()
                   if key.endswith("_prefix") and value is not None]
        if any(not marker.strip() for marker in markers) or not self.compound_namespace.strip():
            raise ValueError("Synthesis markers and namespace must contain non-whitespace text")
        if any(other.startswith(marker) for index, marker in enumerate(markers)
               for other_index, other in enumerate(markers) if index != other_index):
            raise ValueError("Synthesis markers must not overlap")
        return self


AnnotationText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
DocxIndex = Annotated[int, Field(strict=True, gt=0)]


class DocxTextLocator(Settings):
    paragraph: DocxIndex | None = None
    table: DocxIndex | None = None
    row: DocxIndex | None = None
    column: DocxIndex | None = None

    @model_validator(mode="after")
    def check_address(self):
        cell = (self.table, self.row, self.column)
        if self.paragraph is None and all(index is not None for index in cell):
            return self
        if self.paragraph is not None and all(index is None for index in cell):
            return self
        raise ValueError("Select a paragraph or a complete table cell locator")


class DocxImageLocator(DocxTextLocator):
    image: DocxIndex


def locator_key(locator: dict) -> tuple:
    return tuple(sorted(locator.items()))


class SynthesisStageAnnotation(Settings):
    stage_id: AnnotationText
    label: AnnotationText
    compound_id: AnnotationText
    route_label: AnnotationText | None = None
    procedure: list[DocxTextLocator] = Field(min_length=1)
    characterization: list[DocxTextLocator] = Field(default_factory=list)
    schemes: list[DocxImageLocator] = Field(default_factory=list)
    inputs: list[AnnotationText] = Field(default_factory=list)
    outputs: list[AnnotationText] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_material_ids(self):
        if len(self.inputs) != len(set(self.inputs)) or len(self.outputs) != len(set(self.outputs)):
            raise ValueError("A material identifier may only occur once per side of a stage")
        return self


class SynthesisAnnotation(Settings):
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    compound_namespace: AnnotationText
    reviewer_id: AnnotationText
    rationale: AnnotationText
    stages: list[SynthesisStageAnnotation] = Field(min_length=1)
    starting_materials: list[AnnotationText] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_assignments(self):
        if len(self.starting_materials) != len(set(self.starting_materials)):
            raise ValueError("Starting material identifiers must be unique")
        if len({stage.stage_id for stage in self.stages}) != len(self.stages):
            raise ValueError("Stage identifiers must be unique within the document annotation")
        assigned = set()
        for stage in self.stages:
            for reference in [*stage.procedure, *stage.characterization, *stage.schemes]:
                key = locator_key(reference.model_dump(exclude_none=True))
                if key in assigned:
                    raise ValueError("A source occurrence may only be assigned once")
                assigned.add(key)
        return self


class FileSettings(Settings):
    table: TableSettings = Field(default_factory=TableSettings)
    sheets: dict[str, TableSettings] = Field(default_factory=dict)
    sdf_id_property: str | None = None
    sdf_namespace: str | None = None
    extract_facts: bool = False
    synthesis: SynthesisSettings | None = None
    synthesis_annotation: SynthesisAnnotation | None = None

    @model_validator(mode="after")
    def check_extraction_mode(self):
        if sum((self.extract_facts, self.synthesis is not None,
                self.synthesis_annotation is not None)) > 1:
            raise ValueError("Choose one of generic fact extraction, synthesis markers or annotation")
        return self


class ParseSettings(Settings):
    defaults: FileSettings = Field(default_factory=FileSettings)
    files: dict[str, FileSettings] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_annotation_files(self):
        if self.defaults.synthesis_annotation is not None:
            raise ValueError("Synthesis annotations must be configured for a specific DOCX")
        if any(settings.synthesis_annotation is not None and not name.lower().endswith(".docx")
               for name, settings in self.files.items()):
            raise ValueError("Synthesis annotations require a DOCX source")
        return self


@dataclass(frozen=True)
class Record:
    kind: str
    locator: dict
    excerpt: str
    raw: dict = field(default_factory=dict)
    normalized: dict = field(default_factory=dict)
    issues: tuple[str, ...] = ()

    @property
    def status(self) -> str:
        if self.kind == "diagnostic":
            return "MISSING"
        return "AMBIGUOUS" if self.issues else "EXTRACTED"


def diagnostic(code: str, locator: dict, excerpt: str = "") -> Record:
    return Record("diagnostic", locator, excerpt, issues=(code,))


def identifier(value: object, namespace: str | None) -> dict | None:
    if value is None or not str(value).strip():
        return None
    return {"raw": str(value), "value": str(value).strip(), "namespace": namespace}

