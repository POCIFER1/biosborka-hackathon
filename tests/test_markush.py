from uuid import UUID

import pytest
from pydantic import ValidationError
from rdkit import Chem

from backend.app.chemical_types import AnalysisSettings, ExpertSeries, Structure
from backend.app.markush_engine import RDKitMarkushEngine
from backend.app.markush_types import MarkushModel, MarkushSettings
from backend.app.match_structures import exact_graph
from backend.app.rdkit_analysis import RDKitEngine
from backend.app.sar import assay_context, sar_for_series

CORE = "[*:1]c1ncc([*:2])cc1"
MOLECULES = ["Fc1ncc(C)cc1", "Clc1ncc(O)cc1"]
APPROVAL = {"reviewer_id": "expert-test", "rationale": "Synthetic series rule."}


def identifier(number):
    return str(UUID(int=number))


def inputs(smiles=MOLECULES, core=CORE, *, observations=None, links=None):
    compounds = [{"compound_id": identifier(i), "graph": exact_graph(smiles=value),
                  "sources": [{"evidence_id": identifier(i + 100)}]}
                 for i, value in enumerate(smiles, 1)]
    settings = AnalysisSettings(series=[ExpertSeries(
        name="test", compound_ids=[row["compound_id"] for row in compounds],
        core_smarts=core, reviewer_id="expert-test", rationale="Synthetic test series",
    )])
    analysis = RDKitEngine().analyze([Structure(**row) for row in compounds], settings, lambda: None)
    series, = analysis["series"]
    assert series["name"] == "test"
    manifest = {"compounds": compounds, "observations": observations or {}, "links": links or []}
    series["sar"] = sar_for_series(series, manifest["observations"])
    return series, manifest


def generate(data, **settings):
    engine = RDKitMarkushEngine()
    return engine.generate(*data, MarkushSettings(series_name="test", **settings), lambda: None)


def test_markush_uses_the_selected_core_when_other_viable_candidates_are_present():
    series, manifest = inputs()
    expected = generate((series, manifest))
    series["cores"].append({"core_id": "alternative", "smarts": "CC",
                            "status": "VERIFIED_DECOMPOSITION"})
    assert generate((series, manifest)) == expected


def test_two_point_markush_a_matches_only_observed_port_orientations():
    observed = ["FC1C(Cl)CCO1", "FC1C(Cl)COC1"]
    series, manifest = inputs(observed, "[*:1]C(F)C(Cl)[*:2]")
    assert not series["unmatched"]
    result = generate((series, manifest))
    assert result["status"] == "CANDIDATES_READY"
    variant, = result["variants"]
    assert variant["level"] == "A" and variant["space"]["exact_distinct_structures"] == 2
    assert variant["support"]["verified_unobserved_structures"] == 0
    model = MarkushModel.model_validate(variant["model"])
    assert model.group_ports == {"R1+R2": ["R1", "R2"]}
    engine = RDKitMarkushEngine()
    assert all(engine.match(model, smiles).status == "MATCH" for smiles in observed)
    assert engine.match(model, observed[0], limit=1).status == "UNKNOWN"

    bridge = series["r_group_matrix"][0]["groups"]["R1+R2"]["smiles"]
    fragment = Chem.MolFromSmiles(bridge)
    for atom in fragment.GetAtoms():
        if atom.GetAtomicNum() == 0:
            atom.SetAtomMapNum(3 - atom.GetAtomMapNum())
    core = Chem.MolFromSmiles(model.mapped_core_smiles)
    swapped = Chem.RemoveHs(Chem.molzip(Chem.CombineMols(core, fragment)))
    assert engine.match(model, Chem.MolToCXSmiles(swapped)).status == "NO_MATCH"
    with pytest.raises(ValidationError):
        MarkushModel.model_validate({**variant["model"], "group_ports": {"R1+R2": ["R2", "R1"]}})
    with pytest.raises(ValidationError):
        MarkushModel.model_validate({**variant["model"], "level": "B"})


def test_aromatic_two_point_markush_roundtrips_from_published_model():
    observed = ["c1ccccc1Cn1cccc1", "c1ccccc1Cn1ccc(C)c1"]
    data = inputs(observed, "c1ccccc1C[#7]")
    variant, = generate(data)["variants"]
    model = MarkushModel.model_validate_json(MarkushModel.model_validate(variant["model"]).model_dump_json())
    assert {site.bond for site in model.sites.values()} == {"AROMATIC"}
    assert variant["space"]["exact_distinct_structures"] == len(observed)
    engine = RDKitMarkushEngine()
    assert all(engine.match(model, target).status == "MATCH" for target in observed)
    incomplete = (data[0], {**data[1], "compounds": data[1]["compounds"][:1]})
    assert not generate(incomplete)["variants"]


def test_typed_fragment_markush_rebuilds_scope_and_rejects_changed_assignment():
    targets = ["FC1C(Cl)OCC1", "FC1C(Cl)OCCC1"]
    data = inputs(targets, "[*:1]C(F)C(Cl)[*:2]")
    options = {"scaffold_source": "fragment_scaffold"}
    variant, = generate(data, **options)["variants"]
    model = MarkushModel.model_validate(variant["model"])
    assert model.group_kinds == {"R1+R2": "LINKER"}
    assert variant["space"]["exact_distinct_structures"] == len(targets)
    engine = RDKitMarkushEngine()
    assert all(engine.match(model, target).status == "MATCH" for target in targets)
    assert engine.match(model, "FC1C(Cl)OCCCC1").status == "NO_MATCH"
    wrong_kind = model.model_copy(update={"group_kinds": {"R1+R2": "RING"}})
    assert engine.match(wrong_kind, targets[0]).status == "UNKNOWN"

    assignments = data[0]["fragment_scaffold"]["observed_assignments"]
    assignments[0]["groups"] = assignments[1]["groups"]
    result = generate(data, **options)
    assert not result["variants"]
    assert "MARKUSH_ROUNDTRIP_MISMATCH" in {issue["code"] for issue in result["issues"]}


def test_generates_observed_recombined_and_approved_class_levels():
    data = inputs()
    options = {
        "rule_version": "test-v2",
        "classes": [{"name": "selected halogens", "site": "R1", "smarts": "[F,Cl,Br][#0]",
                     "members": ["F[*:1]", "Cl[*:1]", "Br[*:1]"],
                     "approval": {**APPROVAL, "evidence_ids": [identifier(101)]}}],
    }
    result = generate(data, **options)
    assert result == generate(data, **options)
    assert result["issues"] == []
    assert result["status"] == "CANDIDATES_READY"
    a, b, c = result["variants"]
    assert [v["level"] for v in result["variants"]] == ["A", "B", "C"]
    assert [v["space"]["exact_distinct_structures"] for v in (a, b, c)] == [2, 4, 6]
    assert all(v["status"] == "PENDING_REVIEW" and v["full_target_coverage"] for v in (a, b, c))
    assert a["model"]["rule_version"] == "test-v2"
    assert a["model"]["observed_combinations"] == [
        {"R1": "F[*:1]", "R2": "C[*:2]"}, {"R1": "Cl[*:1]", "R2": "O[*:2]"},
    ]
    assert {row["status"] for row in b["support"]["unobserved_examples"]} == {"HYPOTHESIS"}
    assert c["comparison"]["verified_additional_structures"] == 2
    assert c["model"]["classes"][0]["approval"]["evidence_ids"] == [identifier(101)]
    assert set(c["model"]["sites"]) == {"R1", "R2"}


def test_exclusions_can_remove_cross_combinations_and_prevent_fake_b():
    result = generate(inputs(), exclusions=[
        {"groups": {"R1": first, "R2": second}, "approval": APPROVAL}
        for first, second in [("[*:1]F", "O[*:2]"), ("Cl[*:1]", "C[*:2]")]
    ])
    assert [v["level"] for v in result["variants"]] == ["A"]
    assert {"NO_DISTINCT_B", "NO_APPROVED_CLASS_RULES"} <= {issue["code"] for issue in result["issues"]}


def test_published_model_can_be_evaluated_independently():
    a, b = (MarkushModel.model_validate(v["model"]) for v in generate(inputs())["variants"])
    engine = RDKitMarkushEngine()
    graph = "Fc1ncc(O)cc1"
    assert engine.match(a, graph).status == "NO_MATCH"
    match = engine.match(b, graph)
    assert match.status == "MATCH"
    assert match.matching_combinations == [{"R1": "F[*:1]", "R2": "O[*:2]"}]
    assert engine.match(b, "CCO", limit=1).status == "UNKNOWN"


def test_exclusion_does_not_silently_remove_a_target_compound():
    result = generate(inputs(), exclusions=[
        {"groups": {"R1": "F[*:1]"}, "approval": APPROVAL},
    ])
    a = result["variants"][0]
    assert not a["full_target_coverage"]
    assert [r["status"] for r in a["coverage"]] == ["NO_MATCH", "MATCH"]
    assert result["status"] == "REVIEW_REQUIRED"
    assert "NO_VARIANT_COVERS_TARGET_SERIES" in {issue["code"] for issue in result["issues"]}


def test_unsupported_class_is_reported_without_using_it():
    result = generate(inputs(), classes=[
        {"name": "mismatched rule", "site": "R1", "smarts": "[F,Cl][#0]",
         "members": ["F[*:1]", "Br[*:1]"], "approval": APPROVAL},
    ])
    assert [row["level"] for row in result["variants"]] == ["A", "B"]
    assert any(issue["code"] == "UNSUPPORTED_CLASS_RULE" for issue in result["issues"])


def test_capped_expansion_reports_a_bound_and_unknown_coverage():
    result = generate(inputs([*MOLECULES, "CCO"]), enumeration_limit=1)
    a, b = result["variants"]
    assert a["coverage"][-1]["status"] == "NO_MATCH"
    assert b["coverage"][-1]["status"] == "UNKNOWN"
    assert b["space"]["combination_upper_bound"] == "4"
    assert b["space"]["combinations_scanned"] == 1
    assert b["space"]["exact_distinct_structures"] is None
    assert b["space"]["verified_distinct_structures"] == 3


def test_symmetric_assignments_are_checked_and_counted_as_one_graph():
    data = inputs(["Fc1ccc(F)cc1", "Clc1ccc(Cl)cc1", "Fc1ccc(Cl)cc1"],
                  "[*:1]c1ccc([*:2])cc1")
    a, b = generate(data)["variants"]
    assert a["coverage"][-1]["status"] == "NO_MATCH"
    assert b["coverage"][-1]["status"] == "MATCH"
    assert len(b["coverage"][-1]["matching_combinations"]) == 2
    assert b["space"]["combination_upper_bound"] == "4"
    assert b["space"]["exact_distinct_structures"] == 3
    assert b["support"]["verified_unobserved_structures"] == 0


def test_recombination_does_not_invent_unassigned_stereochemistry():
    data = inputs(["CC(O)(F)F", "CC(O)(Cl)Cl"], "CC(O)([*:1])[*:2]")
    result = generate(data)
    a, = result["variants"]
    assert a["full_target_coverage"]
    issue = next(issue for issue in result["issues"] if issue["code"] == "NO_DISTINCT_B")
    assert issue["space"]["rejected_combinations"] == {"UNASSIGNED_STEREO": 2}


def test_invalid_exclusion_cannot_be_silently_discarded():
    result = generate(inputs(), exclusions=[
        {"groups": {"R1": "F[*:2]"}, "approval": APPROVAL},
    ])
    assert result["variants"] == []
    assert result["issues"] == [{"code": "INVALID_EXCLUSION", "sites": ["R1"]}]


def test_stereo_policy_distinguishes_enantiomers_and_unassigned_stereo():
    result = generate(inputs(["F[C@@H](Cl)CC", "F[C@H](Cl)CC", "FC(Cl)CC"],
                             "CC[C@@H](F)[*:1]"))
    a, = result["variants"]
    assert [row["status"] for row in a["coverage"]] == ["MATCH", "NO_MATCH", "NO_MATCH"]


def test_missing_or_unsupported_inputs_require_review():
    result = generate(inputs(["C1CCC1"], "CC"))
    assert result["variants"] == []
    assert result["status"] == "REVIEW_REQUIRED"
    assert {i["code"] for i in result["issues"]} == {"AMBIGUOUS_CORE_MAPPING", "NO_SUPPORTED_CORE"}


@pytest.mark.parametrize("weak_when, threshold", [("at_or_above", "9"), ("at_or_below", "11")])
def test_support_links_synthesis_assays_and_activity_warnings_without_excluding_coverage(
    weak_when, threshold,
):
    first, second = identifier(1), identifier(2)
    measurement = {"qualifier": "=", "normalized_value": "10", "normalized_unit": "nM"}
    observation = {
        "record_id": identifier(202), "evidence_id": identifier(302),
        "assay": assay_context(dict(assay_id="assay 1", target="test", endpoint="IC50",
                                    method="test", conditions="buffer")),
        "measurement": measurement, "specificity": "compound", "sample_form": None,
    }
    result = generate(inputs(observations={first: [observation]}, links=[
        {"target_id": first, "relation": "SYNTHESIS_OF", "status": "CONFIRMED_EXPERT",
         "record_id": identifier(201), "evidence_id": identifier(301)},
        {"target_id": second, "relation": "SYNTHESIS_OF", "status": "AMBIGUOUS",
         "evidence_id": identifier(303)},
    ]), activity_rules=[
        {"assay_id": "assay 1", "endpoint": "IC50", "unit": "nM",
         "weak_when": weak_when, "threshold": threshold},
    ])
    a = result["variants"][0]
    assert a["full_target_coverage"]
    supported, missing = a["support"]["compounds"]
    assert supported["evidence_ids"] == [identifier(n) for n in (101, 301, 302)]
    assert supported["warnings"] == [{"code": "WEAK_ACTIVITY", "record_id": identifier(202),
                                     "evidence_ids": [identifier(302)]}]
    assert supported["comparable_record_ids"] == [identifier(202)]
    assert {gap["code"] for gap in missing["gaps"]} == {"NO_CONFIRMED_ACTIVITY",
                                                       "NO_CONFIRMED_SYNTHESIS"}
