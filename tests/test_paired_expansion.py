from rdkit import Chem

from test_markush import generate, identifier
from backend.app.markush_chemistry import Assembler
from backend.app.markush_types import MarkushModel
from backend.app.markush_engine import RDKitMarkushEngine
from backend.app.markush_hierarchy import compare_formulas


def paired_inputs():
    core = "O=C([*:1])N(C[*:3])[*:2]"
    assignments = [{"R1+R2": "[*:1]CCC[*:2]", "R3": "C[*:3]"},
                   {"R1+R2": "[*:1]CCCC[*:2]", "R3": "F[*:3]"}]
    assembler = Assembler(Chem.MolFromSmiles(core), core,
                          {"R1+R2": ["R1", "R2"], "R3": ["R3"]})
    compounds, matrix = [], []
    for index, groups in enumerate(assignments, 1):
        graph, issue = assembler.assemble(groups)
        assert graph is not None and issue is None
        key = identifier(index)
        compounds.append({"compound_id": key, "graph": graph,
                          "sources": [{"evidence_id": identifier(index + 100)}]})
        matrix.append({"compound_id": key, "roundtrip_verified": True,
                       "has_two_point_fragments": True,
                       "core": {"smiles": core},
                       "groups": {label: {"smiles": value} for label, value in groups.items()}})
    # Explicit finite fixture: expected ring sizes and R3 values are independent of the engine.
    series = {"name": "test", "compound_ids": [row["compound_id"] for row in compounds],
              "warnings": [], "r_group_matrix": matrix,
              "selected_core_id": "fixture", "cores": [{"core_id": "fixture", "smarts": core,
                                                          "status": "VERIFIED_DECOMPOSITION"}]}
    return series, {"compounds": compounds, "observations": {}, "links": []}


def test_finite_paired_expansion():
    data = paired_inputs()
    result = generate(data, expand_paired_groups=True)
    assert [row["level"] for row in result["variants"]] == ["A", "B"], result
    assert [row["space"]["exact_distinct_structures"] for row in result["variants"]] == [2, 4]
    a, b = [MarkushModel.model_validate(row["model"]) for row in result["variants"]]
    assert compare_formulas(a, b)["relation"] == "SUBSET"
    engine = RDKitMarkushEngine()
    assert engine.match(a, "O=C1N(CF)CCC1").status == "NO_MATCH"
    assert engine.match(b, "O=C1N(CF)CCC1").status == "MATCH"
    assert engine.match(b, "O=C1N(CF)CCCCC1").status == "NO_MATCH"
    assert engine.match(b, "O=C1N(CF)CCCCC1", limit=1).status == "UNKNOWN"


def test_paired_exclusion_preserves_correlations():
    data = paired_inputs()
    result = generate(data, expand_paired_groups=True, exclusions=[{
        "groups": {"R1+R2": "[*:1]CCC[*:2]", "R3": "F[*:3]"},
        "approval": {"reviewer_id": "fixture-expert", "rationale": "Excluded test combination"},
    }])
    b = MarkushModel.model_validate(result["variants"][-1]["model"])
    assert b.level == "B"
    assert RDKitMarkushEngine().match(b, "O=C1N(CF)CCC1").status == "NO_MATCH"
