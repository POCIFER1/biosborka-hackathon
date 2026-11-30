import json
import os
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.app.knowledge import verified_guidance
from backend.app.knowledge_corpus import embed_texts, spans, unit_vector
from backend.app.knowledge_types import FRAGMENT_SIZE, PROMPT_VERSION, Citation, ContextRequest
from backend.app.local_llm import OllamaExtractor


def example_citation(quote="An appendix is a supplementary section."):
    return Citation(
        fragment_id=uuid4(), source="https://example.org/guide", document="Fixture",
        version="1", published_on="2025-01-01", jurisdiction="WO", area="drafting",
        kind="DEFINITION", locator="section 1", original_sha256="a" * 64,
        start=14, end=14 + len(quote), quote=quote,
    )


class FakeLLM:
    version = "fake:test"

    def __init__(self, failure=False):
        self.failure = failure
        self.calls = 0

    def extract(self, *, text, schema, prompt_version):
        self.calls += 1
        assert prompt_version == PROMPT_VERSION
        assert "entries" in schema["properties"]
        excerpt = json.loads(text)["excerpts"][0]
        assert set(excerpt) == {"fragment_id", "quote"}
        if self.failure:
            return "{malformed"
        return json.dumps({"entries": [
            {**excerpt, "kind": "DEFINITION"},
            {"fragment_id": excerpt["fragment_id"], "kind": "DEFINITION", "quote": "invented"},
            {"fragment_id": str(uuid4()), "kind": "DEFINITION", "quote": excerpt["quote"]},
        ]})


def test_guidance_requires_exact_quote_and_allowed_fragment():
    citation = example_citation()
    llm = FakeLLM()
    guidance, issues = verified_guidance(llm, [citation])
    assert llm.calls == 1
    assert [(item.quote, item.start, item.end) for item in guidance] == [
        (citation.quote, citation.start, citation.end),
    ]
    assert [item.code for item in issues] == ["GUIDANCE_CITATION_UNVERIFIED"] * 2


def test_malformed_guidance_returns_warning_without_model_output():
    guidance, issues = verified_guidance(FakeLLM(failure=True), [example_citation()])
    assert guidance == []
    assert [item.code for item in issues] == ["GUIDANCE_UNAVAILABLE"]


def test_split_preserves_unicode_and_exact_offsets():
    source = "Первый абзац.\nВторой абзац. café\n" * 100
    ranges = list(spans(source))
    assert len(ranges) > 1
    assert "".join(source[start:end] for start, end in ranges) == source
    assert all(end - start <= FRAGMENT_SIZE for start, end in ranges)
    assert ranges[0][1] == ranges[1][0]


@pytest.mark.parametrize("vector", [[0], [], [float("nan")], [True]])
def test_invalid_embedding_is_rejected(vector):
    with pytest.raises(ValueError):
        unit_vector(vector)


def test_embedding_count_and_normalization():
    class FakeEmbedding:
        def embed(self, texts):
            return [[3.0, 4.0]]

    assert embed_texts(FakeEmbedding(), ["guide"]) == [[0.6, 0.8]]
    with pytest.raises(ValueError, match="count"):
        embed_texts(FakeEmbedding(), ["guide", "example"])


def test_inverted_date_range_is_rejected():
    with pytest.raises(ValidationError, match="published_from"):
        ContextRequest(query="guide", purpose="MARKUSH", published_from="2026-01-01",
                       as_of="2025-01-01")


def test_real_ollama_guidance_with_synthetic_excerpt():
    model = os.environ.get("CHIMRAR_TEST_OLLAMA_MODEL")
    if not model:
        pytest.skip("Set CHIMRAR_TEST_OLLAMA_MODEL for the local-only smoke test")
    citation = example_citation()
    guidance, issues = verified_guidance(
        OllamaExtractor(model, int(os.environ.get("CHIMRAR_OLLAMA_PORT", "11434"))),
        [citation],
    )
    assert guidance, [item.code for item in issues]
    assert not issues
    assert all(item.quote in citation.quote and item.fragment_id == citation.fragment_id
               for item in guidance)
