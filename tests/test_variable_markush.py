from test_markush import inputs, generate

from backend.app.markush_types import MarkushModel
from backend.app.markush_engine import RDKitMarkushEngine
from backend.app.markush_hierarchy import compare_formulas
from backend.app.patent_generation import CAPTIONS, formula_definition, definition_text
from backend.app.patent_generation import formula_picture, depict


def test_atom_ast_preserves_joint_states_and_proves_extension():
    source = ["Fc1cc(Cl)c(Br)cc1", "Fc1nc(Cl)c(Br)cc1", "Fc1cc(Cl)c(Br)nc1"]
    data = inputs(source, core=None)
    result = generate(data, scaffold_source="variable_scaffold")
    assert [row["level"] for row in result["variants"]] == ["A", "B"], result
    a, b = [MarkushModel.model_validate_json(MarkushModel.model_validate(
        row["model"]).model_dump_json()) for row in result["variants"]]
    assert len(a.atom_positions) == 2
    engine = RDKitMarkushEngine()
    assert all(engine.match(a, target).status == "MATCH" for target in source)
    assert engine.match(a, "Fc1nc(Cl)c(Br)nc1").status == "NO_MATCH"
    assert engine.match(b, "Fc1nc(Cl)c(Br)nc1").status == "MATCH"
    assert compare_formulas(a, b)["relation"] == "SUBSET"
    definition = formula_definition(b, CAPTIONS["en"])
    text = definition_text(definition, CAPTIONS["en"])
    assert "X1" in text and "aromatic CH" in text and "aromatic N" in text
    assert formula_picture(b, depict)
    assert engine.match(b, "Fc1nc(Cl)c(Br)nc1", limit=1).status == "UNKNOWN"


def test_changed_atom_assignment_cannot_be_published():
    data = inputs(["Fc1cc(Cl)c(Br)cc1", "Fc1nc(Cl)c(Br)cc1"], core=None)
    rows = data[0]["variable_scaffold"]["observed_assignments"]
    rows[0]["values"] = rows[1]["values"]
    result = generate(data, scaffold_source="variable_scaffold")
    assert not result["variants"]
    assert result["issues"][0]["code"] == "MARKUSH_ROUNDTRIP_MISMATCH"


def test_atom_and_r_group_correlations_are_preserved_in_one_ast():
    source = ["Fc1cc(Cl)c(Br)cc1C", "Fc1nc(Cl)c(Br)cc1CC", "Fc1cc(Cl)c(Br)cc1CCC"]
    data = inputs(source, core=None)
    result = generate(data, scaffold_source="variable_scaffold")
    assert result["variants"], (result, data[0].get("variable_scaffold"))
    a, b = [MarkushModel.model_validate(row["model"]) for row in result["variants"]]
    assert a.atom_positions and a.sites
    engine = RDKitMarkushEngine()
    assert all(engine.match(a, target).status == "MATCH" for target in source)
    assert engine.match(a, "Fc1nc(Cl)c(Br)cc1C").status == "NO_MATCH"
    assert engine.match(b, "Fc1nc(Cl)c(Br)cc1C").status == "MATCH"
