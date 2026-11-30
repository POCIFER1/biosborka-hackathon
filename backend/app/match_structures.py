from rdkit import Chem, rdBase

RDKIT_VERSION = rdBase.rdkitVersion


def exact_graph(*, mol_block: str | None = None, smiles: str | None = None) -> str | None:
    # Match whole structures, including fragments and enhanced stereo groups.
    try:
        with rdBase.BlockLogs():
            if mol_block:
                mol = Chem.MolFromMolBlock(mol_block)
            elif smiles:
                mol = Chem.MolFromSmiles(smiles)
            else:
                return None
            if mol is None or not mol.GetNumAtoms():
                return None
            if any(atom.HasQuery() for atom in mol.GetAtoms()) or any(
                bond.HasQuery() for bond in mol.GetBonds()
            ):
                return None
            for atom in mol.GetAtoms():
                atom.SetAtomMapNum(0)
            mol = Chem.CanonicalizeStereoGroups(mol)
            return Chem.MolToCXSmiles(mol, Chem.SmilesWriteParams(),
                                      Chem.CXSmilesFields.CX_ENHANCEDSTEREO)
    except (ValueError, RuntimeError):
        return None
