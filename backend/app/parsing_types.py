from dataclasses import dataclass, field

from pydantic import BaseModel, ConfigDict, Field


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


class FileSettings(Settings):
    table: TableSettings = Field(default_factory=TableSettings)
    sheets: dict[str, TableSettings] = Field(default_factory=dict)
    sdf_id_property: str | None = None
    sdf_namespace: str | None = None
    extract_facts: bool = False


class ParseSettings(Settings):
    defaults: FileSettings = Field(default_factory=FileSettings)
    files: dict[str, FileSettings] = Field(default_factory=dict)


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

