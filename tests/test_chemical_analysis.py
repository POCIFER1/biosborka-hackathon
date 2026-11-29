from types import SimpleNamespace
from uuid import UUID, uuid4

from rdkit import Chem
from rdkit.Chem import rdRGroupDecomposition

from backend.app.chemical_analysis import build_manifest
from backend.app.chemical_types import AnalysisSettings, ExpertSeries, Structure
from backend.app.match_structures import exact_graph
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


def test_distinct_cores_reconstruct_the_same_structures_with_different_positions():
    molecules = ["Cc1ncc(CC)oc1=O", "Cc1ncc(CCC)oc1=O"]
    report = analyze(molecules)["series"][0]
    baseline, scaffold = report["cores"]
    assert [baseline["origin"], scaffold["origin"]] == ["mcs", "murcko"]
    assert report["selected_core_id"] == baseline["core_id"]
    assert report["r_group_matrix"] == baseline["r_group_matrix"]
    assert baseline["metrics"]["core_heavy_atoms"] > scaffold["metrics"]["core_heavy_atoms"]
    assert len(baseline["positions"]) == 1 and len(scaffold["positions"]) == 2
    assert all(candidate["verified_compound_ids"] == list(map(str, IDS[:2]))
               for candidate in report["cores"])
    graphs = dict(zip(map(str, IDS), molecules))
    for candidate in report["cores"]:
        for row in candidate["r_group_matrix"]:
            core = Chem.MolFromSmiles(row["core"]["smiles"])
            for group in row["groups"].values():
                core = Chem.CombineMols(core, Chem.MolFromSmiles(group["smiles"]))
            reconstructed = Chem.RemoveHs(Chem.molzip(core))
            assert exact_graph(smiles=Chem.MolToCXSmiles(reconstructed)) == exact_graph(
                smiles=graphs[row["compound_id"]],
            )


def test_subseries_candidate_keeps_coverage_limits_and_does_not_replace_baseline():
    molecules = ["Fc1ncc(CC)oc1=O", "Clc1ncc(CCC)oc1=O", "Fc1nccc(CC)c1"]
    report = analyze(molecules)["series"][0]
    baseline = report["cores"][0]
    subseries, = [item for item in report["cores"] if item["origin"] == "subseries_mcs"]
    assert baseline["verified_compound_ids"] == list(map(str, IDS[:3]))
    assert subseries["verified_compound_ids"] == list(map(str, IDS[:2]))
    assert subseries["unmatched"] == [str(IDS[2])]
    assert subseries["core_id"] in report["comparison_order"]
    assert report["selected_core_id"] == baseline["core_id"]
    limited = analyze(molecules, max_core_candidates=1)["series"][0]
    assert limited["cores"] == [baseline] and limited["candidate_limit_reached"]


def test_large_single_r_fraction_is_configured_and_explained():
    report = analyze(["CO", "CCCCO"], "O[*:1]", large_r_group_fraction=0.7)["series"][0]
    baseline = report["cores"][0]
    assert baseline["metrics"]["largest_r_heavy_atom_fraction"] == 0.8
    assert {"code": "DEGENERATE_SCAFFOLD", "fraction": 0.8, "threshold": 0.7} in baseline["warnings"]


def test_timeout_does_not_publish_partial_core_as_a_decomposition(monkeypatch):
    monkeypatch.setattr(
        "backend.app.rdkit_analysis.rdFMCS.FindMCS",
        lambda *a, **kw: SimpleNamespace(canceled=True, smartsString="[#6]", numAtoms=1),
    )
    series = analyze(MOLECULES[:2])["series"][0]
    baseline = series["cores"][0]
    assert baseline["smarts"] == "[#6]" and baseline["origin"] == "mcs"
    assert baseline["status"] == "MCS_TIMEOUT" and not baseline["verified_compound_ids"]
    assert baseline["core_id"] == series["selected_core_id"]
    assert baseline["core_id"] not in series["comparison_order"]
    assert series["r_group_matrix"] == []
    assert series["unmatched"] == list(map(str, IDS[:2]))


def test_symmetric_bridge_without_unique_core_is_returned_for_review():
    series = analyze(["C1CCC1"], "CC")["series"][0]
    assert series["r_group_matrix"] == []
    assert series["warnings"] == [
        {"code": "AMBIGUOUS_CORE_MAPPING", "compound_id": str(IDS[0])},
    ]


def test_two_point_fragments_are_stored_once_with_ordered_target_bonds():
    smiles = ["F[C@H]1[C@H](Cl)CCO1", "FC1C(Cl)COC1"]
    series = analyze(smiles, "[*:1]C(F)C(Cl)[*:2]")["series"][0]
    assert not series["unmatched"]
    assert len(series["r_group_matrix"]) == len(smiles)
    for row, source in zip(series["r_group_matrix"], smiles, strict=True):
        assert row["roundtrip_verified"] and row["has_two_point_fragments"]
        assert list(row["groups"]) == ["R1+R2"]
        bridge = row["groups"]["R1+R2"]
        assert [port["label"] for port in bridge["attachments"]] == ["R1", "R2"]
        target = Chem.MolFromMolBlock(row["target_mol_block"], removeHs=False)
        for port, query_index in zip(bridge["attachments"], (0, 5), strict=True):
            assert port["fragment_target_atom"] == row["query_atom_map"][query_index]
            bond = target.GetBondWithIdx(port["target_bond"])
            assert {bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()} == {
                port["fragment_target_atom"], port["core_target_atom"],
            }
        core = Chem.MolFromSmiles(row["core"]["smiles"])
        fragment = Chem.MolFromSmiles(bridge["smiles"])
        corrected = Chem.RemoveHs(Chem.molzip(Chem.CombineMols(core, fragment)))
        assert exact_graph(smiles=Chem.MolToCXSmiles(corrected)) == exact_graph(smiles=source)


def test_swapped_bridge_ports_are_not_published(monkeypatch):
    original = rdRGroupDecomposition.RGroupDecompose

    def swapped(*args, **kwargs):
        rows, unmatched = original(*args, **kwargs)
        for row in rows:
            for key in ("R1", "R2"):
                row[key] = Chem.Mol(row[key])
                for atom in row[key].GetAtoms():
                    if atom.GetAtomicNum() == 0:
                        atom.SetAtomMapNum(3 - atom.GetAtomMapNum())
        return rows, unmatched

    monkeypatch.setattr(rdRGroupDecomposition, "RGroupDecompose", swapped)
    series = analyze(["FC1C(Cl)CCO1"], "[*:1]C(F)C(Cl)[*:2]")["series"][0]
    assert not series["r_group_matrix"]
    assert series["unmatched"] == [str(IDS[0])]
    assert series["warnings"] == [
        {"code": "ATTACHMENT_PORT_MISMATCH", "compound_id": str(IDS[0])},
    ]


def test_two_bonds_to_one_core_atom_reconstruct_from_serialized_fragments():
    fixtures = [
        ("C1CC2(C1)OCC2", "C1CC[C;D4]1", "SINGLE"),
        ("c1ccccc1Cn1cccc1", "c1ccccc1C[#7]", "AROMATIC"),
    ]
    for source, query, bond in fixtures:
        series = analyze([source], query)["series"][0]
        assert not series["unmatched"]
        row, = series["r_group_matrix"]
        fragment, = row["groups"].values()
        ports = fragment["attachments"]
        assert [port["label"] for port in ports] == ["R1", "R2"]
        assert {port["bond"] for port in ports} == {bond}
        assert len({port["core_target_atom"] for port in ports}) == 1
        assert len({port["target_bond"] for port in ports}) == 2
        core = Chem.MolFromSmiles(row["core"]["smiles"], sanitize=False)
        side = Chem.MolFromSmiles(fragment["smiles"], sanitize=False)
        graph = Chem.RemoveHs(Chem.molzip(Chem.CombineMols(core, side)))
        assert exact_graph(smiles=Chem.MolToCXSmiles(graph)) == exact_graph(smiles=source)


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
