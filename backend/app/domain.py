from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, ContextManager, Protocol


class Problem(Exception):
    def __init__(self, code: str, message: str, status: int = 422, *, stage: str = "intake"):
        super().__init__(message)
        self.code = code
        self.status = status
        self.stage = stage

    def detail(self) -> dict[str, str]:
        return {"code": self.code, "message": str(self), "stage": self.stage}


@dataclass(frozen=True)
class StagedFile:
    path: Path
    sha256: str
    size: int


class StoragePort(Protocol):
    def stage(self, stream: BinaryIO) -> ContextManager[StagedFile]: ...
    def publish(self, staged: StagedFile) -> str: ...
    def verify(self, key: str, sha256: str, size: int) -> None: ...
    def read(self, key: str, sha256: str, size: int) -> bytes: ...
