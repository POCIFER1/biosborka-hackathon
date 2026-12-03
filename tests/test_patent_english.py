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
    assert llm.calls == 2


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


def test_long_translation_preserves_numbers_and_reuses_completed_segments():
    class Model:
        version = 'segmented-control'
        calls = 0

        def extract(self, *, text, **kwargs):
            self.calls += 1
            assert len(text) <= 600
            return json.dumps({'english': text.replace('Материал', 'Material')})

    model, cache = Model(), {}
    source = ' '.join(f'Материал {number} mg.' for number in range(80))
    def saved(key, context, generate):
        if key not in cache:
            cache[key] = generate()
        return cache[key]
    result = translate_text(source, model, saved)
    assert result == source.replace('Материал', 'Material')
    assert model.calls > 1
    calls = model.calls
    assert translate_text(source, model, saved) == result
    assert model.calls == calls


def test_numeric_guard_prevents_a_model_from_turning_product_code_68_into_6_point_8():
    class Model:
        version = 'numeric-protection-control'
        calls = 0

        def extract(self, *, text, **kwargs):
            self.calls += 1
            return json.dumps({'english': text.replace('Раствор', 'Solution').replace('F-68', 'F-6.8')})
    model = Model()
    result = translate_text('Раствор F-68 10 mg', model, artifact)
    assert result == 'Solution F-68 10 mg'
    assert model.calls == 2


def test_numeric_guard_rejects_repeated_or_moved_protected_values():
    from backend.app.patent_english import restore_numbers
    for candidate in ('__PF_NUM_A__ __PF_NUM_A__', '__PF_NUM_B__ __PF_NUM_A__', '__PF_NUM_A__ 99 __PF_NUM_B__'):
        with pytest.raises(ValueError):
            restore_numbers(candidate, {'__PF_NUM_A__': '10', '__PF_NUM_B__': '20'})


def test_protected_values_preserve_source_punctuation():
    from backend.app.patent_english import restore_numbers
    assert restore_numbers('Material __PF_NUM_A__ mg', {'__PF_NUM_A__': '10,5'}) == 'Material 10,5 mg'
    assert restore_numbers('[__PF_NUM_A__,__PF_NUM_B__]', {'__PF_NUM_A__': '1,2', '__PF_NUM_B__': '4'}) == '[1,2,4]'


def test_chemical_locants_cannot_be_normalized_as_decimal_values():
    for source, wrong in [('Материал [1,2,4]', 'Material [1.2,4]'),
                          ('Материал 2,2-дифтор', 'Material 2.2-difluoro')]:
        with pytest.raises(Problem):
            checked_translation(source, wrong)
    assert checked_translation('Материал 2,2-дифтор', 'Material 2,2-difluoro')


def test_literal_spectral_labels_preserve_all_measurements_without_model():
    source = '¹H ЯМР (500 МГц, метанол-d₄): δ 7,27–7,19 (m, 4H).'
    assert translate_text(source, None, artifact) == '¹H NMR (500 MHz, methanol-d₄): δ 7,27–7,19 (m, 4H).'
    source = '¹H ЯМР (500 МГц, метанол-d₄): δ 7,91 (д, J = 9,7 Гц, 1H), 1,59 (уш. с, 3H).'
    assert translate_text(source, None, artifact) == '¹H NMR (500 MHz, methanol-d₄): δ 7,91 (d, J = 9,7 Hz, 1H), 1,59 (br.s, 3H).'
    assert translate_text('Соединение 36', None, artifact) == 'Compound 36'


def test_translation_cannot_turn_negative_temperature_positive():
    with pytest.raises(Problem):
        checked_translation('Хранить при −80 °C.', 'Store at 80 °C.')
    assert checked_translation('Хранить при −80 °C.', 'Store at -80 °C.')
    assert checked_translation('Материал F-68 при pH7,5.', 'Material F-68 at pH 7.5.')


def test_translation_guards_isotope_labels_and_known_reagent_substitutions():
    from backend.app.patent_english import protected_numbers, restore_numbers
    source = 'Меченый ¹³C₁₈-триолеин'
    text, replacements = protected_numbers(source)
    assert restore_numbers(text, replacements) == source
    assert '¹³' not in text and '₁₈' not in text
    assert checked_translation(source, 'Labeled ¹³C₁₈-triolein')
    for source, wrong in [('Меченый ¹³C₁₈-триолеин', 'Labeled ¹³C₂₁-triolein'),
                          ('Ослиные антитела', 'Goat antibodies'), ('Диолеин', 'Dioleate'),
                          ('Этилацетат и экстракция этилацетатом.', 'Ethyl acetate and extraction with diethyl ether.')]:
        with pytest.raises(Problem):
            checked_translation(source, wrong)


def test_failed_dense_passage_is_retried_in_smaller_verified_fragments():
    class Model:
        version = 'adaptive-control'
        calls = 0
        def extract(self, *, text, **kwargs):
            self.calls += 1
            if len(text) > 280:
                return '{"english":"A truncated procedure."}'
            return json.dumps({'english': text.replace('Материал', 'Material')})
    model, cache = Model(), {}
    def saved(key, context, generate):
        if key not in cache:
            cache[key] = generate()
        return cache[key]
    source = ' '.join(f'Материал {n} mg.' for n in range(30))
    assert translate_text(source, model, saved) == source.replace('Материал', 'Material')
    count = model.calls
    assert count > 2
    assert translate_text(source, model, saved) == source.replace('Материал', 'Material')
    assert model.calls == count


@pytest.mark.parametrize('model,prefill', [('qwen3:4b', True), ('qwen3:4b-instruct-2507', False), ('other:4b', False)])
def test_english_adapter_closes_hybrid_qwen_thinking_before_json(monkeypatch, model, prefill):
    from backend.app.local_llm import OllamaExtractor
    from backend.app.patent_english import SCHEMA, VERSION
    requests = []
    def post(port, path, body, **kwargs):
        requests.append(body)
        return {'done': True, 'done_reason': 'stop', 'message': {'content': '{"english":"Material 10 mg"}'}}
    monkeypatch.setattr('backend.app.local_llm._ollama_post', post)
    raw = OllamaExtractor(model).extract(text='Материал 10 mg', schema=SCHEMA, prompt_version=VERSION)
    assert json.loads(raw)['english'] == 'Material 10 mg'
    assert requests[0]['think'] is False
    assert len(requests[0]['messages']) == (3 if prefill else 2)
    if prefill:
        assert requests[0]['messages'][0]['content'].endswith('/no_think')
        assert requests[0]['messages'][-1] == {'role': 'assistant', 'content': '<think>\n\n</think>\n\n'}
