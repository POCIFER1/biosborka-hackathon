from collections.abc import Iterator
from math import isfinite, sqrt
from uuid import UUID

from sqlalchemy import func, literal_column, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from backend.app.db import KnowledgeCorpus, KnowledgeFragment, KnowledgeOriginal
from backend.app.domain import Problem
from backend.app.intake import digest, require_project
from backend.app.knowledge_types import (
    FRAGMENT_SIZE, MAX_FRAGMENTS, MAX_HITS, STAGE, Attribution, Citation, ContextRequest,
    CorpusInput, CorpusVersion, text_sha256,
)
from backend.app.llm import EmbeddingPort

SEARCH_POOL = MAX_HITS * 4


def corpus_version(corpus: KnowledgeCorpus) -> CorpusVersion:
    return CorpusVersion(
        id=corpus.id, name=corpus.name, version=corpus.version, sha256=corpus.sha256,
        embedding_version=corpus.embedding_version,
    )


def spans(text: str) -> Iterator[tuple[int, int]]:
    start = 0
    while start < len(text):
        end = min(start + FRAGMENT_SIZE, len(text))
        if end < len(text):
            floor = start + FRAGMENT_SIZE // 2
            split = max(text.rfind("\n", floor, end), text.rfind(" ", floor, end))
            if split >= floor:
                end = split + 1
        if text[start:end].strip():
            yield start, end
        start = end


def unit_vector(vector: list[float]) -> list[float]:
    if not 1 <= len(vector) <= 4096 or not all(
        type(value) in (int, float) and isfinite(value) and abs(value) <= 1e20
        for value in vector
    ):
        raise ValueError("Invalid embedding")
    scale = sqrt(sum(value * value for value in vector))
    if not scale:
        raise ValueError("Embedding has zero norm")
    return [value / scale for value in vector]


def embed_texts(port: EmbeddingPort, texts: list[str]) -> list[list[float]]:
    vectors = port.embed(texts)
    if len(vectors) != len(texts):
        raise ValueError("Embedding count mismatch")
    return [unit_vector(vector) for vector in vectors]


def import_corpus(
    db: Session, spec: CorpusInput, embeddings: EmbeddingPort | None = None,
) -> CorpusVersion:
    if spec.project_id is not None:
        require_project(db, spec.project_id)
    key = dict(project_id=spec.project_id, name=spec.name, version=spec.version)
    version = embeddings.version if embeddings is not None else None
    checksum = digest({"spec": spec.model_dump(mode="json"), "embedding_version": version})
    existing = select(KnowledgeCorpus).filter_by(**key)

    def checked(item: KnowledgeCorpus) -> CorpusVersion:
        if item.sha256 != checksum:
            raise Problem("CORPUS_VERSION_CONFLICT", "Publish changes under a new version", 409,
                          stage=STAGE)
        return corpus_version(item)

    found = db.scalar(existing)
    if found is not None:
        return checked(found)
    chunks = [(index, start, end, excerpt.text[start:end])
              for index, excerpt in enumerate(spec.excerpts)
              for start, end in spans(excerpt.text)]
    if len(chunks) > MAX_FRAGMENTS:
        raise Problem("CORPUS_TOO_LARGE", f"A corpus can contain up to {MAX_FRAGMENTS} fragments",
                      stage=STAGE)
    vectors = []
    if embeddings is not None:
        try:
            for offset in range(0, len(chunks), 16):
                batch = [text for _, _, _, text in chunks[offset:offset + 16]]
                vectors.extend(embed_texts(embeddings, batch))
            if len({len(vector) for vector in vectors}) != 1:
                raise ValueError("Inconsistent embedding dimensions")
        except (ValueError, TypeError, OSError, OverflowError):
            raise Problem("EMBEDDING_IMPORT_FAILED", "Corpus embeddings could not be generated",
                          503, stage=STAGE) from None

    corpus = db.scalars(insert(KnowledgeCorpus).values(
        **key, sha256=checksum, embedding_version=version,
    ).on_conflict_do_nothing(constraint="uq_knowledge_corpus_version")
        .returning(KnowledgeCorpus)).one_or_none()
    if corpus is None:
        return checked(db.scalars(existing).one())
    originals = [
        KnowledgeOriginal(corpus_id=corpus.id, **item.model_dump(mode="json", exclude={"published_on"}),
                          published_on=item.published_on, sha256=text_sha256(item.text))
        for item in spec.excerpts
    ]
    db.add_all(originals)
    db.flush()
    db.add_all(
        KnowledgeFragment(original_id=originals[index].id, start=start, end=end, text=text,
                          embedding=vectors[position] if vectors else None)
        for position, (index, start, end, text) in enumerate(chunks)
    )
    return corpus_version(corpus)


def accessible_corpus(
    db: Session, project_id: UUID, corpus_id: UUID | None,
) -> KnowledgeCorpus | None:
    if corpus_id is None:
        return None
    return db.scalar(select(KnowledgeCorpus).where(
        KnowledgeCorpus.id == corpus_id,
        or_(KnowledgeCorpus.project_id.is_(None), KnowledgeCorpus.project_id == project_id),
    ))


def rank_fragments(
    db: Session, corpus: KnowledgeCorpus, request: ContextRequest, vector: list[float] | None,
) -> tuple[list[UUID], bool]:
    query = select(KnowledgeFragment.id).join(KnowledgeOriginal).where(
        KnowledgeOriginal.corpus_id == corpus.id,
    )
    for field in ("source", "jurisdiction", "area", "kind"):
        value = getattr(request, field)
        if value is not None:
            query = query.where(getattr(KnowledgeOriginal, field) == str(value))
    if request.published_from is not None:
        query = query.where(KnowledgeOriginal.published_on >= request.published_from)
    if request.as_of is not None:
        query = query.where(KnowledgeOriginal.published_on <= request.as_of)

    terms = func.plainto_tsquery(literal_column("'simple'::regconfig"), request.query)
    exact = func.strpos(func.lower(KnowledgeFragment.text), func.lower(request.query)) > 0
    full_text = KnowledgeFragment.search_vector.bool_op("@@")(terms)
    lexical = list(db.scalars(query.where(or_(exact, full_text)).order_by(
        exact.desc(), func.ts_rank_cd(KnowledgeFragment.search_vector, terms).desc(),
        KnowledgeFragment.id,
    ).limit(SEARCH_POOL)))
    if vector is None:
        return lexical, True

    similarity = {}
    for key, stored in db.execute(query.add_columns(KnowledgeFragment.embedding)):
        if stored is None or len(stored) != len(vector):
            return lexical, False
        score = sum(left * right for left, right in zip(vector, stored, strict=True))
        if not isfinite(score):
            return lexical, False
        if score > 0:
            similarity[key] = score
    semantic = sorted(similarity, key=lambda key: (-similarity[key], key))[:SEARCH_POOL]
    scores: dict[UUID, float] = {}
    for ranking in (lexical, semantic):
        for position, key in enumerate(ranking, 1):
            scores[key] = scores.get(key, 0) + 1 / (60 + position)
    return sorted(scores, key=lambda key: (-scores[key], key)), True


def checked_citations(
    db: Session, corpus: KnowledgeCorpus, ranking: list[UUID], limit: int,
) -> tuple[list[Citation], list[UUID]]:
    rows = db.execute(select(KnowledgeFragment, KnowledgeOriginal).join(KnowledgeOriginal).where(
        KnowledgeOriginal.corpus_id == corpus.id, KnowledgeFragment.id.in_(ranking),
    ))
    sources = {fragment.id: (fragment, original) for fragment, original in rows}
    citations, rejected = [], []
    original_hashes = {}
    for key in ranking:
        if key not in sources:
            rejected.append(key)
            continue
        fragment, original = sources[key]
        if original.id not in original_hashes:
            original_hashes[original.id] = text_sha256(original.text)
        if (original.sha256 != original_hashes[original.id]
                or not 0 <= fragment.start < fragment.end <= len(original.text)
                or fragment.text != original.text[fragment.start:fragment.end]):
            rejected.append(key)
            continue
        attribution = Attribution.model_validate(original, from_attributes=True)
        citations.append(Citation(
            **attribution.model_dump(), fragment_id=key, original_sha256=original.sha256,
            start=fragment.start, end=fragment.end, quote=fragment.text,
        ))
        if len(citations) == limit:
            break
    return citations, rejected
