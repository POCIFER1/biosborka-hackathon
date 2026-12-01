from hashlib import sha256
from io import BytesIO
import json

from docx import Document
import pytest

from backend.app.document_translation import check_memory_budget, translate
from backend.app.document_translation import EnglishReviewTranslator


def test_memory_guard_blocks_model_before_loading():
    with pytest.raises(ValueError, match="Insufficient available RAM"):
        check_memory_budget(7_000_000_000, 6_550_000_000, 1024)
    check_memory_budget(9_000_000_000, 6_550_000_000, 1024)


def test_review_translation_cache_preserves_source_and_replays_without_model_calls(tmp_path, monkeypatch):
    class Extractor:
        model, port = "fixture-model", 11434
        calls = 0

        def preflight(self):
            self.calls += 1

    calls = []

    def request(port, model, paragraphs):
        calls.append(paragraphs)
        return {1: "Material 10 mg"}

    monkeypatch.setattr("backend.app.document_translation.request_translation", request)
    extractor = Extractor()
    translator = EnglishReviewTranslator(tmp_path, extractor)
    assert translator("Материал 10 mg") == "Material 10 mg"
    assert translator("Already English 20 mg") == "Already English 20 mg"
    replay = EnglishReviewTranslator(tmp_path, extractor)
    assert replay("Материал 10 mg") == "Material 10 mg"
    assert len(calls) == 1 and extractor.calls == 1
    assert next(iter(replay.report()["entries"].values()))["source"] == "Материал 10 mg"


def test_review_translation_blocks_missing_model_and_changed_numbers(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="CHIMRAR_OLLAMA_MODEL"):
        EnglishReviewTranslator(tmp_path, None)("Материал 10 mg")

    class Extractor:
        model, port = "fixture-model", 11434

        def preflight(self):
            pass

    calls = []

    def request(*args):
        calls.append(args)
        return {1: "Material 99 mg"}

    monkeypatch.setattr("backend.app.document_translation.request_translation", request)
    with pytest.raises(ValueError, match="failed verification"):
        EnglishReviewTranslator(tmp_path, Extractor())("Материал 10 mg")
    assert len(calls) == 3
    assert not (tmp_path / "english-translation.json").exists()


def test_translation_seed_preserves_provenance_and_commits_new_paragraphs(tmp_path, monkeypatch):
    document = Document()
    document.add_paragraph("Исходный текст 10 mg")
    document.add_paragraph("Новый текст 20 mg")
    stream = BytesIO()
    document.save(stream)
    path = tmp_path / "source.docx"
    path.write_bytes(stream.getvalue())
    seed, output = tmp_path / "seed", tmp_path / "output"
    seed.mkdir()
    output.mkdir()
    (seed / "source.translation.json").write_text(json.dumps({
        "sha256": sha256(stream.getvalue()).hexdigest(), "model": "reviewed-seed",
        "paragraphs": {"1": "Original text 10 mg"}}))
    calls = []

    def fake_translation(port, model, paragraphs):
        calls.append(paragraphs)
        return {2: "New text 20 mg"}

    monkeypatch.setattr("backend.app.document_translation.request_translation", fake_translation)
    cache = translate(path, output, 11434, "fixture-model", seed)
    assert cache["paragraphs"] == {"1": "Original text 10 mg", "2": "New text 20 mg"}
    assert cache["paragraph_provenance"] == {"1": "reviewed-seed", "2": "fixture-model"}
    assert calls[0][0][0] == 2
    translate(path, output, 11434, "fixture-model", seed)
    assert len(calls) == 1
