from types import SimpleNamespace
from uuid import UUID, uuid4

from rdkit import Chem

from backend.app.chemical_analysis import build_manifest
from backend.app.chemical_types import AnalysisSettings, ExpertSeries, Structure
from backend.app.rdkit_analysis import RDKitEngine
from backend.app.sar import assay_context, sar_for_series

IDS = [UUID(int=i) for i in range(1, 5)]
MOLECULES = ["c1ccccc1", "Fc1ccccc1", "Clc1ccccc1", "CCO"]


def analyze(smiles, core=None, **kw):
    ids = IDS[:len(smiles)]
    settings = AnalysisSettings(series=[ExpertSeries(
        name="test", compound_ids=ids, core_smarts=core, reviewer_id="expert",
        rationale="Synthetic test series",
    )], **kw)
    structures = [Structure(str(key), mol, []) for key, mol in zip(ids, smiles, strict=True)]
    return RDKitEngine().analyze(structures, settings, lambda: None)


def test_labelled_core_roundtrip_hydrogen_unmatched_and_atom_indices():
    series = analyze(MOLECULES, "c1ccccc1[*:7]")["series"][0]
    assert series["unmatched"] == [str(IDS[3])]
    assert series["cores"][0]["status"] == "REVIEW_REQUIRED"
    assert [row["groups"]["R7"]["smiles"] for row in series["r_group_matrix"]] == [
        "[H][*:7]", "F[*:7]", "Cl[*:7]",
    ]
    for row in series["r_group_matrix"]:
        assert row["roundtrip_verified"]
        target = Chem.MolFromMolBlock(row["target_mol_block"], removeHs=False)
        group = row["groups"]["R7"]
        assert row["query_atom_map"][-1] in group["target_atoms"]
        assert all(target.GetBondWithIdx(i) for i in group["target_bonds"])


def test_automatic_core_flags_symmetrical_attachment_for_review():
    series = analyze(MOLECULES[:3])["series"][0]
    assert series["cores"][0]["smarts"]
    assert series["cores"][0]["status"] == "REVIEW_REQUIRED"
    assert sum(w["code"] == "AMBIGUOUS_CORE_MAPPING" for w in series["warnings"]) == 2
    assert all(row["compound_id"] == str(IDS[0]) for row in series["r_group_matrix"])


def test_timeout_does_not_publish_partial_core_as_a_decomposition(monkeypatch):
    monkeypatch.setattr(
        "backend.app.rdkit_analysis.rdFMCS.FindMCS",
        lambda *a, **kw: SimpleNamespace(canceled=True, smartsString="[#6]", numAtoms=1),
    )
    series = analyze(MOLECULES[:2])["series"][0]
    assert series["cores"] == [{"smarts": "[#6]", "origin": "mcs", "status": "MCS_TIMEOUT"}]
    assert series["r_group_matrix"] == []
    assert series["unmatched"] == list(map(str, IDS[:2]))


def test_multipoint_substituent_is_returned_for_review():
    series = analyze(["C1CCC1"], "CC")["series"][0]
    assert series["r_group_matrix"] == []
    assert series["warnings"] == [
        {"code": "MULTIPOINT_SUBSTITUENT", "compound_id": str(IDS[0])},
    ]


def test_chiral_core_decomposes_only_the_matching_stereoisomer():
    series = analyze(["F[C@@H](Cl)CC", "F[C@H](Cl)CC"], "CC[C@@H](F)[*:1]")["series"][0]
    row, = series["r_group_matrix"]
    assert row["compound_id"] == str(IDS[0])
    assert row["roundtrip_verified"]
    assert series["unmatched"] == [str(IDS[1])]


def test_clustering_is_independent_of_input_order_and_reports_invalid_structures():
    structures = [Structure(str(key), smiles, []) for key, smiles in
                  zip(IDS, [*MOLECULES[:2], "invalid", "[Na+].[Cl-]"], strict=True)]
    engine = RDKitEngine()
    settings = AnalysisSettings(similarity=0.2)
    result = engine.analyze(structures, settings, lambda: None)
    assert result == engine.analyze(list(reversed(structures)), settings, lambda: None)
    assert {w["code"] for w in result["warnings"]} == {
        "INVALID_STRUCTURE", "MULTIFRAGMENT_STRUCTURE",
    }
    assert result["input_order"] == list(map(str, IDS[:2]))


def measurement(key, endpoint="IC50", qualifier="=", value="1", **extra):
    return {
        "record_id": key, "evidence_id": f"e-{key}", "specificity": "compound",
        "sample_form": None,
        "assay": assay_context(dict(assay_id="bio", target="test", endpoint=endpoint,
                                    method="test", conditions="buffer A")),
        "measurement": {"qualifier": qualifier, "normalized_value": value, "normalized_unit": "nM"},
        **extra,
    }


def test_sar_separates_context_and_preserves_ranges_replicates_and_missing():
    series = analyze(MOLECULES, "c1ccccc1[*:7]")["series"][0]
    first, second, third, fourth = map(str, IDS)
    rows = sar_for_series(series, {
        first: [measurement("a"), measurement("d", endpoint="EC50", qualifier="<")],
        second: [measurement("b", value="3"), measurement("e", endpoint="EC50")],
        third: [measurement("c", qualifier="RANGE"), measurement("c2", replicate=2)],
    })
    assert rows["gaps"] == [{"compound_id": fourth, "code": "NO_CONFIRMED_ACTIVITY"}]
    ic50, ec50 = rows["comparability_groups"]
    assert ic50["record_ids"] == ["a", "b", "c", "c2"]
    assert ic50["descriptive_statistics"] == {"count": 2, "min": "1", "max": "3"}
    assert ic50["contrasts"] == [{"site": "R7", "left_record_id": "a", "right_record_id": "b"}]
    assert len(ic50["observed_combinations"]) == 3
    assert not ec50["contrasts"]
    assert {row["measurement"]["qualifier"] for row in rows["matrix"]} == {"=", "RANGE", "<"}


def test_manifest_freezes_expert_revision_and_ignores_unresolved_results():
    match = SimpleNamespace(id=uuid4(), config={"parse_run_id": str(uuid4())},
                            inputs=[], implementation="match-v1")

    def entry(key, target, relation, status, fields=None, review=None):
        record = SimpleNamespace(id=key, evidence_id=uuid4(), source_file_id=uuid4(),
                                 normalized_payload={"fields": fields or {}})
        decision = SimpleNamespace(id=uuid4(), target_id=target, relation=relation,
                                   status=status, details={"exact_graph": "CCO"})
        return decision, review, record

    compound, sample, result, rejected = IDS
    expert = SimpleNamespace(id=uuid4(), version=2, status="CONFIRMED_EXPERT",
                             relation="RESULT_FOR_SAMPLE", target_id=sample,
                             citations=[{"evidence_id": "expert-evidence"}])
    manifest = build_manifest(match, [
        entry(compound, compound, "SAME_STRUCTURE", "CONFIRMED_ALGORITHMIC"),
        entry(sample, compound, "SAMPLE_OF", "CONFIRMED_ALGORITHMIC", {"batch": "001"}),
        entry(result, None, "RESULT_FOR_SAMPLE", "AMBIGUOUS", {"value": "ND"}, expert),
        entry(rejected, None, "RESULT_FOR_COMPOUND", "CONFLICT", {"value": "999"}),
    ], [])
    assert manifest["compounds"][0]["graph"] == "CCO"
    observation, = manifest["observations"][str(compound)]
    assert observation["sample_id"] == str(sample)
    assert observation["batch"] == "001"
    assert observation["review_version"] == 2
    assert observation["review_evidence_ids"] == ["expert-evidence"]
    assert observation["raw_value"] == "ND"
    assert manifest["excluded_links"][0]["record_id"] == str(rejected)
