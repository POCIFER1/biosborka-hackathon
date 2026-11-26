from collections.abc import Callable

from rdkit import Chem, DataStructs, rdBase
from rdkit.Chem import rdFingerprintGenerator, rdFMCS, rdRGroupDecomposition
from rdkit.ML.Cluster import Butina

from backend.app.chemical_types import AnalysisSettings, Structure
from backend.app.match_structures import exact_graph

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


def attachment_mapping(query, target, labelled, core_atoms, fragments):
    matches = target.GetSubstructMatches(
        query, uniquify=False, useChirality=True, maxMatches=MATCH_LIMIT,
    )
    if len(matches) == MATCH_LIMIT:
        return None
    core_indices = [a.GetIdx() for a in query.GetAtoms() if a.GetAtomicNum() != 0]
    label_indices = [a.GetIdx() for a in query.GetAtoms() if a.GetAtomicNum() == 0]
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
        else:
            signature = (frozenset(core), tuple(sorted(boundary)))
        fits_row = core == core_atoms and all(
            match[i] in fragments.get(f"R{query.GetAtomWithIdx(i).GetAtomMapNum()}", ())
            for i in label_indices
        )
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
        core = part(row["Core"])
        groups = {key: part(fragment) for key, fragment in sorted(fragments.items())}
        target = row["Mol"]
        mapping = attachment_mapping(query, target, labelled, set(core["target_atoms"]),
                                     {key: data["target_atoms"] for key, data in groups.items()})
        if any(sum(atom.GetAtomicNum() == 0 for atom in fragment.GetAtoms()) != 1
               for fragment in fragments.values()):
            code = "MULTIPOINT_SUBSTITUENT"
        elif mapping is None:
            code = "AMBIGUOUS_CORE_MAPPING"
        else:
            try:
                reconstructed = Chem.RemoveHs(Chem.molzip(
                    {"Core": row["Core"], **fragments},
                ))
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
                })
                continue
            code = "ROUNDTRIP_MISMATCH"
        excluded.add(i)
        warnings.append(warn(code, compound_id=ids[i]))
    return output, warnings, [ids[i] for i in sorted(excluded)]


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
        rows, unmatched, candidates = [], ids, []
        if not usable:
            return {"name": name, "compound_ids": ids, "selection": selection,
                    "cores": [], "r_group_matrix": rows, "unmatched": unmatched, "warnings": warnings}
        if chosen is not None:
            smarts, issue = chosen, None
        elif len(molecules) == 1:
            smarts, issue = Chem.MolToSmarts(molecules[0], isomericSmiles=True), "SINGLE_COMPOUND"
        else:
            smarts, issue = common_core(molecules, settings)
        with rdBase.BlockLogs():
            query = Chem.MolFromSmarts(smarts) if smarts and issue is None else None
        if issue is None and not validate_query(query):
            issue = "INVALID_CORE"
        if smarts:
            candidates.append({"smarts": smarts, "origin": "expert" if chosen else "mcs",
                               "status": issue or "CANDIDATE"})
        if issue:
            warnings.append(warn(issue))
        else:
            checkpoint()
            rows, diagnostics, failed = decompose(query, molecules, usable, settings, checkpoint)
            warnings.extend(diagnostics)
            unmatched = sorted(set(ids) - set(usable) | set(failed))
            candidates[0]["status"] = "REVIEW_REQUIRED" if unmatched else "VERIFIED_DECOMPOSITION"
        return {"name": name, "compound_ids": ids, "selection": selection,
                "cores": candidates, "r_group_matrix": rows, "unmatched": unmatched,
                "warnings": warnings}
