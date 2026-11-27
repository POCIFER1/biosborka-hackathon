import argparse
from pathlib import Path

from pydantic import ValidationError

from backend.app.domain import Problem
from backend.app.knowledge_corpus import import_corpus
from backend.app.knowledge_types import CorpusInput
from backend.app.local_llm import configured_embeddings
from backend.app.runtime import runtime

MAX_MANIFEST_BYTES = 8 * 1024 * 1024


def main() -> None:
    parser = argparse.ArgumentParser(description="Register a reviewed external knowledge corpus")
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--semantic", action="store_true", help="Build a local embedding index")
    args = parser.parse_args()
    try:
        with args.manifest.open("rb") as stream:
            content = stream.read(MAX_MANIFEST_BYTES + 1)
        if len(content) > MAX_MANIFEST_BYTES:
            parser.error("The corpus manifest exceeds 8 MiB")
        spec = CorpusInput.model_validate_json(content)
    except OSError:
        parser.error("Could not read the corpus manifest")
    except ValidationError as error:
        problems = error.errors(include_input=False, include_context=False, include_url=False)
        parser.error("Invalid corpus manifest: " + ", ".join(
            ".".join(map(str, issue["loc"])) or issue["type"] for issue in problems
        ))
    embeddings = configured_embeddings() if args.semantic else None
    if args.semantic and embeddings is None:
        parser.error("--semantic requires CHIMRAR_OLLAMA_EMBED_MODEL")
    sessions, _ = runtime()
    try:
        with sessions.begin() as db:
            version = import_corpus(db, spec, embeddings)
    except Problem as error:
        parser.error(f"{error.code}: {error}")
    print(version.model_dump_json())


if __name__ == "__main__":
    main()
