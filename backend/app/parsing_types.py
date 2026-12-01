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
    assay: dict[str, str] = Field(default_factory=dict)
    register_samples: bool = False

    @model_validator(mode="after")
    def check_assay_fields(self):
        if set(self.assay) - {"assay_id", "endpoint", "target", "method", "species",
                              "cell_line", "conditions", "protocol_ref", "protocol_description"}:
            raise ValueError("Only assay metadata may be supplied as constant fields")
        if self.register_samples and not {"id", "compound_id"} <= self.columns.keys():
            raise ValueError("Sample registration requires sample and compound identifiers")
        return self


class DocumentResultTable(Settings):
    table: int = Field(ge=1)
    header_rows: int = Field(default=1, ge=0)
    column_pairs: list[tuple[int, int]] = Field(min_length=1, max_length=50)
    namespace: str = Field(min_length=1)
    assay: dict[str, str] = Field(min_length=1)
    unit: str = Field(min_length=1)
    decimal_separator: str = Field(default=".", pattern=r"^[.,]$")
    protocol_paragraphs: list[int] = Field(default_factory=list)
    register_samples: bool = False
    compound_column: int | None = Field(default=None, ge=1)
    batch_column: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def valid_addresses(self):
        cells = [column for pair in self.column_pairs for column in pair]
        if any(column < 1 for column in cells) or len(cells) != len(set(cells)):
            raise ValueError("Result column pairs require distinct positive indices")
        if any(index < 1 for index in self.protocol_paragraphs):
            raise ValueError("Protocol paragraph indices are positive")
        if self.register_samples and self.compound_column is None:
            raise ValueError("Sample registration requires a compound column")
        return self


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


class PdfTextLocator(Settings):
    page: DocxIndex
    start: int = Field(ge=0)
    end: int = Field(gt=0)

    @model_validator(mode="after")
    def ordered_span(self):
        if self.end <= self.start:
            raise ValueError("Empty PDF span")
        return self


class PdfImageLocator(Settings):
    page: DocxIndex
    image: DocxIndex
    operators: list[DocxIndex] = Field(min_length=1)


def locator_key(locator: dict) -> tuple:
    return tuple(sorted((key, tuple(value) if isinstance(value, list) else value)
                        for key, value in locator.items()))


class SynthesisStageAnnotation(Settings):
    stage_id: AnnotationText
    label: AnnotationText
    compound_id: AnnotationText
    route_label: AnnotationText | None = None
    procedure: list[DocxTextLocator | PdfTextLocator] = Field(min_length=1)
    characterization: list[DocxTextLocator | PdfTextLocator] = Field(default_factory=list)
    schemes: list[DocxImageLocator | PdfImageLocator] = Field(default_factory=list)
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
    sdf_record_index_basis: str | None = Field(default=None, min_length=1)
    document_result_tables: list[DocumentResultTable] = Field(default_factory=list, max_length=30)
    extract_facts: bool = False
    auto_extract: bool = False
    auto_compound_namespace: str | None = None
    synthesis: SynthesisSettings | None = None
    synthesis_annotation: SynthesisAnnotation | None = None

    @model_validator(mode="after")
    def check_extraction_mode(self):
        if self.auto_extract and (self.extract_facts or self.synthesis or self.synthesis_annotation):
            raise ValueError("Automatic extraction cannot override a manual extraction mode")
        if self.auto_extract and not self.auto_compound_namespace:
            raise ValueError("Automatic extraction requires the pinned compound namespace")
        if self.sdf_record_index_basis and (self.sdf_id_property or not self.sdf_namespace):
            raise ValueError("Sequence IDs require a namespace and exclude a property ID")
        if self.document_result_tables and (self.extract_facts or self.synthesis
                                            or self.synthesis_annotation):
            raise ValueError("Result-table adapters cannot also extract synthesis or LLM facts")
        if sum((self.extract_facts, self.synthesis is not None,
                self.synthesis_annotation is not None)) > 1:
            raise ValueError("Choose one of generic fact extraction, synthesis markers or annotation")
        return self


class ParseSettings(Settings):
    defaults: FileSettings = Field(default_factory=FileSettings)
    files: dict[str, FileSettings] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_annotation_files(self):
        if self.defaults.document_result_tables or any(
            settings.document_result_tables and not name.lower().endswith(".docx")
            for name, settings in self.files.items()
        ):
            raise ValueError("Document result tables must target a specific DOCX")
        if self.defaults.synthesis_annotation is not None:
            raise ValueError("Synthesis annotations must be configured for a specific DOCX or PDF")
        if any(settings.synthesis_annotation is not None
               and not name.lower().endswith((".docx", ".pdf"))
               for name, settings in self.files.items()):
            raise ValueError("Synthesis annotations require a DOCX or PDF source")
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

