from copy import deepcopy

from backend.app.claim_tree import claim_tree_issues
from backend.app.patent_generation import build_draft
from test_patent_draft import fixture_draft


def test_claim_references_and_species_are_verified_independently():
    payload = build_draft(**fixture_draft())
    assert not claim_tree_issues(payload)
    altered = deepcopy(payload)
    altered["claims"][1]["structure"] = "CCO"
    assert "CLAIM_SPECIES_OUTSIDE_PARENT" in {row["code"] for row in claim_tree_issues(altered)}
    altered = deepcopy(payload)
    altered["claims"][0]["dependency_ids"] = ["claim-2"]
    codes = {row["code"] for row in claim_tree_issues(altered)}
    assert {"CLAIM_DEPENDENCY_CYCLE", "CLAIM_FORWARD_DEPENDENCY"} <= codes
