from base64 import b64decode
from copy import deepcopy
from os import getenv

import pytest
from pydantic import ValidationError

from backend.app.activity_categories import classify
from backend.app.domain import Problem
from backend.app.knowledge_types import ContextBundle, fallback_for
from backend.app.markush_engine import RDKitMarkushEngine
from backend.app.markush_types import MarkushModel
from backend.app.patent_generation import CAPTIONS, build_draft, definition_text, formula_definition
from backend.app.patent_prose import PROMPT_VERSION, summary_suggestion
from backend.app.patent_types import ActivityProfile, DraftRequest
from backend.app.sar import assay_context
from test_markush import generate, identifier, inputs

PROFILE = {
    "assay_id": "assay-A", "endpoint": "IC50", "unit": "uM",
    "bands": [{"label": "A", "upper": "10"},
              {"label": "B", "lower": "10", "lower_inclusive": True}],
}


@pytest.mark.parametrize(("structures", "core"), [
    (["FC1C(Cl)CCO1", "FC1C(Cl)COC1"], "[*:1]C(F)C(Cl)[*:2]"),
    (["c1ccccc1Cn1cccc1", "c1ccccc1Cn1ccc(C)c1"], "c1ccccc1C[#7]"),
])
def test_observed_paired_groups_keep_their_ports_in_patent_definition_and_docx(structures, core):
    from io import BytesIO
    from docx import Document
    from backend.app.patent_docx import assemble_docx
    from backend.app.patent_generation import depict, formula_picture

    variant = generate(inputs(structures, core))["variants"][0]
    model = MarkushModel.model_validate(variant["model"])
    assert model.group_ports is not None and model.group_kinds is None
    definition = formula_definition(model, CAPTIONS["en"])
    text = definition_text(definition, CAPTIONS["en"])
    assert definition["group_ports"] == model.group_ports
    assert all(group in text for group in model.group_ports)
    block = {"kind": "formula", "definition": definition, "text": text,
             "image_png": formula_picture(model, depict)}
    document = Document(BytesIO(assemble_docx({"claims": [], "sections": [
        {"name": "DETAILED DESCRIPTION", "blocks": [block]}]}, "en")))
    assert len(document.inline_shapes) == 1
    assert all(group in '\n'.join(p.text for p in document.paragraphs) for group in model.group_ports)


def observation(qualifier, value, upper=None, *, unit="uM", endpoint="IC50"):
    return {
        "record_id": identifier(12), "evidence_id": identifier(112),
        "assay": assay_context({"assay_id": "assay-A", "endpoint": endpoint,
                                "protocol_ref": "P-A"}), "specificity": "compound",
        "raw_value": f"{qualifier}{value}", "raw_unit": unit,
        "measurement": {"qualifier": qualifier, "normalized_value": value,
                        "normalized_upper": upper, "normalized_unit": unit},
    }


@pytest.mark.parametrize(("qualifier", "value", "upper", "label", "status"), [
    ("=", "9.9999999999999999999999999999", None, "A", "ASSIGNED"),
    ("=", "10", None, "B", "ASSIGNED"),
    ("<", "10", None, "A", "ASSIGNED"),
    ("<=", "10", None, None, "INDETERMINATE"),
    (">", "10", None, "B", "ASSIGNED"),
    (">=", "10", None, "B", "ASSIGNED"),
    (">=", "9", None, None, "INDETERMINATE"),
    ("RANGE", "8", "10", None, "INDETERMINATE"),
    ("RANGE", "10", "20", "B", "ASSIGNED"),
    ("RANGE", "10", "9", None, "NO_NUMERIC_RESULT"),
    ("ND", None, None, None, "NO_NUMERIC_RESULT"),
    ("MISSING", None, None, None, "NO_NUMERIC_RESULT"),
])
def test_category_contains_the_entire_measurement(qualifier, value, upper, label, status):
    profile = ActivityProfile.model_validate(PROFILE)
    assert classify(observation(qualifier, value, upper), {
        ("assay-A", "IC50", "uM"): profile,
    }) == {"label": label, "status": status}


def test_profiles_preserve_gaps_and_validate_decimal_boundaries():
    profiles = {("assay-A", "IC50", "uM"): ActivityProfile.model_validate(PROFILE | {
        "bands": [{"label": "A", "upper": "5"}, PROFILE["bands"][1]],
    })}
    assert classify(observation("=", "8"), profiles)["status"] == "INDETERMINATE"
    assert classify(observation("<", "10", unit="nM"), profiles)["status"] == "NO_PROFILE"
    assert classify(observation("<", "10", endpoint="EC50"), profiles)["status"] == "NO_PROFILE"
    with pytest.raises(ValidationError, match="overlap"):
        ActivityProfile.model_validate(PROFILE | {
            "bands": [PROFILE["bands"][1], PROFILE["bands"][0] | {"upper_inclusive": True}],
        })
    with pytest.raises(ValidationError, match="Empty activity interval"):
        ActivityProfile.model_validate(PROFILE | {"bands": [{"label": "A", "lower": 1, "upper": 1}]})
    with pytest.raises(ValidationError, match="finite"):
        ActivityProfile.model_validate(PROFILE | {"bands": [{"label": "A", "upper": "NaN"}]})
    with pytest.raises(ValidationError, match="Duplicate activity profile"):
        DraftRequest(approval_id=identifier(900), activity_profiles=[PROFILE, PROFILE])


def fixture_draft(**options):
    first, second = identifier(1), identifier(2)
    synth = {"record_id": identifier(10), "evidence_id": identifier(110), "target_id": first,
             "relation": "SYNTHESIS_OF", "status": "CONFIRMED_EXPERT"}
    measurement = observation("<=", "10")
    data = inputs(links=[synth, synth | {"record_id": identifier(11), "status": "AMBIGUOUS"}])
    manifest = data[1] | {"observations": {first: [measurement]}}
    variant = generate(data)["variants"][options.pop("variant_index", 0)]
    sources = {identifier(n): {"source_file_id": identifier(n + 100), "locator": {"row": n}}
               for n in (101, 102, 110, 112)}
    settings = DraftRequest(approval_id=identifier(900), activity_profiles=[PROFILE], include_abstract=False,
                            language=options.pop("language", "en"))
    kwargs = dict(model=MarkushModel.model_validate(variant["model"]), approved_ids=(second, first),
                  approval_id=str(settings.approval_id), manifest=manifest,
                  approved_coverage=variant["coverage"], sources=sources,
                  synthesis_records={identifier(10): {"steps": "Procedure S", "characterization": "C",
                                                      "compound_id": "source code"}},
                  settings=settings, contexts={}, checkpoint=lambda: None)
    return kwargs | options


def test_formula_permission_for_description_does_not_authorize_claims():
    first = fixture_draft()
    second = fixture_draft(variant_index=1)
    members = tuple({"variant_id": str(index), "variant_hash": str(index),
                     "model": item["model"].model_dump(mode="json"),
                     "uses": ["DESCRIPTION", "CLAIMS"] if index == 1 else ["DESCRIPTION"]}
                    for index, item in enumerate((first, second), 1))
    payload = build_draft(**first, formula_members=members)
    formulas = [value for value in payload["fact_map"].values() if value["kind"] == "approved_markush"]
    assert len(formulas) == 2
    markush_claims = [item for item in payload["claims"] if item["kind"] == "MARKUSH"]
    assert len(markush_claims) == 1 and not markush_claims[0]["dependency_ids"]
    for claim in payload["claims"]:
        assert all("CLAIMS" in payload["fact_map"][key]["permitted_uses"]
                   for key in claim["fact_ids"]
                   if payload["fact_map"][key]["kind"] == "approved_markush")


def test_draft_uses_one_numbering_map_and_the_approved_formula_across_sections():
    kwargs = fixture_draft()
    draft = build_draft(**kwargs)
    assert draft == build_draft(**(kwargs | {"approved_ids": kwargs["approved_ids"][::-1]}))
    assert draft["numbering_map"] == {identifier(1): 1, identifier(2): 2}
    assert [item["name"] for item in draft["sections"]] == [
        "SUMMARY", "DETAILED DESCRIPTION", "EXAMPLES", "CLAIMS",
    ]
    summary, description, examples, claims = (item["blocks"] for item in draft["sections"])
    assert summary[1]["patent_numbers"] == [1, 2] == description[2]["patent_numbers"]
    assert summary[2]["assays"][0]["protocol_ref"] == "P-A"
    assert [row["patent_number"] for row in examples if row["kind"] == "compound"] == [1, 2]
    assert b64decode(examples[1]["image_png"]).startswith(b"\x89PNG")
    assert examples[1]["records"] == [{"steps": "Procedure S", "characterization": "C"}]
    result, = examples[-1]["rows"]
    assert result["patent_number"] == 1
    assert result["raw_value"] == "<=10" and result["measurement"]["normalized_value"] == "10"
    assert result["category"] == {"status": "INDETERMINATE", "label": None}
    assert draft["fact_map"][result["fact_id"]]["evidence_ids"] == [identifier(112)]
    independent, *dependent = draft["claims"]
    assert independent["definition"] == description[1]["definition"]
    assert independent["definition"]["permitted_combinations"] == kwargs["model"].observed_combinations
    assert description[1]["text"] in independent["text"]
    assert all(fragment in independent["text"] for fragments in kwargs["model"].group_definitions.values()
               for fragment in fragments)
    assert len(claims) == 3
    for claim in dependent:
        assert claim["dependency_ids"] == [independent["id"]]
        assert claim["patent_number"] == draft["numbering_map"][claim["compound_id"]]
        assert RDKitMarkushEngine().match(kwargs["model"], claim["structure"]).status == "MATCH"
    assert all(set(item["fact_ids"]) <= draft["fact_map"].keys()
               for section in draft["sections"] for item in section["blocks"])
    assert {row["code"] for row in draft["issues"]} == {
        "NO_CONFIRMED_SYNTHESIS", "NO_CONFIRMED_ACTIVITY", "NO_APPROVED_USE_CLAIM",
    }


def test_draft_refuses_missing_coverage_and_evidence():
    kwargs = fixture_draft()
    coverage = deepcopy(kwargs["approved_coverage"])
    coverage[0]["status"] = "UNKNOWN"
    with pytest.raises(Problem) as error:
        build_draft(**(kwargs | {"approved_coverage": coverage}))
    assert error.value.code == "DRAFT_INVALID_SERIES"
    del kwargs["sources"][identifier(112)]
    with pytest.raises(Problem) as error:
        build_draft(**kwargs)
    assert error.value.code == "DRAFT_MISSING_EVIDENCE"


def test_external_quotes_have_separate_provenance_and_explicit_section():
    context = ContextBundle.model_validate({
        "project_id": identifier(900), "run_id": identifier(901), "purpose": "PATENT_DRAFT",
        "status": "VERIFIED", "fallback": fallback_for("PATENT_DRAFT"),
        "corpus": {"id": identifier(902), "name": "test", "version": "1", "sha256": "test",
                   "embedding_version": None},
        "citations": [{"source": "https://example.com/ref", "document": "Test", "version": "1",
                       "published_on": "2024-01-01", "jurisdiction": "WO", "area": "drafting",
                       "kind": "GUIDELINE", "locator": "section A", "fragment_id": identifier(903),
                       "original_sha256": "test", "start": 0, "end": 13, "quote": "Example quote"}],
    })
    draft = build_draft(**fixture_draft(contexts={"BACKGROUND": context}, language="ru", variant_index=1))
    background, summary, *_ = draft["sections"]
    assert summary["blocks"][0]["text"].startswith("Описано")
    assert background["name"] == "BACKGROUND"
    excerpt, = background["blocks"]
    assert excerpt["citation"]["quote"] == "Example quote"
    key, = excerpt["fact_ids"]
    assert draft["fact_map"][key]["context_run_id"] == str(context.run_id)
    assert all(key not in claim["fact_ids"] for claim in draft["claims"])
    assert draft["claims"][0]["definition"]["permitted_combinations"] is None


def test_llm_placeholder_and_retry_leave_proposal_for_review():
    class FakeLLM:
        version = "fake-v1"
        responses = iter(['{"text":"{formula_ref} with 25 units"}',
                          '{"text":"The disclosure concerns compounds of {formula_ref}."}',
                          '{"text":"See {unknown}."}', '{"text":"No placeholder."}'])

        def extract(self, *, text, schema, prompt_version):
            assert text == "Language = en"
            assert "text" in schema["properties"] and prompt_version == PROMPT_VERSION
            return next(self.responses)

    fake = FakeLLM()
    result = summary_suggestion(fake, "en", "Formula (I)")
    assert result["status"] == "REVIEW_REQUIRED"
    assert result["fact_ids"] == ["formula"]
    assert result["text"] == "The disclosure concerns compounds of Formula (I)."
    assert summary_suggestion(fake, "en", "Formula (I)") is None


def test_draft_with_real_ollama(monkeypatch):
    from backend.app.local_llm import configured_extractor

    model = getenv("CHIMRAR_TEST_OLLAMA_MODEL")
    if not model:
        pytest.skip("Set CHIMRAR_TEST_OLLAMA_MODEL for local inference")
    monkeypatch.setenv("CHIMRAR_OLLAMA_MODEL", model)
    proposal = summary_suggestion(configured_extractor(), "en", "Formula (I)")
    assert proposal is not None
    assert "Formula (I)" in proposal["text"]
    assert proposal["status"] == "REVIEW_REQUIRED"
