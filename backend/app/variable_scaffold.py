"""Analysis of observed aromatic CH/N substitutions on a shared topology."""

from rdkit import Chem, rdBase

from backend.app.match_structures import exact_graph

ALIGNMENT_LIMIT = 256
ATOM_STATES = {
    "aromatic_CH": {"atomic_number": 6, "hydrogens": 1, "formal_charge": 0, "aromatic": True},
    "aromatic_N": {"atomic_number": 7, "hydrogens": 0, "formal_charge": 0, "aromatic": True},
}


def atom_state(atom):
    if (atom.GetIsAromatic() and atom.IsInRing() and atom.GetDegree() == 2
            and not atom.GetFormalCharge() and not atom.GetIsotope()
            and not atom.GetNumRadicalElectrons()
            and all(bond.GetIsAromatic() for bond in atom.GetBonds())):
        if atom.GetAtomicNum() == 6 and atom.GetTotalNumHs() == 1:
            return "aromatic_CH"
        if atom.GetAtomicNum() == 7 and atom.GetTotalNumHs() == 0:
            return "aromatic_N"
    return None


def with_atom_states(molecule, states, *, split=False):
    result = Chem.Mol(molecule)
    for index, key in states.items():
        atom = result.GetAtomWithIdx(index)
        state = ATOM_STATES[key]
        atom.SetAtomicNum(state["atomic_number"])
        atom.SetNumExplicitHs(state["hydrogens"])
        atom.SetNoImplicit(True)
    try:
        with rdBase.BlockLogs():
            if split:
                # An aromatic cut can be invalid until both ports are joined.
                result.UpdatePropertyCache(strict=False)
                Chem.GetSymmSSSR(result)
            else:
                Chem.SanitizeMol(result)
        return result
    except (ValueError, RuntimeError):
        return None


def graph(molecule):
    return exact_graph(smiles=Chem.MolToCXSmiles(molecule)) if molecule is not None else None


def normalize_aromatic_atoms(molecule, *, split=False):
    nitrogens = {atom.GetIdx(): "aromatic_CH" for atom in molecule.GetAtoms()
                 if atom_state(atom) == "aromatic_N"}
    return with_atom_states(molecule, nitrogens, split=split), bool(nitrogens)


def read_fragment(smiles, *, split=False):
    params = Chem.SmilesParserParams()
    params.removeHs = False
    params.sanitize = not split
    molecule = Chem.MolFromSmiles(smiles, params)
    return with_atom_states(molecule, {}, split=True) if split and molecule is not None else molecule


def port_bonds(molecule):
    ports = {}
    for atom in molecule.GetAtoms():
        if atom.GetAtomicNum() != 0:
            continue
        label = f"R{atom.GetAtomMapNum()}"
        if label == "R0" or label in ports or atom.GetDegree() != 1:
            return None
        ports[label] = atom.GetBonds()[0].GetBondType()
    return ports


def assemble_observed(core, states, groups):
    split = any("+" in label for label in groups)
    combined = with_atom_states(core, states, split=split)
    if combined is None:
        return None
    if not groups:
        return graph(combined)
    core_ports = port_bonds(combined)
    used_ports = set()
    if core_ports is None:
        return None
    try:
        with rdBase.BlockLogs():
            for label, fragment in groups.items():
                piece = read_fragment(fragment, split=split)
                ports = port_bonds(piece) if piece is not None else None
                labels = label.split("+")
                if (ports is None or not 1 <= len(labels) <= 2 or len(labels) != len(ports)
                        or labels != sorted(ports, key=lambda port: int(port[1:]))
                        or used_ports & ports.keys()
                        or any(core_ports.get(port) != bond for port, bond in ports.items())):
                    return None
                used_ports.update(ports)
                combined = Chem.CombineMols(combined, piece)
            if used_ports != core_ports.keys():
                return None
            result = Chem.RemoveHs(Chem.molzip(combined))
        return graph(result) if all(atom.GetAtomicNum() for atom in result.GetAtoms()) else None
    except (ValueError, RuntimeError):
        return None


def aromatic_atom_scaffold(compound_ids, molecules, checkpoint, *, decompositions=None, split=False):
    if len(molecules) < 2:
        return None
    normalized = []
    topology = None
    has_nitrogen = False
    smiles_params = Chem.SmilesWriteParams()
    smiles_params.allBondsExplicit = split
    for compound_id, molecule in zip(compound_ids, molecules, strict=True):
        checkpoint()
        states = {atom.GetIdx(): state for atom in molecule.GetAtoms()
                  if (state := atom_state(atom)) is not None}
        template, changed = normalize_aromatic_atoms(molecule, split=split)
        has_nitrogen = has_nitrogen or changed
        # Port labels distinguish otherwise equivalent atom mappings in decomposed cores.
        if template is None:
            return None
        canonical = (Chem.MolToCXSmiles(template, smiles_params)
                     if decompositions is not None else graph(template))
        if canonical is None or (topology is not None and canonical != topology):
            return None
        topology = canonical
        normalized.append((compound_id, molecule, template, states))
    if not has_nitrogen:
        return None

    core = read_fragment(topology, split=split)
    if core is None:
        return None
    ports = {atom.GetIdx(): atom.GetAtomMapNum() for atom in core.GetAtoms()
             if atom.GetAtomicNum() == 0}
    sites = [atom.GetIdx() for atom in core.GetAtoms() if atom_state(atom) == "aromatic_CH"]
    domains = {index: set() for index in sites}
    rows = []
    for compound_id, source, template, states in normalized:
        checkpoint()
        maps = template.GetSubstructMatches(
            core, useChirality=True, uniquify=False, maxMatches=ALIGNMENT_LIMIT + 1,
        )
        if len(maps) <= ALIGNMENT_LIMIT and ports:
            maps = tuple(mapping for mapping in maps if all(
                template.GetAtomWithIdx(mapping[index]).GetAtomMapNum() == port
                for index, port in ports.items()
            ))
        assignments = {tuple(states.get(mapping[index]) for index in sites) for mapping in maps}
        if len(maps) > ALIGNMENT_LIMIT or len(assignments) != 1:
            return {"status": "REVIEW_REQUIRED", "issue": "ATOM_ALIGNMENT_AMBIGUOUS",
                    "compound_id": compound_id}
        assignment, = assignments
        if None in assignment:
            return {"status": "REVIEW_REQUIRED", "issue": "ATOM_ALIGNMENT_UNSUPPORTED",
                    "compound_id": compound_id}
        values = dict(zip(sites, assignment, strict=True))
        for site, value in values.items():
            domains[site].add(value)
        source_graph, groups = (decompositions[compound_id] if decompositions is not None
                                else (graph(source), {}))
        rows.append((compound_id, source_graph, values, maps, groups))

    variable_sites = {site: f"X{number}" for number, site in enumerate(
        (site for site in sites if len(domains[site]) > 1), 1,
    )}
    if not variable_sites:
        return ({"status": "NOT_APPLICABLE", "issue": "NO_OBSERVED_ATOM_VARIATION"}
                if split else None)

    fixed = {site: next(iter(domain)) for site, domain in domains.items()
             if site not in variable_sites}
    fixed_core = with_atom_states(core, fixed, split=split)
    # MolBlock preserves the atom indices used by the mappings and X positions.
    block = Chem.MolToV3KMolBlock(fixed_core, kekulize=not split) if fixed_core is not None else None
    serialized_core = Chem.MolFromMolBlock(block, sanitize=not split) if block else None
    for compound_id, source_graph, values, _, groups in rows:
        checkpoint()
        variable_values = {site: values[site] for site in variable_sites}
        if (serialized_core is None or source_graph is None
                or assemble_observed(serialized_core, variable_values, groups) != source_graph):
            return {"status": "REVIEW_REQUIRED", "issue": "ATOM_ROUNDTRIP_MISMATCH",
                    "compound_id": compound_id}
    return {
        "status": "VERIFIED_OBSERVED", "schema_version": 2 if decompositions else 1,
        "core_mol_block": block,
        "positions": [
            {"label": label, "kind": "ATOM", "core_atom_index": site,
             "domain": {value: ATOM_STATES[value] for value in sorted(domains[site])}}
            for site, label in variable_sites.items()
        ] + [
            {"label": label, "kind": "R_GROUP", "observed_smiles": sorted({
                groups[label] for _, _, _, _, groups in rows
            })}
            for label in sorted(rows[0][4], key=lambda key: [int(port[1:]) for port in key.split("+")])
        ],
        "observed_assignments": [
            {"compound_id": compound_id, "values": {
                label: values[site] for site, label in variable_sites.items()
            }, "atom_mappings": [list(mapping) for mapping in maps], "roundtrip_verified": True,
             **({"groups": groups} if decompositions else {})}
            for compound_id, _, values, maps, groups in rows
        ],
        **({"group_ports": {label: label.split("+") for label in rows[0][4]}} if split else {}),
    }
