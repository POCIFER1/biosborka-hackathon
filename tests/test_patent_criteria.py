from backend.app.patent_criteria import assess_patent_criteria


def test_chemical_coverage_never_establishes_legal_support():
    report = assess_patent_criteria({"support": {
        "verified_unobserved_structures": 10,
        "compounds": [{"compound_id": "one", "synthesis_refs": [],
                       "comparable_record_ids": []}],
    }})
    assert report["legal_compliance"] == "NOT_DETERMINED"
    assert report["scope_extension"]["experimental_support_inferred"] is False
    checks = {row["criterion"]: row for row in report["checks"]}
    assert checks["enablement"]["missing_confirmed_synthesis_ids"] == ["one"]
    assert checks["common_structure_and_use"]["missing_comparable_activity_ids"] == ["one"]
    assert checks["novelty"]["status"] == "NOT_SEARCHED"


def test_missing_report_is_unknown_not_zero_or_pass():
    report = assess_patent_criteria({})
    assert report["scope_extension"]["unobserved_structure_count"] is None
    assert all(row["status"] != "PASS" for row in report["checks"])
