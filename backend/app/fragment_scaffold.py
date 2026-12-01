"""Observed alternatives for labelled two-port fragments."""

from rdkit import Chem

from backend.app.variable_scaffold import assemble_observed, port_bonds, read_fragment


def describe_bridge(smiles, labels):
    fragment = read_fragment(smiles, split=True)
    if fragment is None or len(Chem.GetMolFrags(fragment)) != 1:
        return None
    bonds = port_bonds(fragment)
    if bonds is None or bonds.keys() != set(labels):
        return None
    dummy_indices = {f"R{atom.GetAtomMapNum()}": atom.GetIdx()
                     for atom in fragment.GetAtoms() if not atom.GetAtomicNum()}
    path = Chem.GetShortestPath(fragment, *(dummy_indices[label] for label in labels))
    rings = fragment.GetRingInfo().AtomRings()
    return {
        "kind": "RING" if rings else "LINKER",
        "smiles": smiles,
        "port_bond_types": [str(bonds[label]) for label in labels],
        "shortest_path_atom_count": len(path) - 2,
        "internal_ring_sizes": sorted(map(len, rings)),
    }


def two_port_scaffold(rows, targets, checkpoint):
    if len(rows) < 2 or not any(row["has_two_point_fragments"] for row in rows):
        return None
    first = rows[0]
    core_smiles = first["core"]["smiles"]
    ports = {label: label.split("+") for label in first["groups"]}
    if any(row["core"]["smiles"] != core_smiles or row["groups"].keys() != ports.keys()
           for row in rows):
        return {"status": "REVIEW_REQUIRED", "issue": "FRAGMENT_CORE_OR_PORTS_INCONSISTENT"}

    core = read_fragment(core_smiles, split=True)
    if core is None:
        return {"status": "REVIEW_REQUIRED", "issue": "FRAGMENT_CORE_INVALID"}
    domains = {label: set() for label in ports}
    observed = []
    for row in rows:
        checkpoint()
        compound_id = row["compound_id"]
        groups = {label: fragment["smiles"] for label, fragment in row["groups"].items()}
        target = targets.get(compound_id)
        if (not row["roundtrip_verified"] or target is None
                or assemble_observed(core, {}, groups) != target):
            return {"status": "REVIEW_REQUIRED", "issue": "FRAGMENT_ROUNDTRIP_MISMATCH",
                    "compound_id": compound_id}
        for label, smiles in groups.items():
            domains[label].add(smiles)
        observed.append({"compound_id": compound_id, "groups": groups, "roundtrip_verified": True})

    positions = []
    for label, labels in ports.items():
        values = sorted(domains[label])
        if len(labels) == 1 or len(values) == 1:
            positions.append({"label": label, "kind": "R_GROUP", "ports": labels,
                              "observed_smiles": values})
            continue
        alternatives = [describe_bridge(smiles, labels) for smiles in values]
        if any(alternative is None for alternative in alternatives):
            return {"status": "REVIEW_REQUIRED", "issue": "INVALID_FRAGMENT_ALTERNATIVE",
                    "label": label}
        kinds = {alternative["kind"] for alternative in alternatives}
        if len(kinds) != 1:
            return {"status": "REVIEW_REQUIRED", "issue": "MIXED_RING_LINKER_ALTERNATIVES",
                    "label": label}
        kind, = kinds
        position = {"label": label, "kind": kind, "ports": labels, "alternatives": alternatives}
        if kind == "LINKER":
            position["observed_path_atom_counts"] = sorted({
                alternative["shortest_path_atom_count"] for alternative in alternatives
            })
        positions.append(position)

    if all(position["kind"] == "R_GROUP" for position in positions):
        return None
    return {
        "status": "VERIFIED_OBSERVED", "schema_version": 1, "mapped_core_smiles": core_smiles,
        "positions": positions, "group_ports": ports, "observed_assignments": observed,
    }
