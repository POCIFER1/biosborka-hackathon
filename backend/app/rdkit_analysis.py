from collections.abc import Callable
from collections import defaultdict
from hashlib import sha256

from rdkit import Chem, DataStructs, rdBase
from rdkit.Chem import rdFingerprintGenerator, rdFMCS, rdRGroupDecomposition
from rdkit.Chem.Scaffolds import MurckoScaffold
from rdkit.ML.Cluster import Butina

from backend.app.chemical_types import AnalysisSettings, Structure
from backend.app.fragment_scaffold import two_port_scaffold
from backend.app.match_structures import exact_graph
from backend.app.variable_scaffold import (
    aromatic_atom_scaffold, graph, normalize_aromatic_atoms, read_fragment,
)

MATCH_LIMIT = 256
MAX_SERIES_SIZE = 2000


def warn(code: str, **details) -> dict:
    return {"code": code, **details}


def common_core(mols, settings):
    mcs = rdFMCS.FindMCS(
        mols, timeout=settings.mcs_timeout_seconds, matchChiralTag=True,
        ringMatchesRingOnly=True, completeRingsOnly=True, matchValences=True,
        atomCompare=rdFMCS.AtomCompare.CompareElements,
        bondCompare=rdFMCS.BondCompare.CompareOrderExact,
    )
    if mcs.canceled:
        return mcs.smartsString, "MCS_TIMEOUT"
    if mcs.numAtoms < settings.min_core_atoms:
        return mcs.smartsString, "CORE_TOO_SMALL"
    return mcs.smartsString, None


def validate_query(query):
    if query is None or not query.GetNumAtoms() or len(Chem.GetMolFrags(query)) != 1:
        return False
    labels = [atom.GetAtomMapNum() for atom in query.GetAtoms() if atom.GetAtomicNum() == 0]
    return (
        len(labels) == len(set(labels)) and all(labels)
        and all((atom.GetDegree() == 1 and atom.GetNeighbors()[0].GetAtomicNum() > 0)
                if atom.GetAtomicNum() == 0 else not atom.GetAtomMapNum()
                for atom in query.GetAtoms())
    )


def attachment_mapping(query, target, labelled, core_atoms, fragments, ports=None):
    matches = target.GetSubstructMatches(
        query, uniquify=False, useChirality=True, maxMatches=MATCH_LIMIT,
    )
    if len(matches) == MATCH_LIMIT:
        return None
    label_indices = [atom.GetIdx() for atom in query.GetAtoms() if atom.GetAtomMapNum()]
    core_indices = [atom.GetIdx() for atom in query.GetAtoms() if not atom.GetAtomMapNum()]
    ranks = Chem.CanonicalRankAtoms(target, breakTies=False)
    mappings = {}
    for match in matches:
        core = {match[i] for i in core_indices}
        boundary = tuple(
            (i, str(bond.GetBondType()), ranks[bond.GetOtherAtomIdx(match[i])])
            for i in core_indices for bond in target.GetAtomWithIdx(match[i]).GetBonds()
            if bond.GetOtherAtomIdx(match[i]) not in core
            and target.GetAtomWithIdx(bond.GetOtherAtomIdx(match[i])).GetAtomicNum() != 1
        )
        if labelled:
            covered = {match[i] for i in label_indices}
            if any(
                n.GetIdx() not in core | covered and n.GetAtomicNum() != 1
                for i in core for n in target.GetAtomWithIdx(i).GetNeighbors()
            ):
                continue
            signature = (frozenset(core), tuple(ranks[match[i]] for i in label_indices))
            if ports:
                signature += (tuple(ranks[match[query.GetAtomWithIdx(i).GetNeighbors()[0].GetIdx()]]
                                    for i in label_indices),)
        else:
            signature = (frozenset(core), tuple(sorted(boundary)))
        fits_row = core == core_atoms and all(
            match[i] in fragments.get(f"R{query.GetAtomWithIdx(i).GetAtomMapNum()}", ())
            for i in label_indices
        )
        if fits_row and ports:
            for i in label_indices:
                atom = query.GetAtomWithIdx(i)
                port = ports.get(f"R{atom.GetAtomMapNum()}")
                if port and (match[i] != port["fragment_target_atom"]
                             or match[atom.GetNeighbors()[0].GetIdx()] != port["core_target_atom"]):
                    fits_row = False
                    break
        mappings.setdefault(signature, None)
        if len(mappings) > 1:
            return None
        if fits_row and mappings[signature] is None:
            mappings[signature] = match
    return next(iter(mappings.values()), None)


def part(fragment):
    props = fragment.GetPropsAsDict(includePrivate=True)
    return {
        "smiles": Chem.MolToSmiles(fragment),
        "target_atoms": list(props["_rgroupTargetAtoms"]),
        "target_bonds": list(props["_rgroupTargetBonds"]),
        "attachments": [
            {"label": f"R{atom.GetAtomMapNum()}", "bond": str(atom.GetBonds()[0].GetBondType())}
            for atom in fragment.GetAtoms() if atom.GetAtomicNum() == 0
        ],
    }


def target_ports(fragment, data, target):
    atom_indices = [atom.GetIdx() for atom in fragment.GetAtoms() if atom.GetAtomicNum()]
    target_atoms = data["target_atoms"]
    target_set = set(target_atoms)
    if (len(atom_indices) != len(target_atoms) or len(target_set) != len(target_atoms)
            or any(not 0 <= index < target.GetNumAtoms() for index in target_atoms)):
        return None
    mapping = dict(zip(atom_indices, target_atoms, strict=True))
    for i, j in mapping.items():
        left, right = fragment.GetAtomWithIdx(i), target.GetAtomWithIdx(j)
        if (left.GetAtomicNum(), left.GetIsotope(), left.GetFormalCharge()) != (
            right.GetAtomicNum(), right.GetIsotope(), right.GetFormalCharge(),
        ):
            return None
    internal = set()
    for bond in fragment.GetBonds():
        left, right = mapping.get(bond.GetBeginAtomIdx()), mapping.get(bond.GetEndAtomIdx())
        if left is not None and right is not None:
            original = target.GetBondBetweenAtoms(left, right)
            if original is None or original.GetBondType() != bond.GetBondType():
                return None
            internal.add(original.GetIdx())
    if internal != {bond.GetIdx() for bond in target.GetBonds()
                    if bond.GetBeginAtomIdx() in target_set and bond.GetEndAtomIdx() in target_set}:
        return None
    ports = []
    for atom in fragment.GetAtoms():
        if atom.GetAtomicNum() != 0:
            continue
        label = atom.GetAtomMapNum()
        if not label or atom.GetDegree() != 1:
            return None
        ports.append((label, atom.GetIdx(), mapping[atom.GetNeighbors()[0].GetIdx()],
                      atom.GetBonds()[0].GetBondType()))
    return ports


def two_point_fragments(core_mol, core, fragments, groups, target, labelled):
    core_mapping = target_ports(core_mol, core, target)
    if core_mapping is None:
        return None, "ATTACHMENT_PORT_MISMATCH"
    core_ports = {label: (dummy, atom, bond) for label, dummy, atom, bond in core_mapping}
    if len(core_ports) != len(core_mapping):
        return None, "ATTACHMENT_PORT_MISMATCH"
    normalized, ports = {}, {}
    core_atoms = set(core["target_atoms"])
    next_label = max(core_ports, default=0) + 1
    for key, fragment in fragments.items():
        data = groups[key]
        attachments = data["attachments"]
        if len(attachments) == 1:
            normalized[key] = data
            continue
        if len(attachments) != 2:
            return None, "UNSUPPORTED_ATTACHMENT_ARITY"
        fragment_ports = target_ports(fragment, data, target)
        if not fragment_ports or any(label not in core_ports for label, *_ in fragment_ports):
            return None, "ATTACHMENT_PORT_MISMATCH"
        fragment_ports.sort(key=lambda port: (port[0], port[2]))
        if fragment_ports[0][0] == fragment_ports[1][0]:
            if labelled:
                return None, "ATTACHMENT_PORT_MISMATCH"
            # RDKit may give two bonds leaving the same core atom one shared label.
            label, dummy_index, atom, bond = fragment_ports[1]
            core_dummy, core_atom, _ = core_ports[label]
            fragment = Chem.Mol(fragment)
            fragment.GetAtomWithIdx(dummy_index).SetAtomMapNum(next_label)
            core_edit = Chem.RWMol(core_mol)
            new_dummy = Chem.Atom(0)
            new_dummy.SetAtomMapNum(next_label)
            extra = core_edit.AddAtom(new_dummy)
            neighbor = core_edit.GetAtomWithIdx(core_dummy).GetNeighbors()[0].GetIdx()
            # The collapsed RDKit placeholder may be single even when the
            # two source bonds (and the matching fragment ports) are aromatic.
            core_edit.GetBondBetweenAtoms(neighbor, core_dummy).SetBondType(fragment_ports[0][3])
            core_edit.AddBond(neighbor, extra, bond)
            core_mol = core_edit.GetMol()
            core_ports[label] = (core_dummy, core_atom, fragment_ports[0][3])
            core_ports[next_label] = (extra, core_atom, bond)
            fragment_ports[1] = (next_label, dummy_index, atom, bond)
            next_label += 1
        ordered = []
        for label, _, atom, bond in fragment_ports:
            _, core_atom, core_bond = core_ports[label]
            original = target.GetBondBetweenAtoms(core_atom, atom)
            if (original is None or original.GetIdx() not in data["target_bonds"]
                    or original.GetBondType() != bond or bond != core_bond):
                return None, "ATTACHMENT_PORT_MISMATCH"
            ordered.append({"label": f"R{label}", "bond": str(bond),
                            "core_target_atom": core_atom, "fragment_target_atom": atom,
                            "target_bond": original.GetIdx()})
        boundary = {bond.GetIdx() for atom in data["target_atoms"]
                    for bond in target.GetAtomWithIdx(atom).GetBonds()
                    if bond.GetOtherAtomIdx(atom) in core_atoms}
        if len(boundary) != 2 or {port["target_bond"] for port in ordered} != boundary:
            return None, "ATTACHMENT_PORT_MISMATCH"
        name = "+".join(port["label"] for port in ordered)
        enriched = {**data, "smiles": Chem.MolToSmiles(fragment, allBondsExplicit=True),
                    "attachments": ordered}
        # RDKit exposes the same bridge under both of its R labels.
        if name in normalized:
            if normalized[name] != enriched:
                return None, "ATTACHMENT_PORT_MISMATCH"
            continue
        if any(port["label"] in ports for port in ordered):
            return None, "ATTACHMENT_PORT_MISMATCH"
        normalized[name] = enriched
        ports.update((port["label"], port) for port in ordered)
    return (core_mol, normalized, ports), None


def decompose(query, mols, ids, settings, checkpoint):
    options = rdRGroupDecomposition.RGroupDecompositionParameters()
    options.timeout = float(settings.decomposition_timeout_seconds)
    options.includeTargetMolInResults = True
    options.removeAllHydrogenRGroups = False
    options.removeAllHydrogenRGroupsAndLabels = False
    options.allowNonTerminalRGroups = True
    options.substructMatchParams.useChirality = True
    labelled = any(atom.GetAtomMapNum() for atom in query.GetAtoms())
    options.onlyMatchAtRGroups = labelled
    try:
        rows, unmatched = rdRGroupDecomposition.RGroupDecompose([query], mols, options=options)
    except (ValueError, RuntimeError) as exc:
        code = "DECOMPOSITION_TIMEOUT" if "timeout" in str(exc).lower() else "DECOMPOSITION_FAILED"
        return [], [warn(code)], ids
    excluded = set(unmatched)
    warnings = [warn("CORE_NOT_MATCHED", compound_id=ids[i]) for i in sorted(excluded)]
    matched = [i for i in range(len(ids)) if i not in excluded]
    if len(rows) != len(matched):
        return [], [warn("DECOMPOSITION_FAILED")], ids
    output = []
    for i, row in zip(matched, rows, strict=True):
        checkpoint()
        fragments = {key: value for key, value in row.items() if key not in {"Mol", "Core"}}
        core_mol = row["Core"]
        core = part(core_mol)
        groups = {key: part(fragment) for key, fragment in sorted(fragments.items())}
        fragment_targets = {key: data["target_atoms"] for key, data in groups.items()}
        target = row["Mol"]
        multipoint = any(len(group["attachments"]) != 1 for group in groups.values())
        ports = None
        if multipoint:
            result, code = two_point_fragments(core_mol, core, fragments, groups, target, labelled)
            if result is None:
                excluded.add(i)
                warnings.append(warn(code, compound_id=ids[i]))
                continue
            core_mol, groups, ports = result
            core = part(core_mol)
            core["smiles"] = Chem.MolToSmiles(core_mol, allBondsExplicit=True)
        mapping = attachment_mapping(query, target, labelled, set(core["target_atoms"]),
                                     fragment_targets, ports)
        if mapping is None:
            code = "AMBIGUOUS_CORE_MAPPING"
        else:
            try:
                if multipoint:
                    # A split aromatic fragment need not be a valid isolated molecule.
                    combined = Chem.MolFromSmiles(core["smiles"], sanitize=False)
                    for group in groups.values():
                        fragment = Chem.MolFromSmiles(group["smiles"], sanitize=False)
                        if fragment is None or combined is None:
                            raise ValueError("Invalid split fragment")
                        combined = Chem.CombineMols(combined, fragment)
                    reconstructed = Chem.RemoveHs(Chem.molzip(combined))
                else:
                    reconstructed = Chem.RemoveHs(Chem.molzip({"Core": row["Core"], **fragments}))
                graph = exact_graph(smiles=Chem.MolToCXSmiles(reconstructed))
            except (ValueError, RuntimeError):
                graph = None
            if graph is not None and graph == exact_graph(smiles=Chem.MolToCXSmiles(mols[i])):
                output.append({
                    "compound_id": ids[i],
                    "target_mol_block": Chem.MolToMolBlock(target, forceV3000=True),
                    "query_atom_map": list(mapping), "core": core,
                    "groups": groups,
                    "roundtrip_verified": True,
                    "has_two_point_fragments": multipoint,
                    "largest_r_heavy_atom_fraction": max(
                        (sum(atom.GetAtomicNum() > 1 for atom in fragment.GetAtoms())
                         for fragment in fragments.values()),
                        default=0,
                    ) / mols[i].GetNumHeavyAtoms() if mols[i].GetNumHeavyAtoms() else 0,
                })
                continue
            code = "ROUNDTRIP_MISMATCH"
        excluded.add(i)
        warnings.append(warn(code, compound_id=ids[i]))
    return output, warnings, [ids[i] for i in sorted(excluded)]


def candidate_queries(molecules, chosen, settings, checkpoint):
    if chosen is not None:
        yield chosen, "expert", None
    if len(molecules) == 1:
        if chosen is None:
            yield Chem.MolToSmarts(molecules[0], isomericSmiles=True), "mcs", "SINGLE_COMPOUND"
        return
    checkpoint()
    smarts, issue = common_core(molecules, settings)
    yield smarts, "mcs", issue

    scaffold_groups = defaultdict(list)
    for mol in molecules:
        checkpoint()
        scaffold = MurckoScaffold.GetScaffoldForMol(mol)
        if scaffold.GetNumAtoms() >= settings.min_core_atoms:
            scaffold_groups[Chem.MolToSmiles(scaffold, isomericSmiles=True)].append(mol)
    names = sorted(scaffold_groups, key=lambda key: (-len(scaffold_groups[key]), key))
    subseries = [name for name in names if 1 < len(scaffold_groups[name]) < len(molecules)]
    if names:
        yield Chem.MolToSmarts(Chem.MolFromSmiles(names[0])), "murcko", None
    for name in subseries[:settings.max_subseries_mcs]:
        checkpoint()
        smarts, issue = common_core(scaffold_groups[name], settings)
        yield smarts, "subseries_mcs", issue
    for name in names[1:]:
        checkpoint()
        yield Chem.MolToSmarts(Chem.MolFromSmiles(name)), "murcko", None


def candidate_result(smarts, origin, issue, ids, usable, molecules, query, settings, checkpoint):
    rows, unmatched = [], ids
    diagnostics = []
    if issue:
        diagnostics.append(warn(issue))
    else:
        checkpoint()
        rows, diagnostics, failed = decompose(query, molecules, usable, settings, checkpoint)
        unmatched = sorted(set(ids) - set(usable) | set(failed))
    observed = defaultdict(set)
    for row in rows:
        for label, fragment in row["groups"].items():
            observed[label].add(fragment["smiles"])
    positions = [{"label": label, "kind": "R_GROUP", "observed_smiles": sorted(values),
                  "variable": len(values) > 1} for label, values in sorted(observed.items())]
    largest = max((row["largest_r_heavy_atom_fraction"] for row in rows), default=None)
    threshold = settings.large_r_group_fraction
    if len(positions) == 1 and largest is not None and threshold is not None and largest >= threshold:
        diagnostics.append(warn("DEGENERATE_SCAFFOLD", fraction=largest, threshold=threshold))
    return {
        "core_id": sha256(f"{origin}:{smarts}".encode()).hexdigest(),
        "smarts": smarts, "origin": origin,
        "status": issue or ("REVIEW_REQUIRED" if unmatched else "VERIFIED_DECOMPOSITION"),
        "verified_compound_ids": [row["compound_id"] for row in rows],
        "unmatched": unmatched, "r_group_matrix": rows, "positions": positions,
        "metrics": {
            "core_heavy_atoms": (sum(atom.GetAtomicNum() > 1 for atom in query.GetAtoms())
                                 if query is not None else None),
            "largest_r_heavy_atom_fraction": largest,
            "ambiguous_mappings": sum(w["code"] == "AMBIGUOUS_CORE_MAPPING" for w in diagnostics),
        },
        "warnings": diagnostics,
    }


def combined_scaffolds(ids, molecules, settings, checkpoint):
    normalized = []
    changed = False
    for molecule in molecules:
        checkpoint()
        template, has_nitrogen = normalize_aromatic_atoms(molecule)
        if template is None:
            return {}
        normalized.append(template)
        changed |= has_nitrogen
    if not changed or len(molecules) < 2:
        return {}

    smarts, issue = common_core(normalized, settings)
    if issue:
        return ({"variable_scaffold": {"status": "REVIEW_REQUIRED",
                                       "issue": "ATOM_CORE_SEARCH_TIMEOUT"}}
                if issue == "MCS_TIMEOUT" else {})
    query = Chem.RWMol(Chem.MolFromSmarts(smarts))
    aromatic_carbons = [
        atom.GetIdx() for atom in query.GetAtoms()
        if atom.GetAtomicNum() == 6
        and sum(bond.GetBondType() == Chem.BondType.AROMATIC for bond in atom.GetBonds()) == 2
    ]
    if not aromatic_carbons:
        return {}
    for index in aromatic_carbons:
        query.ReplaceAtom(index, Chem.AtomFromSmarts("[c,nH0+0]"))

    checkpoint()
    rows, warnings, unmatched = decompose(query, molecules, ids, settings, checkpoint)
    if unmatched:
        return {"variable_scaffold": {
            "status": "REVIEW_REQUIRED", "issue": "ATOM_R_GROUP_DECOMPOSITION_INCOMPLETE",
            "unmatched": unmatched, "warnings": warnings,
        }}
    if not rows or not rows[0]["groups"]:
        return {}
    targets = {key: graph(molecule) for key, molecule in zip(ids, molecules, strict=True)}
    fragment_candidate = two_port_scaffold(rows, targets, checkpoint)
    if fragment_candidate is not None and fragment_candidate["status"] == "VERIFIED_OBSERVED":
        fragment_candidate["source_core_smarts"] = Chem.MolToSmarts(query)
    results = {"fragment_scaffold": fragment_candidate} if fragment_candidate is not None else {}
    if any(row["groups"].keys() != rows[0]["groups"].keys() for row in rows):
        results["variable_scaffold"] = {
            "status": "REVIEW_REQUIRED", "issue": "ATOM_R_GROUP_PORTS_UNSUPPORTED",
        }
        return results
    split = rows[0]["has_two_point_fragments"]
    cores = [read_fragment(row["core"]["smiles"], split=split) for row in rows]
    if any(core is None for core in cores):
        return results
    decompositions = {
        row["compound_id"]: (targets[row["compound_id"]], {
            label: fragment["smiles"] for label, fragment in row["groups"].items()
        })
        for row in rows
    }
    candidate = aromatic_atom_scaffold(
        ids, cores, checkpoint, decompositions=decompositions, split=split,
    )
    if candidate is not None:
        candidate["source_core_smarts"] = Chem.MolToSmarts(query)
        if split:
            candidate["decomposed_compound_ids"] = [row["compound_id"] for row in rows]
        if candidate["status"] == "VERIFIED_OBSERVED":
            for assignment, row in zip(candidate["observed_assignments"], rows, strict=True):
                assignment["decomposed_core_smiles"] = row["core"]["smiles"]
                assignment["query_atom_map"] = row["query_atom_map"]
                assignment["target_mol_block"] = row["target_mol_block"]
        results["variable_scaffold"] = candidate
    return results


class RDKitEngine:
    version = rdBase.rdkitVersion

    def analyze(self, structures: list[Structure], settings: AnalysisSettings,
                checkpoint: Callable[[], None]) -> dict:
        mols, warnings = {}, []
        for structure in sorted(structures, key=lambda item: item.compound_id):
            checkpoint()
            with rdBase.BlockLogs():
                mol = Chem.MolFromSmiles(structure.graph)
            if mol is None or not mol.GetNumAtoms() or any(
                atom.GetAtomicNum() == 0 for atom in mol.GetAtoms()
            ):
                warnings.append(warn("INVALID_STRUCTURE", compound_id=structure.compound_id,
                                     sources=structure.sources))
            elif len(Chem.GetMolFrags(mol)) != 1:
                warnings.append(warn("MULTIFRAGMENT_STRUCTURE", compound_id=structure.compound_id,
                                     sources=structure.sources))
            else:
                mols[structure.compound_id] = mol
        series = []
        if settings.unified_series_name and not settings.series and len(mols) <= MAX_SERIES_SIZE:
            series.append(self.analyze_series(settings.unified_series_name, list(mols), mols,
                                               settings, checkpoint))
            return {"series": series, "warnings": warnings, "input_order": sorted(mols)}
        for selection in settings.series:
            series.append(self.analyze_series(
                selection.name, sorted(map(str, selection.compound_ids)), mols, settings,
                checkpoint, selection.model_dump(mode="json"),
            ))
        if not settings.series and len(mols) > MAX_SERIES_SIZE:
            warnings.append(warn("TOO_MANY_STRUCTURES_FOR_CLUSTERING", count=len(mols)))
        elif not settings.series:
            ids = list(mols)
            generator = rdFingerprintGenerator.GetMorganGenerator(
                radius=settings.fingerprint_radius, fpSize=settings.fingerprint_bits,
                includeChirality=True,
            )
            fps = [generator.GetFingerprint(mols[key]) for key in ids]
            distances = []
            for i, fp in enumerate(fps):
                checkpoint()
                distances.extend(1 - sim for sim in DataStructs.BulkTanimotoSimilarity(fp, fps[:i]))
            clusters = Butina.ClusterData(
                distances, len(ids), 1 - settings.similarity, isDistData=True, reordering=True,
            ) if ids else ()
            for number, cluster in enumerate(sorted(tuple(sorted(c)) for c in clusters), 1):
                series.append(self.analyze_series(
                    f"Series {number}", [ids[i] for i in cluster], mols, settings, checkpoint,
                ))
        return {"series": series, "warnings": warnings, "input_order": sorted(mols)}

    def analyze_series(self, name, ids, mols, settings, checkpoint, selection=None):
        checkpoint()
        chosen = selection["core_smarts"] if selection else None
        usable = [key for key in ids if key in mols]
        warnings = [warn("STRUCTURE_UNAVAILABLE", compound_id=key) for key in ids if key not in mols]
        molecules = [mols[key] for key in usable]
        if not usable:
            return {"name": name, "compound_ids": ids, "selection": selection,
                    "cores": [], "selected_core_id": None, "comparison_order": [],
                    "r_group_matrix": [], "unmatched": ids, "warnings": warnings}
        candidates, topology, seen = [], {}, set()
        for smarts, origin, issue in candidate_queries(molecules, chosen, settings, checkpoint):
            with rdBase.BlockLogs():
                query = Chem.MolFromSmarts(smarts) if smarts else None
            if issue is None and not validate_query(query):
                issue = "INVALID_CORE"
            descriptor = (issue, smarts)
            if descriptor in seen:
                continue
            seen.add(descriptor)
            key = Chem.MolToSmiles(query) if issue is None else None
            if key is not None and key in topology:
                if origin not in topology[key]["origins"]:
                    topology[key]["origins"].append(origin)
                continue
            result = candidate_result(smarts, origin, issue, ids, usable, molecules,
                                      query, settings, checkpoint)
            result["origins"] = [origin]
            candidates.append(result)
            if key is not None:
                topology[key] = result
            if len(candidates) == settings.max_core_candidates:
                break
        primary = candidates[0]
        ranked = sorted(
            (candidate for candidate in candidates if candidate["verified_compound_ids"]),
            key=lambda candidate: (
                -len(candidate["verified_compound_ids"]),
                candidate["metrics"]["ambiguous_mappings"],
                candidate["metrics"]["largest_r_heavy_atom_fraction"],
                -sum(position["variable"] for position in candidate["positions"]),
                candidate["core_id"],
            ),
        )
        warnings.extend(primary["warnings"])
        scaffolds = {}
        if len(usable) == len(ids):
            variable_scaffold = aromatic_atom_scaffold(usable, molecules, checkpoint)
            if variable_scaffold is not None:
                scaffolds["variable_scaffold"] = variable_scaffold
            else:
                scaffolds = combined_scaffolds(usable, molecules, settings, checkpoint)
            rows = primary["r_group_matrix"]
            if (scaffolds.get("fragment_scaffold", {}).get("status") != "VERIFIED_OBSERVED"
                    and len(rows) == len(ids) and any(row["has_two_point_fragments"] for row in rows)):
                targets = {key: graph(mols[key]) for key in ids}
                fragment_scaffold = two_port_scaffold(rows, targets, checkpoint)
                if fragment_scaffold is not None:
                    if fragment_scaffold["status"] == "VERIFIED_OBSERVED":
                        fragment_scaffold["source_core_smarts"] = primary["smarts"]
                    scaffolds["fragment_scaffold"] = fragment_scaffold
        return {"name": name, "compound_ids": ids, "selection": selection,
                "cores": candidates, "selected_core_id": primary["core_id"],
                "comparison_order": [candidate["core_id"] for candidate in ranked],
                "candidate_limit_reached": len(candidates) == settings.max_core_candidates,
                "r_group_matrix": primary["r_group_matrix"], "unmatched": primary["unmatched"],
                "warnings": warnings, **scaffolds}
