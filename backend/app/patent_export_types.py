from uuid import UUID

from pydantic import Field

from backend.app.domain import Problem
from backend.app.markush_types import Label, Reason
from backend.app.parsing_types import Settings

STAGE = "patent_export"
IMPLEMENTATION = "patent-export-v4"


class SynthesisExportIssue(Problem):
    def __init__(self, code: str, message: str, source: dict):
        super().__init__(code, message, 422, stage=STAGE)
        self.source = source


class ExportRequest(Settings):
    expected_version: int = Field(ge=1)
    request_revision: UUID | None = None


class ExportAcceptance(Settings):
    reviewer_id: Label
    rationale: Reason
