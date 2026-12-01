from backend.app.markush_hierarchy import compare_formulas
from backend.app.markush_types import MarkushModel
from test_markush import generate, inputs


def test_scope_proof_distinguishes_coverage_from_inclusion():
    variants = generate(inputs())["variants"]
    models = [MarkushModel.model_validate(item["model"]) for item in variants]
    assert len(models) >= 2
    a, b = models[:2]
    assert compare_formulas(a, b)["relation"] == "SUBSET"
    assert compare_formulas(b, a)["relation"] == "SUPERSET"
    assert compare_formulas(a, a)["relation"] == "EQUIVALENT"
    assert compare_formulas(a, b, limit=1)["relation"] == "UNKNOWN"


def test_distinct_observed_subfamilies_are_disjoint():
    model = MarkushModel.model_validate(generate(inputs())["variants"][0]["model"])
    a, b = [model.model_copy(update={"observed_combinations": [assignment]})
            for assignment in model.observed_combinations]
    assert compare_formulas(a, b)["relation"] == "DISJOINT"


def test_overlapping_scopes_do_not_become_parent_and_child():
    variant = generate(inputs(["Fc1ncc(C)cc1", "Clc1ncc(O)cc1", "Fc1ncc(O)cc1"]))["variants"][0]
    model = MarkushModel.model_validate(variant["model"])
    left = model.model_copy(update={"observed_combinations": model.observed_combinations[:2]})
    right = model.model_copy(update={"observed_combinations": model.observed_combinations[1:]})
    relation = compare_formulas(left, right)
    assert relation["relation"] == "OVERLAP"
    assert all(relation["proof"][key] for key in (
        "child_only_witness", "parent_only_witness", "intersection_witness"))
