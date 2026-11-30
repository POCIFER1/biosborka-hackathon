from types import SimpleNamespace
from uuid import UUID, uuid4

from rdkit import Chem
from rdkit.Chem import rdRGroupDecomposition

from backend.app.chemical_analysis import build_manifest
from backend.app.chemical_types import AnalysisSettings, ExpertSeries, Structure
from backend.app.fragment_scaffold import two_port_scaffold
from backend.app.match_structures import exact_graph
from backend.app.rdkit_analysis import RDKitEngine, decompose
from backend.app.sar import assay_context, sar_for_series
from backend.app.variable_scaffold import aromatic_atom_scaffold, assemble_observed, read_fragment
from backend.app.variable_scaffold import with_atom_states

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


def test_aromatic_atom_scaffold_preserves_observed_joint_tuples_and_roundtrips():
    smiles = ["Fc1cc(Cl)c(Br)cc1", "Fc1nc(Cl)c(Br)cc1", "Fc1cc(Cl)c(Br)nc1"]
    series = analyze(smiles)["series"][0]
    scaffold = series["variable_scaffold"]
    assert scaffold["status"] == "VERIFIED_OBSERVED"
    assert series["selected_core_id"] == series["cores"][0]["core_id"]
    positions = scaffold["positions"]
    assert [site["kind"] for site in positions] == ["ATOM", "ATOM"]
    for site in positions:
        assert site["domain"] == {
            "aromatic_CH": {"atomic_number": 6, "hydrogens": 1,
                            "formal_charge": 0, "aromatic": True},
            "aromatic_N": {"atomic_number": 7, "hydrogens": 0,
                           "formal_charge": 0, "aromatic": True},
        }
    core = Chem.MolFromMolBlock(scaffold["core_mol_block"])
    observed = scaffold["observed_assignments"]
    assert [sum(value == "aromatic_N" for value in row["values"].values())
            for row in observed] == [0, 1, 1]
    for row, source in zip(observed, smiles, strict=True):
        assert row["roundtrip_verified"]
        assert row["compound_id"] in map(str, IDS[:3])
        rebuilt = with_atom_states(core, {
            site["core_atom_index"]: row["values"][site["label"]] for site in positions
        })
        assert exact_graph(smiles=Chem.MolToCXSmiles(rebuilt)) == exact_graph(smiles=source)


def test_aromatic_atom_scaffold_flags_competing_symmetric_atom_mappings():
    series = analyze(["c1ccccc1", "n1ccccc1"])["series"][0]
    assert series["variable_scaffold"] == {
        "status": "REVIEW_REQUIRED", "issue": "ATOM_ALIGNMENT_AMBIGUOUS",
        "compound_id": str(IDS[1]),
    }


def test_variable_scaffold_reassembles_joint_atom_and_r_group_assignments():
    smiles = ["Fc1cc(Cl)c(Br)cc1C", "Fc1nc(Cl)c(Br)cc1CC", "Fc1cc(Cl)c(Br)cc1CCC"]
    scaffold = analyze(smiles)["series"][0]["variable_scaffold"]
    assert scaffold["status"] == "VERIFIED_OBSERVED"
    assert scaffold["schema_version"] == 2
    atom, = [site for site in scaffold["positions"] if site["kind"] == "ATOM"]
    assert any(site["kind"] == "R_GROUP" and len(site["observed_smiles"]) == 3
               for site in scaffold["positions"])
    rows = scaffold["observed_assignments"]
    assert [row["values"][atom["label"]] for row in rows] == [
        "aromatic_CH", "aromatic_N", "aromatic_CH",
    ]
    core = Chem.MolFromMolBlock(scaffold["core_mol_block"])
    for row, source in zip(rows, smiles, strict=True):
        assert row["roundtrip_verified"]
        assert row["decomposed_core_smiles"] and row["query_atom_map"]
        target = Chem.MolFromMolBlock(row["target_mol_block"], removeHs=False)
        assert max(row["query_atom_map"]) < target.GetNumAtoms()
        states = {atom["core_atom_index"]: row["values"][atom["label"]]}
        assert assemble_observed(core, states, row["groups"]) == exact_graph(smiles=source)
    unobserved = assemble_observed(core, {atom["core_atom_index"]: "aromatic_N"}, rows[0]["groups"])
    assert unobserved == exact_graph(smiles="Fc1nc(Cl)c(Br)cc1C")
    assert all(row["values"] != rows[1]["values"] or row["groups"] != rows[0]["groups"]
               for row in rows)


def test_variable_scaffold_reassembles_oriented_two_point_fragments():
    sources = [
        "Fc1ncc(Cl)c(-c2c(Br)cc3c(c2)CCO3)c1",
        "Fc1ccc(Cl)c(-c2c(Br)cc3c(c2)COC3)c1",
    ]
    scaffold = analyze(sources)["series"][0]["variable_scaffold"]
    assert scaffold["status"] == "VERIFIED_OBSERVED", scaffold
    ports, = [ports for ports in scaffold["group_ports"].values() if len(ports) == 2]
    assert ports == sorted(ports, key=lambda label: int(label[1:]))
    core = Chem.MolFromMolBlock(scaffold["core_mol_block"], sanitize=False)
    for row, source in zip(scaffold["observed_assignments"], sources, strict=True):
        states = {site["core_atom_index"]: row["values"][site["label"]]
                  for site in scaffold["positions"] if site["kind"] == "ATOM"}
        assert assemble_observed(core, states, row["groups"]) == exact_graph(smiles=source)

    row = scaffold["observed_assignments"][0]
    states = {site["core_atom_index"]: row["values"][site["label"]]
              for site in scaffold["positions"] if site["kind"] == "ATOM"}
    label = "+".join(ports)
    fragment = Chem.MolFromSmiles(row["groups"][label])
    left, right = (int(port[1:]) for port in ports)
    for atom in fragment.GetAtoms():
        if atom.GetAtomMapNum() in (left, right):
            atom.SetAtomMapNum(right if atom.GetAtomMapNum() == left else left)
    tampered = {**row["groups"], label: Chem.MolToSmiles(fragment)}
    assert assemble_observed(core, states, tampered) != exact_graph(smiles=sources[0])


def test_atom_scaffold_preserves_aromatic_ports_in_serialized_core():
    sources = ["Fc1nc(Cl)c(Cn2cccc2)cc1", "Fc1cc(Cl)c(Cn2c(C)ccc2)cc1"]
    ids = list(map(str, IDS[:2]))
    molecules = [Chem.MolFromSmiles(source) for source in sources]
    query = Chem.MolFromSmarts("Fc1[c,n]c(Cl)c(C[#7])cc1")
    rows, warnings, unmatched = decompose(query, molecules, ids, AnalysisSettings(), lambda: None)
    assert not unmatched, warnings
    assert all(row["has_two_point_fragments"] for row in rows)
    cores = [read_fragment(row["core"]["smiles"], split=True) for row in rows]
    decompositions = {
        item["compound_id"]: (exact_graph(smiles=source), {
            label: fragment["smiles"] for label, fragment in item["groups"].items()
        })
        for item, source in zip(rows, sources, strict=True)
    }
    scaffold = aromatic_atom_scaffold(ids, cores, lambda: None, decompositions=decompositions,
                                     split=True)
    assert scaffold["status"] == "VERIFIED_OBSERVED", scaffold
    core = Chem.MolFromMolBlock(scaffold["core_mol_block"], sanitize=False)
    assert sum(bond.GetBondType() == Chem.BondType.AROMATIC for bond in core.GetBonds()
               if any(atom.GetAtomicNum() == 0
                      for atom in (bond.GetBeginAtom(), bond.GetEndAtom()))) == 2
    for row, source in zip(scaffold["observed_assignments"], sources, strict=True):
        states = {site["core_atom_index"]: row["values"][site["label"]]
                  for site in scaffold["positions"] if site["kind"] == "ATOM"}
        assert assemble_observed(core, states, row["groups"]) == exact_graph(smiles=source)


def test_two_port_scaffold_distinguishes_ring_alternatives_and_linker_lengths():
    cases = [
        ("LINKER", ["FC1C(Cl)OCC1", "FC1C(Cl)OCCC1"], [[], []]),
        ("RING", ["FC1C(Cl)OC2(CC2)C1", "FC1C(Cl)OC2(CCC2)C1"], [[3], [4]]),
    ]
    for kind, sources, ring_sizes in cases:
        series = analyze(sources, "[*:1]C(F)C(Cl)[*:2]")["series"][0]
        scaffold = series["fragment_scaffold"]
        assert scaffold["status"] == "VERIFIED_OBSERVED"
        position, = scaffold["positions"]
        assert position["kind"] == kind
        assert position["ports"] == ["R1", "R2"]
        assert len(position["alternatives"]) == 2
        assert sorted(item["internal_ring_sizes"] for item in position["alternatives"]) == ring_sizes
        assert all(item["port_bond_types"] == ["SINGLE", "SINGLE"]
                   for item in position["alternatives"])
        if kind == "LINKER":
            assert position["observed_path_atom_counts"] == [3, 4]
        core = read_fragment(scaffold["mapped_core_smiles"], split=True)
        for row, source in zip(scaffold["observed_assignments"], sources, strict=True):
            assert row["roundtrip_verified"]
            assert assemble_observed(core, {}, row["groups"]) == exact_graph(smiles=source)


def test_two_port_scaffold_rejects_swapped_or_incompatible_ports():
    sources = ["FC1C(Cl)OCC1", "FC1C(Cl)OCCC1"]
    series = analyze(sources, "[*:1]C(F)C(Cl)[*:2]")["series"][0]
    rows = series["r_group_matrix"]
    targets = dict(zip(map(str, IDS[:2]), map(lambda s: exact_graph(smiles=s), sources), strict=True))
    group = rows[0]["groups"]["R1+R2"]
    original = group["smiles"]
    for swap in (True, False):
        editable = Chem.RWMol(read_fragment(original, split=True))
        ports = [atom for atom in editable.GetAtoms() if atom.GetAtomicNum() == 0]
        if swap:
            for atom in ports:
                atom.SetAtomMapNum(3 - atom.GetAtomMapNum())
        else:
            ports[0].GetBonds()[0].SetBondType(Chem.BondType.DOUBLE)
        group["smiles"] = Chem.MolToSmiles(editable, allBondsExplicit=True)
        assert two_port_scaffold(rows, targets, lambda: None) == {
            "status": "REVIEW_REQUIRED", "issue": "FRAGMENT_ROUNDTRIP_MISMATCH",
            "compound_id": str(IDS[0]),
        }


def test_two_port_scaffold_routes_heterogeneous_alternatives_to_review():
    sources = ["FC1C(Cl)OCC1", "FC1C(Cl)OC2(CC2)C1"]
    series = analyze(sources, "[*:1]C(F)C(Cl)[*:2]")["series"][0]
    assert series["fragment_scaffold"] == {
        "status": "REVIEW_REQUIRED", "issue": "MIXED_RING_LINKER_ALTERNATIVES",
        "label": "R1+R2",
    }


def test_aromatic_atom_scaffold_does_not_merge_changed_topology_or_charged_nitrogen():
    carbon = "Fc1cc(Cl)c(Br)cc1"
    for alternative in ("Fc1[nH+]c(Cl)c(Br)cc1", "CCO"):
        assert "variable_scaffold" not in analyze([carbon, alternative])["series"][0]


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
