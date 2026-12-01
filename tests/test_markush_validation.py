from copy import deepcopy
from uuid import uuid4

from backend.app.db import MarkushVariant
from backend.app.markush_engine import RDKitMarkushEngine
from backend.app.markush_types import MarkushSettings
from backend.app.markush_validation import validate_variants
from test_markush import APPROVAL, MOLECULES, generate, identifier, inputs


def published(data, **options):
    return [MarkushVariant(id=uuid4(), level=row["level"], payload=row)
            for row in generate(data, **options)["variants"]]


def validate(data, variants, *, missing_evidence=(), **options):
    series, manifest = data
    sources = {ref["evidence_id"]: {"source_file_id": ref.get("source_file_id")}
               for compound in manifest["compounds"] for ref in compound["sources"]
               if ref["evidence_id"] not in missing_evidence}
    return validate_variants(
        variants, series, manifest, MarkushSettings(series_name="test", **options),
        sources, RDKitMarkushEngine(), lambda: None,
    )


def test_validation_recomputes_scope_compares_variants_and_reports_support_gaps():
    data = inputs()
    a, b = validate(data, published(data))["variants"]
    assert a["passed"] and b["passed"]
    assert [row["space"]["exact_distinct_structures"] for row in (a, b)] == [2, 4]
    assert b["comparison"]["verified_additional_structures"] == 2
    assert b["issues"][0]["severity"] == "WARNING"
    assert {gap["code"] for gap in b["support"]["compounds"][0]["gaps"]} == {
        "NO_CONFIRMED_SYNTHESIS", "NO_CONFIRMED_ACTIVITY",
    }


def test_validation_recomputes_paired_ports_and_blocks_changed_model():
    data = inputs(["FC1C(Cl)CCO1", "FC1C(Cl)COC1"], "[*:1]C(F)C(Cl)[*:2]")
    variant, = published(data)
    assert validate(data, [variant])["variants"][0]["passed"]
    variant.payload["model"]["group_ports"]["R1+R2"].reverse()
    report, = validate(data, [variant])["variants"]
    assert not report["passed"]
    assert any(issue.get("field") == "model" for issue in report["issues"])


def test_validation_blocks_tampered_formula_and_experimental_support():
    data = inputs()
    a, b = published(data)
    a.payload = deepcopy(a.payload)
    a.payload["model"]["sites"]["R1"]["bond"] = "TRIPLE"
    a.payload["coverage"][0]["status"] = "UNKNOWN"
    a.payload["support"]["compounds"][0]["assay_results"] = [{"normalized_value": "20"}]
    report_a, report_b = validate(data, [a, b])["variants"]
    assert not report_a["passed"]
    assert {row["field"] for row in report_a["issues"]} == {"model", "coverage", "support"}
    assert report_a["coverage"][0]["status"] == "MATCH"
    assert report_a["support"]["compounds"][0]["assay_results"] == []
    assert report_b["passed"]


def test_validation_blocks_an_excluded_target_and_preserves_its_evidence():
    data = inputs()
    options = {"exclusions": [{"groups": {"R1": "F[*:1]"}, "approval": APPROVAL}]}
    report = validate(data, published(data, **options), **options)
    assert report["status"] == "BLOCKED"
    excluded = next(row for row in report["variants"][0]["issues"]
                    if row["code"] == "COVERAGE_NO_MATCH")
    assert excluded["severity"] == "CRITICAL"
    assert excluded["compound_id"] == identifier(1)
    assert excluded["evidence_ids"] == [identifier(101)]


def test_validation_preserves_unknown_and_blocks_incomplete_scope_with_full_coverage():
    for molecules, expected in (([*MOLECULES, "CCO"], "UNKNOWN"), (MOLECULES, "MATCH")):
        data = inputs(molecules)
        options = {"enumeration_limit": 1}
        _, b = validate(data, published(data, **options), **options)["variants"]
        assert not b["passed"]
        assert b["coverage"][-1]["status"] == expected
        assert "SCOPE_INCOMPLETE" in {row["code"] for row in b["issues"]}


def test_validation_blocks_unresolvable_evidence_even_with_full_coverage():
    data = inputs()
    report = validate(data, published(data), missing_evidence=[identifier(101)])
    assert report["status"] == "BLOCKED"
    assert report["issues"][0]["code"] == "INVALID_FACT_EVIDENCE"
    assert report["issues"][0]["evidence_ids"] == [identifier(101)]
    assert all(row["status"] == "MATCH" for row in report["variants"][0]["coverage"])
