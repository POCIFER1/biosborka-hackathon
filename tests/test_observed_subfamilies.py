from backend.app.markush_hierarchy import compare_formulas
from backend.app.markush_types import MarkushModel
from backend.app.observed_subfamilies import observed_subfamilies
from test_markush import generate, inputs


def test_observed_subfamilies_are_strict_disjoint_finite_narrowings():
    data = inputs(["Fc1ncc(C)cc1", "Fc1ncc(CC)cc1", "Clc1ncc(C)cc1", "Clc1ncc(CC)cc1"])
    root = MarkushModel.model_validate(generate(data)["variants"][0]["model"])
    candidates = observed_subfamilies(root)
    assert len(candidates) == 2
    assert all(item["new_structures"] == 0 and item["status"] == "PROPOSED_OBSERVED_ONLY"
               and item["relation"]["relation"] == "SUBSET"
               and item["relation"]["proof"]["child_size"] == 2 for item in candidates)
    assert compare_formulas(candidates[0]["model"], candidates[1]["model"])["relation"] == "DISJOINT"
