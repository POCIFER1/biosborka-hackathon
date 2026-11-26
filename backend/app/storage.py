import hashlib
import os
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import BinaryIO

from backend.app.domain import Problem, StagedFile


class LocalStorage:
    def __init__(self, root: Path, max_bytes: int):
        self.root = root.resolve()
        self.max_bytes = max_bytes

    @contextmanager
    def stage(self, stream: BinaryIO):
        self.root.mkdir(parents=True, exist_ok=True)
        temp = NamedTemporaryFile(dir=self.root, prefix=".upload-", delete=False)
        path = Path(temp.name)
        digest = hashlib.sha256()
        size = 0
        try:
            with temp:
                while chunk := stream.read(256 * 1024):
                    size += len(chunk)
                    if size > self.max_bytes:
                        raise Problem("FILE_TOO_LARGE", "Upload exceeds the size limit", 413)
                    digest.update(chunk)
                    temp.write(chunk)
                if not size:
                    raise Problem("EMPTY_FILE", "Upload is empty")
                temp.flush()
                os.fsync(temp.fileno())
            yield StagedFile(path, digest.hexdigest(), size)
        finally:
            path.unlink(missing_ok=True)

    def publish(self, staged: StagedFile) -> str:
        key = staged.sha256
        try:
            destination = self.root / key
            if os.name == "nt":
                # Windows rename fails if the destination already exists.
                staged.path.rename(destination)
            else:
                os.link(staged.path, destination)
        except FileExistsError:
            self.verify(key, key, staged.size)
        if os.name == "posix":
            fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        return key

    @contextmanager
    def _open_original(self, key: str, sha256: str, size: int):
        if key != sha256 or len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            raise Problem("INVALID_STORAGE_KEY", "Invalid storage key", 500)
        try:
            with (self.root / key).open("rb") as original:
                if os.fstat(original.fileno()).st_size != size:
                    raise Problem("CHECKSUM_MISMATCH", "Original size differs", 500)
                yield original
        except FileNotFoundError as exc:
            raise Problem("ORIGINAL_MISSING", "Original is missing", 500) from exc
        except OSError as exc:
            raise Problem("STORAGE_UNAVAILABLE", "Original cannot be read", 503) from exc

    def verify(self, key: str, sha256: str, size: int) -> None:
        with self._open_original(key, sha256, size) as original:
            if hashlib.file_digest(original, "sha256").hexdigest() != sha256:
                raise Problem("CHECKSUM_MISMATCH", "Original checksum differs", 500)

    def read(self, key: str, sha256: str, size: int) -> bytes:
        with self._open_original(key, sha256, size) as original:
            content = original.read(size + 1)
            if len(content) != size or hashlib.sha256(content).hexdigest() != sha256:
                raise Problem("CHECKSUM_MISMATCH", "Original checksum differs", 500)
            return content
