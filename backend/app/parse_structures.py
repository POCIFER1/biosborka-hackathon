import io
import re

from rdkit import Chem, rdBase
from rdkit.Chem import rdMolDescriptors
from rdkit.Chem.MolStandardize import rdMolStandardize

from backend.app.parsing_types import FileSettings, Record, diagnostic, identifier

RDKIT_VERSION = rdBase.rdkitVersion
DELIMITER = re.compile(r"(?m)^\$\$\$\$[ \t]*(?:\r?\n|$)")
MOL_END = re.compile(r"(?m)^M  END[ \t]*(?:\r?\n|$)")


def parse_sdf(text: str, config: FileSettings):
    start = 0
    index = 0
    for index, delimiter in enumerate(DELIMITER.finditer(text), 1):
        raw = text[start:delimiter.start()]
        start = delimiter.end()
        locator = {"sdf_index": index}
        end = MOL_END.search(raw)
        if end is None:
            yield diagnostic("INVALID_SDF_RECORD", locator, raw)
            continue
        try:
            with rdBase.BlockLogs():
                supplier = Chem.ForwardSDMolSupplier(
                    io.BytesIO((raw + "$$$$\n").encode()), removeHs=False,
                )
                mol = next(supplier, None)
                if mol is None or not mol.GetNumAtoms():
                    yield diagnostic("INVALID_SDF_RECORD", locator, raw)
                    continue
                properties = {key: mol.GetProp(key) for key in mol.GetPropNames()}
                inchi = Chem.MolToInchi(mol)
                stereo = [item.specified for item in Chem.FindPotentialStereo(mol)]
                unknown = sum(item != Chem.StereoSpecified.Specified for item in stereo)
                parent = rdMolStandardize.FragmentParent(mol, skipStandardize=True)
                normalized = {
                    "canonical_isomeric_smiles": Chem.MolToSmiles(mol, isomericSmiles=True),
                    "inchi": inchi or None,
                    "inchikey": Chem.InchiToInchiKey(inchi) or None if inchi else None,
                    "formula": rdMolDescriptors.CalcMolFormula(mol),
                    "exact_mass": rdMolDescriptors.CalcExactMolWt(mol),
                    "stereo_state": ("PARTIAL" if unknown < len(stereo) else "UNSPECIFIED")
                    if unknown else ("SPECIFIED" if stereo else "NONE"),
                    "parent_isomeric_smiles": Chem.MolToSmiles(parent, isomericSmiles=True),
                    "rdkit_version": RDKIT_VERSION,
                }
        except (ValueError, RuntimeError, OverflowError):
            yield diagnostic("INVALID_SDF_RECORD", locator, raw)
            continue
        title = raw.splitlines()[0]
        if config.sdf_id_property:
            id_value = properties.get(config.sdf_id_property)
            locator["id_property"] = config.sdf_id_property
        else:
            id_value = index if config.sdf_record_index_basis else None
            if config.sdf_record_index_basis:
                normalized["identifier_basis"] = config.sdf_record_index_basis
        normalized["identifier"] = identifier(id_value, config.sdf_namespace)
        issues = []
        if not inchi:
            issues.append("INCHI_UNAVAILABLE")
        if config.sdf_id_property and normalized["identifier"] is None:
            issues.append("SDF_ID_NOT_FOUND")
        yield Record("structure", locator, raw, {"title": title, "properties": properties,
                     "mol_block": raw[:end.end()]}, normalized, tuple(issues))
    if text[start:].strip():
        yield diagnostic("SDF_RECORD_UNTERMINATED", {"sdf_index": index + 1}, text[start:])
    elif not index:
        yield diagnostic("NO_SDF_RECORDS", {})

