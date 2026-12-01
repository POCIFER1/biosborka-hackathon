import json
from hashlib import sha256
from io import BytesIO

import pytest
from docx import Document

from backend.app.domain import Problem
from backend.app.patent_english import (
    checked_translation, english_content, require_english, stored_transform, translate_text,
)
from backend.app.patent_docx import assemble_docx


class Translator:
    version = "fixture-v1"

    def __init__(self, value):
        self.value = value
        self.calls = 0

    def extract(self, **kwargs):
        self.calls += 1
        return json.dumps({"english": self.value})


def artifact(key, context, generate):
    return generate()


def test_numeric_verification_blocks_changed_values_and_partial_translation():
    assert checked_translation("Материал 10,5 mg", "Material 10.5 mg") == "Material 10.5 mg"
    for text in ("Material 99 mg", "Материал 10.5 mg", ""):
        with pytest.raises(Problem):
            checked_translation("Материал 10,5 mg", text)
    with pytest.raises(Problem):
        require_english("Title А")
    require_english("Compound 1: IC50 = 10 µM")


def test_translation_requires_model_and_rejects_bad_candidate():
    assert translate_text("English text", None, artifact) == "English text"
    with pytest.raises(Problem, match="CHIMRAR_OLLAMA_MODEL"):
        translate_text("Материал 10 mg", None, artifact)
    llm = Translator("Material 99 mg")
    with pytest.raises(Problem, match="failed verification"):
        translate_text("Материал 10 mg", llm, artifact)
    assert llm.calls == 3


def test_translation_reuses_verified_artifact_and_preserves_original():
    cache = {}

    def saved(key, context, generate):
        if key not in cache:
            cache[key] = generate()
        return cache[key]

    llm = Translator("Material 10 mg")
    for _ in range(2):
        assert translate_text("Материал 10 mg", llm, saved) == "Material 10 mg"
    assert llm.calls == 1
    assert next(iter(cache.values()))["source"] == "Материал 10 mg"


def test_canonical_english_rendering_and_docx_agree_and_keep_source():
    source = "Материал 10 mg"
    payload = {"sections": [{"name": "SUMMARY", "blocks": [
        {"id": "intro", "kind": "prose", "text": source, "fact_ids": ["f"]},
    ]}], "claims": []}
    translated = {"source": source, "english": "Material 10 mg"}
    payload["english_translations"] = {sha256(source.encode()).hexdigest(): translated}
    transform = stored_transform(payload)
    content = english_content(payload, transform)
    assert content[-1] == {"kind": "text", "text": "Material 10 mg",
                           "style": "Normal", "block_id": "intro"}
    document = Document(BytesIO(assemble_docx(payload, "en", text_transform=transform)))
    assert document.paragraphs[-1].text == "Material 10 mg"
    assert payload["sections"][0]["blocks"][0]["text"] == source
    payload["english_translations"] = {}
    with pytest.raises(Problem, match="Regenerate"):
        assemble_docx(payload, "en", text_transform=stored_transform(payload))


def test_english_edits_update_only_the_matching_rendered_block():
    from backend.app.patent_english import update_english_block
    payload = {"english_content": [
        {"kind": "text", "block_id": "first", "text": "Same text"},
        {"kind": "text", "block_id": "second", "text": "Same text"},
    ]}
    update_english_block(payload, {"id": "second", "kind": "prose", "text": "Updated text"})
    assert [item["text"] for item in payload["english_content"]] == ["Same text", "Updated text"]


def test_new_drafts_reject_russian_language_and_titles_before_accessing_inputs():
    from uuid import uuid4
    from backend.app.patent_drafts import enqueue_draft
    from backend.app.patent_types import DraftRequest
    for settings in (
        DraftRequest(approval_id=uuid4(), language="ru"),
        DraftRequest(approval_id=uuid4(), title="Заявка"),
    ):
        with pytest.raises(Problem) as failure:
            enqueue_draft(None, uuid4(), settings)
        assert failure.value.status == 422
