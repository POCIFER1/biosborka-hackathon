"""Conservative local class predicates for finite, explicitly approved members."""
from rdkit import Chem

VERSION = "chemical-classes-v1"


def belongs(smiles, class_id, carbon_bounds=(1, 6)):
    mol = Chem.MolFromSmiles(smiles)
    if mol is None or len(Chem.GetMolFrags(mol)) != 1:
        return False
    ports = [atom for atom in mol.GetAtoms() if atom.GetAtomicNum() == 0]
    if len(ports) != 1 or ports[0].GetDegree() != 1 or ports[0].GetBonds()[0].GetBondType() != Chem.BondType.SINGLE:
        return False
    atoms = [atom for atom in mol.GetAtoms() if atom.GetAtomicNum() != 0]
    if any(atom.GetFormalCharge() or atom.GetIsotope() or atom.GetNumRadicalElectrons()
           for atom in atoms):
        return False
    if class_id == "HALOGEN":
        return len(atoms) == 1 and atoms[0].GetAtomicNum() in {9, 17, 35, 53}
    if class_id == "ALKYL":
        return (carbon_bounds[0] <= len(atoms) <= carbon_bounds[1]
                and all(atom.GetAtomicNum() == 6 and not atom.IsInRing() for atom in atoms)
                and all(bond.GetBondType() == Chem.BondType.SINGLE for bond in mol.GetBonds()))
    if class_id in {"ARYL", "HETEROARYL"}:
        # Unsubstituted single aromatic rings only; fused/substituted systems are UNKNOWN
        # outside this initial predicate and cannot silently enter the finite rule.
        rings = mol.GetRingInfo().AtomRings()
        if len(rings) != 1 or len(rings[0]) != len(atoms) or not all(atom.GetIsAromatic() for atom in atoms):
            return False
        numbers = {atom.GetAtomicNum() for atom in atoms}
        return numbers == {6} if class_id == "ARYL" else (
            numbers <= {6, 7, 8, 16} and bool(numbers - {6}))
    return False
