from typing import Protocol


class LLMPort(Protocol):
    version: str

    def extract(self, *, text: str, schema: dict, prompt_version: str) -> str: ...


class EmbeddingPort(Protocol):
    version: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...
