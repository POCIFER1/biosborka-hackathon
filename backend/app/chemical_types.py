from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from pydantic import Field

from backend.app.parsing_types import Settings


class ExpertSeries(Settings):
    name: str = Field(min_length=1, max_length=200)
    compound_ids: list[UUID] = Field(min_length=1, max_length=2000)
    core_smarts: str | None = Field(default=None, min_length=1, max_length=4000)
    reviewer_id: str = Field(min_length=1, max_length=200)
    rationale: str = Field(min_length=1, max_length=2000)


class AnalysisSettings(Settings):
    similarity: float = Field(default=0.65, gt=0, le=1)
    fingerprint_radius: int = Field(default=2, ge=1, le=6)
    fingerprint_bits: int = Field(default=2048, ge=128, le=8192)
    min_core_atoms: int = Field(default=3, ge=1)
    mcs_timeout_seconds: int = Field(default=10, ge=1, le=30)
    decomposition_timeout_seconds: int = Field(default=10, ge=1, le=30)
    series: list[ExpertSeries] = Field(default_factory=list, max_length=200)


@dataclass(frozen=True)
class Structure:
    compound_id: str
    graph: str
    sources: list[dict]


class ChemistryPort(Protocol):
    version: str

    def analyze(
        self, structures: list[Structure], settings: AnalysisSettings,
        checkpoint: Callable[[], None],
    ) -> dict: ...
